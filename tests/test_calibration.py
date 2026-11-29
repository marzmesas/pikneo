"""The calibration helper: the arithmetic, the two settings it writes, its routes.

Run from the repository root:  python3 -m unittest discover -s tests
"""
import json
import sys
import tempfile
import time
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from powermon import (  # noqa: E402
    Handler, build_demo, calibrate, change_settings, hash_token, parse_settings_body,
    hour_floor, settings_path,
)

CUR = {"baseline_w": 35.0, "psu_efficiency": 0.90}
IDLE = {"cpu_w": 30.0, "gpu_w": 20.0, "wall_w": 105.0}
LOAD = {"cpu_w": 100.0, "gpu_w": 300.0, "wall_w": 480.0}


class CalibrateTests(unittest.TestCase):
    def test_one_reading_keeps_efficiency_and_solves_baseline(self):
        out = calibrate(IDLE, None, CUR)
        self.assertEqual(out["psu_efficiency"], 0.90)
        self.assertEqual(out["baseline_w"], round(105 * 0.9 - 50))
        self.assertEqual(out["warnings"], [])

    def test_two_readings_hand_computed(self):
        # delta DC = 350, delta wall = 375 -> eff 0.9333 -> 0.93; baseline 105*0.93-50 = 47.65 -> 48
        out = calibrate(IDLE, LOAD, CUR)
        self.assertEqual((out["psu_efficiency"], out["baseline_w"]), (0.93, 48.0))
        self.assertEqual(out["warnings"], [])

    def test_readings_too_close_fall_back_to_one_reading(self):
        load = {"cpu_w": 40.0, "gpu_w": 25.0, "wall_w": 140.0}   # only 35 W apart
        out = calibrate(IDLE, load, CUR)
        self.assertEqual(out["psu_efficiency"], 0.90)
        self.assertEqual(out["baseline_w"], calibrate(IDLE, None, CUR)["baseline_w"])
        self.assertIn("35 W apart", out["warnings"][0])
        self.assertIn("too small", out["warnings"][0])

    def test_absurd_efficiency_is_refused(self):
        load = {"cpu_w": 100.0, "gpu_w": 300.0, "wall_w": 700.0}   # 350/595 = 0.59
        out = calibrate(IDLE, load, CUR)
        self.assertEqual(out["psu_efficiency"], 0.90)
        self.assertIn("0.59", out["warnings"][0])
        self.assertIn("mistyped", out["warnings"][0])
        load["wall_w"] = 400.0                                     # 350/295 > 1
        self.assertIn("1.19", calibrate(IDLE, load, CUR)["warnings"][0])

    def test_negative_baseline_is_refused(self):
        # Efficiency 0.65 is allowed, but 40 * 0.65 - 50 < 0.
        idle = {"cpu_w": 30.0, "gpu_w": 20.0, "wall_w": 40.0}
        load = {"cpu_w": 100.0, "gpu_w": 300.0, "wall_w": 40.0 + 350 / 0.65}
        out = calibrate(idle, load, CUR)
        self.assertEqual(out["psu_efficiency"], 0.90)
        self.assertIn("baseline would be -", out["warnings"][0])
        # And with one reading the current baseline is kept, with a reason.
        one = calibrate(idle, None, CUR)
        self.assertEqual(one["baseline_w"], 35.0)
        self.assertIn("not plausible", one["warnings"][0])
        huge = calibrate({"cpu_w": 10.0, "gpu_w": 0.0, "wall_w": 900.0}, None, CUR)
        self.assertEqual(huge["baseline_w"], 35.0)

    def test_estimated_cpu_warns_and_points_at_rapl(self):
        self.assertEqual(calibrate(IDLE, LOAD, CUR, "rapl")["warnings"], [])
        warnings = calibrate(IDLE, LOAD, CUR, "estimated")["warnings"]
        self.assertEqual(len(warnings), 1)
        self.assertIn("20 W", warnings[0])
        self.assertIn("install.sh --rapl", warnings[0])

    def test_rounding(self):
        out = calibrate({"cpu_w": 31.3, "gpu_w": 19.9, "wall_w": 107.7},
                        {"cpu_w": 98.2, "gpu_w": 301.1, "wall_w": 483.4}, CUR)
        self.assertEqual(out["psu_efficiency"], round(out["psu_efficiency"], 2))
        self.assertEqual(out["baseline_w"], float(int(out["baseline_w"])))

    def test_unusable_readings_raise(self):
        for bad in ({}, {"cpu_w": 1, "gpu_w": 1}, {"cpu_w": "x", "gpu_w": 1, "wall_w": 1},
                    {"cpu_w": 1, "gpu_w": 1, "wall_w": 0}, {"cpu_w": -1, "gpu_w": 1, "wall_w": 9},
                    {"cpu_w": float("nan"), "gpu_w": 1, "wall_w": 9}, None):
            with self.assertRaises(ValueError, msg=bad):
                calibrate(bad, None, CUR)


class Demo(unittest.TestCase):
    def setUp(self):
        self.saved = {k: getattr(Handler, k, None) for k in (
            "monitor", "store", "cfg", "cfg_path", "keys", "trusted_proxies", "throttle",
            "tls", "peers")}
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.monitor = build_demo(self.dir)
        self.cfg, self.store = self.monitor.cfg, self.monitor.store

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()
        for k, v in self.saved.items():
            setattr(Handler, k, v)

    def change(self, body):
        new, policies, _ = change_settings(
            self.cfg, self.dir / "config.toml", self.store,
            parse_settings_body(json.dumps(body).encode()))
        self.monitor.apply_settings(new, policies)


class SettingsTests(Demo):
    def test_bounds_are_enforced_and_nothing_is_saved(self):
        for body in ({"power": {"baseline_w": -1}}, {"power": {"baseline_w": 2000.5}},
                     {"power": {"psu_efficiency": 0.49}}, {"power": {"psu_efficiency": 1.01}},
                     {"power": {"psu_efficiency": "nan"}}, {"power": {"baseline_w": True}},
                     {"power": {"calibrated": "yesterday"}}, {"power": {"calibrated": "2026-13-01"}},
                     {"power": {"calibrated": "2026-1-5"}}, {"alerts": {"idle_margin_pct": 4}},
                     {"alerts": {"idle_margin_pct": 201}}, {"alerts": {"idle_auto": "yes"}}):
            with self.assertRaises(ValueError, msg=body):
                self.change(body)
        self.assertFalse(settings_path(self.cfg, self.dir / "config.toml").exists())
        self.assertEqual(self.cfg["power"]["baseline_w"], 35.0)

    def test_values_within_bounds_are_accepted(self):
        self.change({"power": {"baseline_w": 0, "psu_efficiency": 0.5, "calibrated": ""}})
        self.change({"power": {"baseline_w": 2000, "psu_efficiency": 1.0,
                               "calibrated": "2026-11-29"},
                     "alerts": {"idle_margin_pct": 5, "idle_auto": True}})
        self.assertEqual(self.cfg["power"]["calibrated"], "2026-11-29")

    def test_live_apply_changes_the_next_sample_and_not_recorded_hours(self):
        def closed():   # hours before the one being sampled now
            return [tuple(r) for r in self.store.query(
                "SELECT * FROM hourly WHERE hour < ? ORDER BY hour", (hour_floor(time.time()),))]
        before = closed()
        a = self.monitor.sample_once()
        self.change({"power": {"baseline_w": 135.0}})
        b = self.monitor.sample_once()
        self.assertAlmostEqual(b["modelled_w"] - a["modelled_w"], 100.0 / 0.9, delta=15.0)
        self.assertEqual(self.monitor.cfg["power"]["baseline_w"], 135.0)
        self.assertGreater(len(before), 100)
        self.assertEqual(closed(), before)


class RouteTests(Demo):
    def setUp(self):
        super().setUp()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def call(self, method, path, body=None, headers=None):
        h = {"Content-Type": "application/json", "X-Powermon-Write": "1", **(headers or {})}
        req = urllib.request.Request(self.base + path, method=method, headers=h,
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_get_shape(self):
        status, out = self.call("GET", "/api/calibration")
        self.assertEqual(status, 200)
        for key in ("cpu_w", "gpu_w", "modelled_w", "baseline_w", "psu_efficiency", "busy",
                    "cpu_source", "samples", "meter"):
            self.assertIn(key, out)
        self.assertEqual((out["cpu_source"], out["meter"], out["baseline_w"]),
                         ("estimated", False, 35.0))
        self.assertGreaterEqual(out["samples"], 1)
        self.assertAlmostEqual(out["modelled_w"], (out["cpu_w"] + out["gpu_w"] + 35.0) / 0.9)

    def test_average_covers_the_last_30_seconds_only(self):
        now = time.time()
        self.monitor.recent[:] = [
            {"ts": now - 100, "total_w": 999, "cpu_w": 999.0, "gpu_w": 0.0, "busy": True},
            {"ts": now - 10, "total_w": 100, "cpu_w": 20.0, "gpu_w": 10.0, "busy": False},
            {"ts": now - 2, "total_w": 100, "cpu_w": 40.0, "gpu_w": 30.0, "busy": False}]
        out = self.call("GET", "/api/calibration")[1]
        self.assertEqual((out["samples"], out["cpu_w"], out["gpu_w"], out["busy"]),
                         (2, 30.0, 20.0, False))

    def test_no_samples_is_unknown_not_zero(self):
        self.monitor.recent[:] = []
        out = self.call("GET", "/api/calibration")[1]
        self.assertEqual((out["samples"], out["cpu_w"], out["modelled_w"]), (0, None, None))

    def test_post_computes_and_saves_nothing(self):
        status, out = self.call("POST", "/api/calibration", {"idle": IDLE, "load": LOAD})
        self.assertEqual(status, 200, out)
        self.assertEqual((out["baseline_w"], out["psu_efficiency"]), (48.0, 0.93))
        self.assertAlmostEqual(out["modelled_idle_w"], (50 + 48) / 0.93)
        self.assertEqual(out["current"], CUR)
        self.assertEqual(self.cfg["power"]["baseline_w"], 35.0)
        self.assertFalse(settings_path(self.cfg, self.dir / "config.toml").exists())
        status, out = self.call("POST", "/api/calibration", {"idle": {"cpu_w": 1}})
        self.assertEqual(status, 400)

    def test_read_scope_cannot_post_but_can_read(self):
        self.cfg["server"]["require_token_always"] = True   # loopback is otherwise exempt
        Handler.keys = [{"name": "viewer", "scope": "read", "hash": hash_token("rt")}]
        token = {"X-Powermon-Token": "rt"}
        self.assertEqual(self.call("GET", "/api/calibration", headers=token)[0], 200)
        status, out = self.call("POST", "/api/calibration", {"idle": IDLE}, headers=token)
        self.assertEqual(status, 403)
        self.assertIn("admin", out["error"])
        self.assertEqual(self.call("GET", "/api/calibration")[0], 401)


if __name__ == "__main__":
    unittest.main()
