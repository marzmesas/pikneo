"""The weekly and monthly digest: content, schedule, marker and the test route.

Run from the repository root:  python3 -m unittest discover -s tests
"""
import calendar
import contextlib
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from datetime import datetime
from unittest import mock
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import powermon  # noqa: E402
from powermon import (  # noqa: E402
    DIGEST_TEST, Digest, Handler, Notifier, Store, build_demo, build_policies, coerce_setting,
    digest_content, digest_period, load_config)


@contextlib.contextmanager
def timezone_set(name: str):
    saved = os.environ.get("TZ")
    os.environ["TZ"] = name
    time.tzset()
    try:
        yield
    finally:
        if saved is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = saved
        time.tzset()


def config(**sections):
    cfg = load_config(Path("/nonexistent.toml"))
    cfg["tariff"]["symbol"] = "€"
    cfg["alerts"]["ntfy_url"] = "https://ntfy.invalid/topic"
    for section, values in sections.items():
        cfg[section].update(values)
    return cfg


def local(*args) -> float:
    return datetime(*args).timestamp()


def utc(*args) -> float:
    return float(calendar.timegm(args))


class Berlin(unittest.TestCase):
    """Local time in Europe/Berlin, a temp database, and a notifier that records."""

    def setUp(self):
        zone = timezone_set("Europe/Berlin")
        zone.__enter__()
        self.addCleanup(zone.__exit__, None, None, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "p.db"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.sent = []
        DIGEST_TEST["last"] = None
        self.addCleanup(DIGEST_TEST.update, last=None)

    def digest(self, cfg=None, store=None):
        cfg = cfg or config(alerts={"digest": "weekly"})
        notifier = Notifier(cfg, send=lambda *a: self.sent.append(a))
        return Digest(cfg, store or self.store, notifier)

    def fill(self, start: float, hours: float, watts: float, busy: bool, rate: float,
             complete: bool = True):
        w = {"total": watts, "cpu": 0.0, "gpu": 0.0, "other": watts}
        self.store.add_energy(start, start + hours * 3600, w, busy, rate, complete)

    def run_row(self, start: float, secs: float, cost: float, name=None, cmd=None, label=None):
        self.store.execute(
            "INSERT INTO runs (start_ts, end_ts, updated_ts, wh, cost, peak_w, secs_known, name,"
            " user, cmd, label) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (start, start + secs, start + secs, 1000.0, cost, 400.0, secs, name, None, cmd, label))

    def known_week(self):
        """Mon 9 - Sun 15 Nov 2026: 13.0 kWh, EUR 3.00; the week before 10.0 kWh, EUR 1.50."""
        self.fill(local(2026, 11, 9, 10), 10, 400, True, 0.30)     # 4.0 kWh, 1.20
        self.fill(local(2026, 11, 10), 90, 100, False, 0.20)       # 9.0 kWh, 1.80
        self.fill(local(2026, 11, 2), 100, 100, False, 0.15)       # 10.0 kWh, 1.50
        self.run_row(local(2026, 11, 9, 10), 10920, 0.14, "python train.py",
                     "python train.py --x", "resnet baseline")     # 3 h 02 m
        self.run_row(local(2026, 11, 10, 10), 4080, 0.05, "python finetune.py")   # 1 h 08 m
        self.run_row(local(2026, 11, 3, 10), 3600, 9.99, "last week's")           # not counted
        self.run_row(local(2026, 11, 16, 10), 3600, 9.99, "next week's")          # not counted
        return digest_period("week", local(2026, 11, 16, 8), 0, 8)


class ContentTests(Berlin):
    def test_known_week(self):
        period = self.known_week()
        out = digest_content(self.store, config(), period, local(2026, 11, 16, 8))
        self.assertEqual(out["title"], "powermon weekly: €3.00 for 13.0 kWh")
        self.assertEqual(out["lines"], [
            "Idle: 9.0 kWh, €1.80 (69 % of the energy).",
            "2 runs, 4 h 10 m. Most expensive: resnet baseline, 3 h 02 m, €0.14.",
            "Up 100 % on the week before.",
            "Peak draw: 400 W."])
        d = out["data"]
        self.assertEqual((d["start"], d["end"]), ("2026-11-09", "2026-11-16"))
        self.assertAlmostEqual(d["kwh"], 13.0)
        self.assertAlmostEqual(d["cost"], 3.0)
        self.assertAlmostEqual(d["idle_pct"], 900 / 13.0)
        self.assertEqual(d["runs"], 2)
        self.assertAlmostEqual(d["change_pct"], 100.0)
        for line in out["lines"]:
            self.assertNotIn("!", line)

    def test_without_a_tariff_it_is_energy_only(self):
        period = self.known_week()
        out = digest_content(self.store, config(tariff={"mode": "none"}), period,
                             local(2026, 11, 16, 8))
        self.assertEqual(out["title"], "powermon weekly: 13.0 kWh")
        self.assertNotIn("€", " ".join(out["lines"]))
        self.assertIn("Idle: 9.0 kWh (69 % of the energy).", out["lines"])
        self.assertIn("Largest: resnet baseline, 3 h 02 m, 1.0 kWh.", " ".join(out["lines"]))
        self.assertIsNone(out["data"]["cost"])
        # 13.0 kWh against 10.0 kWh: the change is in energy, the one thing known.
        self.assertIn("Up 30 % on the week before.", out["lines"])

    def test_co2_only_when_configured(self):
        period = self.known_week()
        # Hours recorded before CO2 was stored with the energy (NULL) are read at
        # the configured factor: that is the rule this test pins.
        self.store.execute("UPDATE hourly SET co2_g = NULL")
        plain = digest_content(self.store, config(), period, local(2026, 11, 16, 8))
        self.assertFalse(any(line.startswith("CO2") for line in plain["lines"]))
        self.assertIsNone(plain["data"]["co2_kg"])
        with_co2 = digest_content(self.store, config(carbon={"g_per_kwh": 400.0}), period,
                                  local(2026, 11, 16, 8))
        self.assertIn("CO2: 5.2 kg.", with_co2["lines"])     # 13.0 kWh x 400 g

    def test_coverage_only_when_low(self):
        period = self.known_week()
        self.assertFalse(any("Coverage" in l for l in digest_content(
            self.store, config(), period, local(2026, 11, 16, 8))["lines"]))
        self.fill(local(2026, 11, 14), 2, 0, False, 0.2, complete=False)    # 2 h unmeasured
        out = digest_content(self.store, config(), period, local(2026, 11, 16, 8))
        self.assertIn("Coverage was 98 %: the figures above are an undercount.", out["lines"])
        self.assertLessEqual(len(out["lines"]), 6)

    def test_no_previous_period_drops_the_change_line_and_no_data_says_so(self):
        self.fill(local(2026, 11, 10), 10, 100, False, 0.2)
        out = digest_content(self.store, config(), digest_period("week", local(2026, 11, 16, 8), 0, 8),
                             local(2026, 11, 16, 8))
        self.assertFalse(any("before" in l for l in out["lines"]))
        self.assertIn("No runs.", out["lines"])
        empty = digest_content(self.store, config(), digest_period("week", local(2026, 12, 14, 8), 0, 8),
                               local(2026, 12, 14, 8))
        self.assertTrue(empty["data"]["empty"])
        self.assertEqual(len(empty["lines"]), 1)


class PeriodTests(Berlin):
    def test_week_across_the_spring_change(self):
        # Sunday 29 March 2026 has 23 hours in Berlin.
        p = digest_period("week", local(2026, 3, 30, 9), 0, 8)
        self.assertEqual(p["start"], utc(2026, 3, 22, 23, 0, 0))      # Mon 23 Mar 00:00 CET
        self.assertEqual(p["end"], utc(2026, 3, 29, 22, 0, 0))        # Mon 30 Mar 00:00 CEST
        self.assertEqual(p["end"] - p["start"], 167 * 3600)
        self.assertEqual(p["due"], utc(2026, 3, 30, 6, 0, 0))         # 08:00 CEST
        self.assertEqual(p["key"], "week:2026-03-23")

    def test_week_across_the_autumn_change(self):
        p = digest_period("week", local(2026, 10, 26, 9), 0, 8)
        self.assertEqual(p["end"] - p["start"], 169 * 3600)
        self.assertEqual(p["due"], utc(2026, 10, 26, 7, 0, 0))        # 08:00 CET

    def test_before_the_hour_the_period_before_is_still_the_latest(self):
        self.assertEqual(digest_period("week", local(2026, 11, 16, 7, 59), 0, 8)["key"], "week:2026-11-02")
        self.assertEqual(digest_period("week", local(2026, 11, 16, 8, 0), 0, 8)["key"], "week:2026-11-09")
        # Any other weekday: Friday the 13th's week ends the Friday before.
        p = digest_period("week", local(2026, 11, 13, 9), 4, 8)
        self.assertEqual((p["start"], p["end"]), (local(2026, 11, 6), local(2026, 11, 13)))

    def test_month_ends(self):
        feb = digest_period("month", local(2026, 3, 1, 9), 0, 8)
        self.assertEqual((feb["start"], feb["end"]), (local(2026, 2, 1), local(2026, 3, 1)))
        self.assertEqual(feb["key"], "month:2026-02-01")
        jan = digest_period("month", local(2026, 3, 1, 7, 59), 0, 8)
        self.assertEqual((jan["start"], jan["end"]), (local(2026, 1, 1), local(2026, 2, 1)))
        dec = digest_period("month", local(2026, 1, 1, 9), 0, 8)
        self.assertEqual((dec["start"], dec["end"]), (local(2025, 12, 1), local(2026, 1, 1)))
        self.assertEqual(dec["key"], "month:2025-12-01")
        # 31 days across the March change: 30 days, 23 hours less one hour.
        mar = digest_period("month", local(2026, 4, 1, 9), 0, 8)
        self.assertEqual(mar["end"] - mar["start"], (31 * 24 - 1) * 3600)

    def test_exactly_one_push_across_a_daylight_saving_day(self):
        # Due 02:00 on the day the clock skips 02:00 -> 03:00.
        self.fill(local(2026, 3, 23, 1), 10, 100, False, 0.2)
        cfg = config(alerts={"digest": "weekly", "digest_weekday": 6, "digest_hour": 2})
        digest = self.digest(cfg)
        steady = 1000.0
        # Wall time from UTC, so every real minute of the transition is visited.
        for minute in range(0, 3 * 24 * 60):
            digest.observe(utc(2026, 3, 28, 12, 0, 0) + minute * 60, steady + minute * 60)
        self.assertEqual(len(self.sent), 1)


class ScheduleTests(Berlin):
    def test_fires_once_and_not_again_after_a_restart(self):
        self.known_week()
        now = local(2026, 11, 16, 8, 0, 30)
        digest = self.digest()
        digest.observe(now, 1000.0)
        self.assertEqual(len(self.sent), 1)
        title, body = self.sent[0][1], self.sent[0][2]
        self.assertEqual(title, "powermon weekly: €3.00 for 13.0 kWh")
        self.assertEqual(self.sent[0][3:], ("low", "bar_chart"))
        self.assertEqual(len(body.splitlines()), 4)
        digest.observe(now + 60, 1060.0)
        digest.observe(now + 3600, 4600.0)
        self.assertEqual(len(self.sent), 1)
        # A restart: a new object on the same database.
        again = self.digest()
        again.observe(now + 7200, 10.0)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.store.query("SELECT period FROM digest_sent")[0]["period"],
                         "week:2026-11-09")

    def test_checked_at_most_once_a_minute(self):
        self.known_week()
        digest = self.digest()
        digest.observe(local(2026, 11, 16, 7, 0), 1000.0)    # not due: nothing, and remembered
        digest.observe(local(2026, 11, 16, 8, 0), 1030.0)    # due, but 30 s later: skipped
        self.assertEqual(self.sent, [])
        digest.observe(local(2026, 11, 16, 8, 0, 31), 1061.0)
        self.assertEqual(len(self.sent), 1)

    def test_an_interrupted_daemon_catches_up_within_a_day_but_not_after(self):
        self.known_week()
        for now, expected in ((local(2026, 11, 16, 8, 0), 1), (local(2026, 11, 16, 23, 0), 1),
                              (local(2026, 11, 17, 7, 59), 1), (local(2026, 11, 17, 8, 0), 0),
                              (local(2026, 11, 19, 12, 0), 0), (local(2026, 11, 16, 7, 59), 0)):
            with self.subTest(now=datetime.fromtimestamp(now).isoformat()):
                self.sent.clear()
                self.store.execute("DELETE FROM digest_sent")
                self.digest().observe(now, 1000.0)
                self.assertEqual(len(self.sent), expected)

    def test_skipped_period_does_not_send_later_for_the_old_period(self):
        self.known_week()
        digest = self.digest()
        digest.observe(local(2026, 11, 19, 12), 1000.0)     # started three days late
        self.assertEqual(self.sent, [])
        # Next Monday it is that week's turn (empty here: nothing recorded, nothing pushed).
        self.fill(local(2026, 11, 16, 1), 5, 100, False, 0.2)
        digest.observe(local(2026, 11, 23, 8, 1), 2000.0)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("kWh", self.sent[0][1])

    def test_monthly(self):
        self.fill(local(2026, 10, 5), 20, 100, False, 0.2)
        digest = self.digest(config(alerts={"digest": "monthly"}))
        digest.observe(local(2026, 11, 1, 8, 5), 1000.0)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("monthly", self.sent[0][1])
        digest.observe(local(2026, 11, 8, 8, 5), 9000.0)
        self.assertEqual(len(self.sent), 1)

    def test_off_sends_nothing_and_writes_nothing(self):
        self.known_week()
        digest = self.digest(config(alerts={"digest": "off"}))
        digest.observe(local(2026, 11, 16, 8, 1), 1000.0)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.store.query("SELECT * FROM digest_sent"), [])

    def test_a_period_with_no_readings_is_marked_but_not_pushed(self):
        digest = self.digest()
        digest.observe(local(2026, 11, 16, 8, 1), 1000.0)
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.store.query("SELECT * FROM digest_sent")), 1)

    def test_a_failed_marker_write_is_retried_and_does_not_push(self):
        self.known_week()
        digest = self.digest()
        real = self.store.set_digest_sent
        self.store.set_digest_sent = lambda *a: (_ for _ in ()).throw(sqlite3.OperationalError("full"))
        with self.assertRaises(sqlite3.OperationalError):
            digest.observe(local(2026, 11, 16, 8, 1), 1000.0)
        self.assertEqual(self.sent, [])
        self.store.set_digest_sent = real
        digest.observe(local(2026, 11, 16, 8, 3), 1100.0)
        self.assertEqual(len(self.sent), 1)


class SettingsTests(unittest.TestCase):
    def test_values_are_coerced_and_bounded(self):
        self.assertEqual(coerce_setting("alerts.digest", " Weekly "), "weekly")
        self.assertEqual(coerce_setting("alerts.digest_weekday", "3"), 3)
        self.assertIsInstance(coerce_setting("alerts.digest_hour", 8.0), int)
        for name, bad in (("alerts.digest", "daily"), ("alerts.digest_weekday", 7),
                          ("alerts.digest_weekday", 2.5), ("alerts.digest_hour", 24),
                          ("alerts.digest_hour", -1), ("alerts.digest_hour", True)):
            with self.subTest(name=name, bad=bad), self.assertRaises(ValueError):
                coerce_setting(name, bad)

    def test_the_constructor_rejects_what_the_form_would(self):
        for bad in ({"digest": "daily"}, {"digest_weekday": 9}, {"digest_hour": 24}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                build_policies(config(alerts=bad), None)
        self.assertEqual(build_policies(config(), None)["digest"].mode, "off")

    def test_an_old_database_gains_the_marker_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE samples (ts REAL PRIMARY KEY, total_w REAL, cpu_w REAL, "
                       "gpu_w REAL, other_w REAL, cpu_pct REAL, ram_pct REAL, gpu_util REAL, "
                       "gpu_mem_pct REAL, cpu_temp REAL, gpu_temp REAL, busy INTEGER)")
            db.commit()
            db.close()
            store = Store(path)
            try:
                self.assertEqual(store.query("SELECT * FROM digest_sent"), [])
            finally:
                store.db.close()


class TestRouteTests(Berlin):
    def serve(self, demo=False):
        self.known_week()
        # The route asks the clock for "now": hold it on the Monday after the known week.
        patcher = mock.patch("time.time", return_value=local(2026, 11, 16, 9))
        patcher.start()
        self.addCleanup(patcher.stop)
        cfg = config(alerts={"digest": "weekly"})
        monitor = types.SimpleNamespace(demo=demo, digest=self.digest(cfg))
        H = type("H", (Handler,), {"cfg": cfg, "cfg_path": Path(self.tmp.name) / "config.toml",
                                   "monitor": monitor, "store": self.store, "keys": [],
                                   "throttle": None, "trusted_proxies": []})
        server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}/api/digest/test"

    def post(self, url, headers=None):
        h = {"Content-Type": "application/json", "X-Powermon-Write": "1"} if headers is None else headers
        req = urllib.request.Request(url, method="POST", data=b"{}", headers=h)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_sends_marked_test_leaves_the_marker_and_is_rate_limited(self):
        url = self.serve()
        status, body = self.post(url)
        self.assertEqual(status, 200, body)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][1], "powermon weekly (test): €3.00 for 13.0 kWh")
        self.assertEqual(self.store.query("SELECT * FROM digest_sent"), [])
        status, body = self.post(url)
        self.assertEqual(status, 429)
        self.assertIn("error", body)
        self.assertEqual(len(self.sent), 1)
        # The schedule is untouched: the real digest still goes out.
        self.digest().observe(local(2026, 11, 16, 8, 1), 1.0)
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn("(test)", self.sent[1][1])

    def test_needs_the_write_guards(self):
        url = self.serve()
        self.assertEqual(self.post(url, headers={"Content-Type": "application/json"})[0], 403)
        self.assertEqual(self.sent, [])

    def test_demo_never_sends(self):
        status, body = self.post(self.serve(demo=True))
        self.assertEqual(status, 409)
        self.assertEqual(self.sent, [])

    def test_without_a_channel_it_says_so(self):
        cfg = config(alerts={"digest": "weekly", "ntfy_url": ""})
        monitor = types.SimpleNamespace(demo=False, digest=self.digest(cfg))
        self.assertEqual(powermon.digest_test(monitor, time.time(), 1.0)[0], 409)


class DemoTests(unittest.TestCase):
    def test_the_sampler_skips_the_digest_in_demo_and_calls_it_otherwise(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved = {k: getattr(Handler, k, None) for k in (
                "monitor", "store", "cfg", "cfg_path", "keys", "trusted_proxies", "throttle",
                "tls", "peers")}
            monitor = build_demo(Path(tmp))
            try:
                calls = []
                monitor.digest = types.SimpleNamespace(observe=lambda *a: calls.append(a))
                monitor.sample_once()
                self.assertEqual(calls, [])
                monitor.demo = False
                monitor.sample_once()
                self.assertEqual(len(calls), 1)
                # ...and the API works in the demo.
                digest = powermon.digest_payload(monitor.store, monitor.cfg, "week", time.time())
                self.assertEqual(set(digest), {"title", "lines", "data"})
                self.assertGreaterEqual(len(digest["lines"]), 3)
            finally:
                monitor.store.db.close()
                for k, v in saved.items():
                    setattr(Handler, k, v)


if __name__ == "__main__":
    unittest.main()
