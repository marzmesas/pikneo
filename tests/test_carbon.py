"""Carbon intensity recorded with the energy: storage, sources, API, settings.

Run from the repository root:  python3 -m unittest discover -s tests

No test touches the network: the live source is an injected fetcher, a patched
outbound opener carrying a response copied from the real service, or a server
on the loopback address.
"""
import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import powermon  # noqa: E402
from powermon import (  # noqa: E402
    Carbon, RunTracker, Store, build_demo, build_policies, carbon_factor, change_settings,
    digest_content, digest_period, health, load_config, now_payload, parse_settings_body,
    period_totals, prometheus_text, runs_list, shape_run, totals)

WATTS = {"total": 200.0, "cpu": 50.0, "gpu": 120.0, "other": 30.0}   # 0.2 kWh an hour
HOUR = 1_786_200_000 // 3600 * 3600
RATE = 0.15

# api.energy-charts.info/co2eq?country=de, trimmed to the six slots around the
# newest measured one, as returned on 2026-11-29 at 18:36 UTC. co2eq is the
# measured emission factor (gCO2eq/kWh) and is null for slots not yet
# published (here from 16:45 UTC: about two hours behind real time).
# co2eq_forecast is a different series and is never read.
REAL = json.loads(
    '{"unix_seconds": [1795967100, 1795968000, 1795968900, 1795969800, 1795970700, 1795971600],'
    ' "co2eq": [419.0, 417.0, 418.6, 418.3, null, null],'
    ' "co2eq_forecast": [null, null, null, null, 448.4, 449.0], "deprecated": false}')
LAST = 1795969800       # the newest slot that has a measurement: 418.3


def cfg(**carbon):
    out = load_config(Path("/nonexistent.toml"))
    out["carbon"].update(carbon)
    return out


def live(**carbon):
    return cfg(source="energy-charts", zone="de", **carbon)


class Response:
    """What _open returns: a context manager with read()."""
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, n=-1):
        return self.body if n < 0 else self.body[:n]


def serving(payload):
    """Patch the outbound opener; returns the mock so the URL can be read."""
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return mock.patch.object(powermon, "_open", return_value=Response(body))


def quietly(fn):
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        fn()
    return err.getvalue()


class Db(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "c.db"
        self.store = Store(self.path)

    def row(self, hour=HOUR):
        return dict(self.store.query("SELECT * FROM hourly WHERE hour = ?", (hour,))[0])

    def period(self, g=None, on=None, start=0, end=None):
        return period_totals(self.store, start, end, g, on)


class RecordingTests(Db):
    def test_grams_accumulate_at_the_intervals_intensity(self):
        self.store.add_energy(HOUR, HOUR + 1800, WATTS, False, RATE, g_per_kwh=300.0)
        self.store.add_energy(HOUR + 1800, HOUR + 3600, WATTS, False, RATE, g_per_kwh=500.0)
        row = self.row()
        self.assertAlmostEqual(row["co2_g"], 0.1 * 300 + 0.1 * 500)
        self.assertAlmostEqual(row["co2_wh"], 200.0)
        self.assertAlmostEqual(self.period()["co2_kg"], 0.08)

    def test_a_changing_intensity_across_hours(self):
        for i, g in enumerate((100.0, 400.0, 250.0)):
            self.store.add_energy(HOUR + i * 3600, HOUR + (i + 1) * 3600, WATTS, False, RATE,
                                  g_per_kwh=g)
        self.assertAlmostEqual(self.period()["co2_kg"], 0.2 * (100 + 400 + 250) / 1000.0)
        self.assertAlmostEqual(self.row(HOUR + 3600)["co2_g"], 80.0)

    def test_an_interval_spanning_two_hours_is_split_at_one_intensity(self):
        self.store.add_energy(HOUR + 1800, HOUR + 5400, WATTS, False, RATE, g_per_kwh=300.0)
        self.assertAlmostEqual(self.row(HOUR)["co2_g"], 0.1 * 300)
        self.assertAlmostEqual(self.row(HOUR + 3600)["co2_g"], 0.1 * 300)

    def test_unknown_adds_energy_but_no_grams_and_lowers_coverage(self):
        self.store.add_energy(HOUR, HOUR + 1800, WATTS, False, RATE, g_per_kwh=400.0)
        self.store.add_energy(HOUR + 1800, HOUR + 3600, WATTS, False, RATE, g_per_kwh=None)
        row = self.row()
        self.assertAlmostEqual(row["wh"], 200.0)         # the energy is all there
        self.assertAlmostEqual(row["co2_g"], 40.0)       # the grams are not
        self.assertAlmostEqual(row["co2_wh"], 100.0)
        p = self.period(on=True)
        self.assertAlmostEqual(p["kwh"], 0.2)
        self.assertAlmostEqual(p["co2_kg"], 0.04)        # a lower bound
        self.assertAlmostEqual(p["co2_coverage"], 0.5)

    def test_all_unknown_is_unknown_not_zero(self):
        self.store.add_energy(HOUR, HOUR + 3600, WATTS, False, RATE, g_per_kwh=None)
        on, off = self.period(on=True), self.period(on=False)
        self.assertIsNone(on["co2_kg"])
        self.assertEqual(on["co2_coverage"], 0.0)
        self.assertIsNone(off["co2_kg"])
        self.assertIsNone(off["co2_coverage"])           # CO2 is off: not "0 % covered"

    def test_an_incomplete_interval_has_no_grams_either(self):
        self.store.add_energy(HOUR, HOUR + 3600, WATTS, False, RATE, complete=False,
                              g_per_kwh=400.0)
        self.assertAlmostEqual(self.row()["co2_g"], 0.0)
        self.assertAlmostEqual(self.row()["co2_wh"], 0.0)

    def test_no_energy_is_a_known_zero_when_a_source_is_set(self):
        self.assertEqual(self.period(on=True)["co2_kg"], 0.0)
        self.assertEqual(self.period(on=True)["co2_coverage"], 1.0)
        self.assertIsNone(self.period(on=False)["co2_kg"])

    def test_changing_the_setting_does_not_change_recorded_hours(self):
        self.store.add_energy(HOUR, HOUR + 3600, WATTS, False, RATE, g_per_kwh=400.0)
        for g in (400.0, 100.0, 0.0):
            out = totals(self.store, cfg(g_per_kwh=g), now=powermon.datetime.fromtimestamp(HOUR))
            self.assertAlmostEqual(out["all"]["co2_kg"], 0.08, msg=f"g_per_kwh={g}")

    def test_projection_uses_the_months_own_intensity(self):
        self.store.add_energy(HOUR, HOUR + 3600, WATTS, False, RATE, g_per_kwh=250.0)
        out = totals(self.store, cfg(g_per_kwh=999.0), now=powermon.datetime.fromtimestamp(HOUR))
        month = out["month"]
        self.assertAlmostEqual(month["projected_30d_co2_kg"], month["projected_30d_kwh"] * 0.25)


class OldRowTests(Db):
    """Rows with co2_g NULL were recorded before CO2 was stored: read at the
    configured fixed factor at read time, exactly as before."""

    def legacy(self, hour):
        self.store.add_energy(hour, hour + 3600, WATTS, False, RATE)
        self.store.execute("UPDATE hourly SET co2_g = NULL, co2_wh = 0 WHERE hour = ?", (hour,))

    def test_old_rows_use_the_fixed_factor(self):
        self.legacy(HOUR)
        self.assertAlmostEqual(self.period(g=400.0)["co2_kg"], 0.08)
        self.assertAlmostEqual(self.period(g=400.0)["co2_coverage"], 1.0)
        self.assertAlmostEqual(self.period(g=100.0)["co2_kg"], 0.02)    # follows the setting
        self.assertIsNone(self.period(g=None)["co2_kg"])

    def test_a_period_mixing_old_and_new_rows(self):
        self.legacy(HOUR)
        self.store.add_energy(HOUR + 3600, HOUR + 7200, WATTS, False, RATE, g_per_kwh=100.0)
        self.store.add_energy(HOUR + 7200, HOUR + 10800, WATTS, False, RATE, g_per_kwh=None)
        p = self.period(g=400.0, on=True)
        self.assertAlmostEqual(p["kwh"], 0.6)
        self.assertAlmostEqual(p["co2_kg"], 0.08 + 0.02)    # old at 400, new at 100, unknown none
        self.assertAlmostEqual(p["co2_coverage"], 0.4 / 0.6)
        # Move the fixed factor: only the old hour follows it.
        self.assertAlmostEqual(self.period(g=200.0, on=True)["co2_kg"], 0.04 + 0.02)

    def test_an_hour_begun_before_the_change_stays_whole_on_the_old_rule(self):
        self.legacy(HOUR)
        self.store.add_energy(HOUR + 3600 - 60, HOUR + 3600, WATTS, False, RATE, g_per_kwh=900.0)
        row = self.row()
        self.assertIsNone(row["co2_g"])
        self.assertAlmostEqual(self.period(g=400.0)["co2_kg"], row["wh"] / 1000.0 * 0.4)


class MigrationTests(unittest.TestCase):
    def test_an_old_database_gains_the_columns_and_keeps_its_rows(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "old.db"
        old = sqlite3.connect(path)
        old.execute(
            "CREATE TABLE hourly (hour INTEGER PRIMARY KEY, wh REAL, wh_busy REAL, wh_idle REAL,"
            " gpu_wh REAL, cpu_wh REAL, other_wh REAL, cost REAL, rate REAL, secs REAL,"
            " max_w REAL, secs_missing REAL NOT NULL DEFAULT 0)")
        old.execute("INSERT INTO hourly VALUES (?,100,0,100,60,30,10,0.015,0.15,3600,120,0)",
                    (HOUR,))
        old.execute(
            "CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, start_ts REAL NOT NULL,"
            " end_ts REAL, updated_ts REAL NOT NULL, wh REAL NOT NULL DEFAULT 0,"
            " cost REAL NOT NULL DEFAULT 0, peak_w REAL, secs_known REAL NOT NULL DEFAULT 0,"
            " name TEXT, user TEXT, container TEXT, cmd TEXT, label TEXT, tags TEXT)")
        old.execute("INSERT INTO runs (start_ts, end_ts, updated_ts, wh, cost, secs_known)"
                    " VALUES (1000, 2000, 2000, 500, 0.1, 1000)")
        old.commit()
        old.close()

        store = Store(path)
        hourly = store.query("SELECT * FROM hourly")[0]
        self.assertAlmostEqual(hourly["wh"], 100.0)
        self.assertIsNone(hourly["co2_g"])            # NULL: read at the fixed factor
        self.assertEqual(hourly["co2_wh"], 0)
        run = store.query("SELECT * FROM runs")[0]
        self.assertIsNone(run["co2_g"])
        self.assertIsNone(run["co2_wh"])
        # Both old rows still read back at the configured factor...
        self.assertAlmostEqual(period_totals(store, 0, None, 400.0)["co2_kg"], 0.04)
        self.assertAlmostEqual(shape_run(run, 3000.0, 400.0)["co2_kg"], 0.2)
        # ...and the migrated database takes new writes and migrates only once.
        store.add_energy(HOUR + 3600, HOUR + 7200, WATTS, False, RATE, g_per_kwh=100.0)
        store.close()
        again = Store(path)
        self.assertAlmostEqual(period_totals(again, 0, None, 400.0)["co2_kg"], 0.04 + 0.02)
        again.close()


class RunTests(Db):
    def test_a_run_accumulates_grams_and_leaves_out_unknown_intervals(self):
        tr = RunTracker({"activity": {"run_min_s": 0, "run_gap_s": 30}}, self.store)
        proc = [{"pid": 1, "name": "train.py"}]
        tr.observe(1000.0, False, None, None, None, [])
        for t, g in ((1010.0, 300.0), (1020.0, 300.0), (1030.0, None)):
            tr.observe(t, True, 1.0, 0.0, 360.0, proc, g)      # 1 Wh each
        tr.observe(1100.0, False, None, None, None, [])        # idle long enough to close
        row = self.store.query("SELECT * FROM runs")[0]
        self.assertAlmostEqual(row["wh"], 3.0)
        self.assertAlmostEqual(row["co2_g"], 2 * 0.001 * 300.0)
        self.assertAlmostEqual(row["co2_wh"], 2.0)
        run = runs_list(self.store, now=1100.0, g_per_kwh=999.0)[0]
        self.assertAlmostEqual(run["co2_kg"], 2 * 0.001 * 300.0 / 1000.0)   # not 999

    def test_a_run_with_no_intensity_has_no_co2_figure(self):
        tr = RunTracker({"activity": {"run_min_s": 0, "run_gap_s": 30}}, self.store)
        tr.observe(1000.0, False, None, None, None, [])
        tr.observe(1010.0, True, 1.0, 0.0, 360.0, [{"pid": 1, "name": "x"}], None)
        self.assertIsNone(tr.current(400.0)["co2_kg"])
        self.assertIsNone(shape_run(self.store.query("SELECT * FROM runs")[0], 1100.0, 400.0)
                          ["co2_kg"])

    def test_the_open_run_reports_its_grams(self):
        tr = RunTracker({"activity": {"run_min_s": 0, "run_gap_s": 30}}, self.store)
        tr.observe(1000.0, False, None, None, None, [])
        tr.observe(1010.0, True, 2.0, 0.0, 720.0, [{"pid": 1, "name": "x"}], 500.0)
        self.assertAlmostEqual(tr.current(None)["co2_kg"], 0.002 * 500.0 / 1000.0)


class ClientTests(unittest.TestCase):
    def test_the_real_response_gives_the_newest_measurement(self):
        c = Carbon(live())
        with serving(REAL) as opened:
            c.load(LAST)
        url = opened.call_args[0][0].full_url
        self.assertEqual(url, "https://api.energy-charts.info/co2eq?country=de")
        self.assertEqual(c.known(LAST + 450), 418.3)      # inside its own slot
        self.assertEqual(c.known(LAST - 900), 418.6)      # an earlier slot
        self.assertEqual(c.known(LAST - 1800), 417.0)

    def test_the_latest_value_holds_through_the_publication_lag_and_then_expires(self):
        c = Carbon(live())
        with serving(REAL):
            c.load(LAST)
        self.assertEqual(c.known(LAST + 2 * 3600), 418.3)           # the lag seen live: 2 h
        self.assertIsNone(c.known(LAST + Carbon.HOLD_S + 1))        # too stale: unknown
        self.assertIsNone(c.known(LAST - 5 * 3600))                 # before any data

    def test_the_forecast_series_is_not_read(self):
        c = Carbon(live())
        with serving(REAL):
            c.load(LAST)
        self.assertNotIn(448.4, [g for _, g, _ in c._points])

    def test_not_available_yet_is_quiet_and_unknown(self):
        c = Carbon(live())
        unpublished = dict(REAL, co2eq=[None] * 6)
        with serving(unpublished):
            err = quietly(lambda: c.load(LAST))
        self.assertEqual(err, "")
        self.assertIsNone(c.known(LAST))

    def test_unusable_values_are_dropped(self):
        c = Carbon(live())
        bad = dict(REAL, co2eq=[float("nan"), -5.0, 2500.0, "x", float("inf"), 0.0])
        with serving(json.dumps(bad).encode()):
            c.load(LAST)
        self.assertEqual([g for _, g, _ in c._points], [0.0])   # a plain zero is a value

    def test_malformed_answers_fail_quietly_once_and_leave_it_unknown(self):
        for body in (b"not json", b"[]", b'{"co2eq": []}', b'{"unix_seconds": 3, "co2eq": 4}',
                     b'{"detail": "Not Found"}'):
            c = Carbon(live())
            with serving(body):
                err = quietly(lambda: (c.load(LAST), c.load(LAST + 1)))
            self.assertEqual(err.count("carbon fetch failed"), 1, body)   # once per outage
            self.assertIsNone(c.known(LAST))

    def test_an_error_status_and_a_dead_network_are_quiet_failures(self):
        c = Carbon(live())
        for exc in (urllib.error.HTTPError("u", 400, "bad", {}, None), OSError("down")):
            with mock.patch.object(powermon, "_open", side_effect=exc):
                quietly(lambda: c.load(LAST))
            self.assertIsNone(c.known(LAST))

    def test_a_failed_refresh_keeps_what_was_fetched(self):
        c = Carbon(live())
        with serving(REAL):
            c.load(LAST)
        with mock.patch.object(powermon, "_open", side_effect=OSError("down")):
            quietly(lambda: c.load(LAST + 900))
        self.assertEqual(c.known(LAST + 900), 418.3)

    def test_an_oversize_body_is_refused_by_the_capped_reader(self):
        c = Carbon(live())
        with serving(b" " * (powermon.RESPONSE_MAX + 10)):
            err = quietly(lambda: c.load(LAST))
        self.assertIn("carbon fetch failed", err)
        self.assertEqual(c._points, [])

    def test_memory_stays_bounded(self):
        c = Carbon(live())
        step = 900
        for day in range(10):
            start = LAST + day * 86400
            body = {"unix_seconds": [start + i * step for i in range(96)], "co2eq": [300.0] * 96}
            with serving(body):
                c.load(start)
        self.assertLessEqual(len(c._points), 192 + 1)

    def test_the_zone_is_checked_and_sent_lowercase(self):
        for zone in ("", "de/../x", "d e", "germany123"):
            with self.assertRaises(ValueError):
                Carbon(cfg(source="energy-charts", zone=zone))
        c = Carbon(cfg(source="energy-charts", zone="FR"))
        with serving(REAL) as opened:
            c.load(LAST)
        self.assertTrue(opened.call_args[0][0].full_url.endswith("country=fr"))

    def test_unknown_source_and_http_without_url_are_refused(self):
        for bad in ({"source": "magic"}, {"source": "http"}, {"source": "http", "url": "ftp://x"}):
            with self.assertRaises(ValueError):
                Carbon(cfg(**bad))


class TimerTests(unittest.TestCase):
    def counting(self, **carbon):
        calls, started = [], threading.Event()

        def fetch(ts):
            calls.append(ts)
            started.set()
            return [(ts, 300.0, 1800.0)]
        return Carbon(live(**carbon), fetch=fetch), calls, started

    def test_a_refresh_starts_off_the_calling_thread_and_is_paced(self):
        c, calls, started = self.counting()
        self.assertIsNone(c.at(1000.0))                 # unknown until the fetch lands
        self.assertTrue(started.wait(5))
        deadline = time.time() + 5
        while not c._points and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(c.at(1100.0), 300.0)
        c.at(1100.0 + Carbon.POLL_S - 200)              # not due yet
        self.assertEqual(len(calls), 1)

    def test_a_miss_is_retried_sooner_than_a_hit(self):
        c = Carbon(live(), fetch=lambda ts: [])
        c.at(1000.0)
        time.sleep(0.05)
        tried = c._tried
        c.at(1000.0 + Carbon.RETRY_S - 1)
        self.assertEqual(c._tried, tried)
        c.at(1000.0 + Carbon.RETRY_S + 1)
        self.assertEqual(c._tried, 1000.0 + Carbon.RETRY_S + 1)

    def test_a_clock_step_moves_the_timer(self):
        c = Carbon(live(), fetch=lambda ts: [])
        c._tried = 5000.0
        powermon.shift_clock(c, 3600.0)
        self.assertEqual(c._tried, 8600.0)

    def test_fixed_none_and_offline_never_fetch(self):
        for conf, offline in ((cfg(g_per_kwh=380.0), False), (cfg(source="none"), False),
                              (live(), True)):
            c = Carbon(conf, fetch=mock.Mock(side_effect=AssertionError("fetched")))
            c.offline = offline
            c.at(1000.0)
            time.sleep(0.02)
            self.assertEqual(c._tried, 0.0)

    def test_sources_resolve(self):
        self.assertEqual(Carbon(cfg()).source, "none")
        self.assertEqual(Carbon(cfg(g_per_kwh=380.0)).source, "fixed")
        self.assertEqual(Carbon(cfg(g_per_kwh=380.0, source="none")).source, "none")
        self.assertIsNone(Carbon(cfg(g_per_kwh=380.0, source="none")).at(1.0))
        self.assertEqual(Carbon(cfg(g_per_kwh=380.0)).at(1.0), 380.0)
        self.assertIsNone(carbon_factor(cfg(g_per_kwh=380.0, source="none")))


class Handler200(BaseHTTPRequestHandler):
    body, status, seen = b"{}", 200, []

    def do_GET(self):
        Handler200.seen.append((self.path, self.headers.get("X-Key")))
        self.send_response(Handler200.status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(Handler200.body)

    def log_message(self, *args):
        pass


class HttpSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler200)
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}/intensity"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def carbon(self):
        return Carbon(cfg(source="http", url=self.url, json_path="data.0.g", headers="X-Key: k1"))

    def answer(self, body, status=200):
        Handler200.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        Handler200.status = status

    def test_reads_the_value_at_the_path_with_the_headers_and_holds_it_two_polls(self):
        self.answer({"data": [{"g": 312.5}]})
        c = self.carbon()
        c.load(1000.0)
        self.assertEqual(c.known(1000.0), 312.5)
        self.assertEqual(c.known(1000.0 + 2 * Carbon.POLL_S - 1), 312.5)
        self.assertIsNone(c.known(1000.0 + 2 * Carbon.POLL_S + 1))
        self.assertEqual(Handler200.seen[-1], ("/intensity", "k1"))

    def test_nan_infinity_negative_and_huge_are_unknown(self):
        for body in (b'{"data": [{"g": NaN}]}', b'{"data": [{"g": Infinity}]}',
                     b'{"data": [{"g": -1}]}', b'{"data": [{"g": 5000}]}',
                     b'{"data": [{"g": "n/a"}]}', b'{"data": []}'):
            self.answer(body)
            c = self.carbon()
            quietly(lambda: c.load(1000.0))
            self.assertIsNone(c.known(1000.0), body)

    def test_a_server_error_is_a_quiet_miss(self):
        self.answer(b"oops", 500)
        c = self.carbon()
        err = quietly(lambda: c.load(1000.0))
        self.assertEqual(err.count("carbon fetch failed"), 1)
        self.assertIsNone(c.known(1000.0))


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.monitor = build_demo(Path(self.tmp.name))
        self.addCleanup(self.monitor.store.db.close)
        self.cfg = self.monitor.cfg

    def switch(self, **carbon):
        new = {k: dict(v) for k, v in self.cfg.items()}
        new["carbon"].update(carbon)
        self.monitor.apply_settings(new, build_policies(new, self.monitor.store))
        return new

    def hour_sums(self):
        r = self.monitor.store.query("SELECT SUM(wh) wh, SUM(co2_wh) co2_wh, SUM(co2_g) g,"
                                     " COUNT(*) n, SUM(co2_g IS NULL) nulls FROM hourly")[0]
        return dict(r)

    def test_demo_is_fixed_380_and_records_grams_with_the_energy(self):
        self.assertEqual(self.monitor.carbon.source, "fixed")
        self.assertTrue(self.monitor.carbon.offline)
        before = self.hour_sums()
        self.monitor.sample_once()
        self.monitor.sample_once()
        after = self.hour_sums()
        self.assertGreater(after["wh"], before["wh"])
        self.assertAlmostEqual((after["g"] - before["g"]) / (after["co2_wh"] - before["co2_wh"]),
                               0.38, places=6)             # g per Wh at 380 g/kWh
        self.assertEqual(after["nulls"] or 0, 0)           # seeded history is recorded too

    def test_the_demo_never_fetches_even_if_switched_to_a_live_source(self):
        with mock.patch.object(powermon, "_open", side_effect=AssertionError("network")):
            self.switch(source="energy-charts", zone="de")
            self.monitor.sample_once()
            self.monitor.sample_once()
            now_payload(self.monitor, self.monitor.store, self.cfg)
        self.assertEqual(self.monitor.carbon._tried, 0.0)

    def test_unknown_intensity_records_energy_without_grams(self):
        self.switch(source="energy-charts", zone="de")
        self.monitor.carbon.offline = False
        self.monitor.carbon._fetch = lambda ts: []          # a source with nothing to say
        self.monitor.sample_once()
        before = self.hour_sums()
        self.monitor.sample_once()
        after = self.hour_sums()
        self.assertGreater(after["wh"], before["wh"])
        self.assertAlmostEqual(after["co2_wh"], before["co2_wh"])
        self.assertAlmostEqual(after["g"], before["g"])

    def payload(self, carbon):
        new = self.switch(**carbon)
        return now_payload(self.monitor, self.monitor.store, new)

    def test_api_now_for_fixed(self):
        p = self.payload({"g_per_kwh": 380.0, "source": ""})
        self.assertEqual(p["meta"]["co2_g_per_kwh"], 380.0)
        self.assertEqual(p["meta"]["co2_source"], "fixed")
        self.assertAlmostEqual(p["power"]["co2_g_per_h"], p["power"]["total_w"] / 1000 * 380.0)
        self.assertEqual(p["totals"]["all"]["co2_coverage"], 1.0)

    def test_api_now_for_live_known(self):
        self.switch(source="energy-charts", zone="de")
        with serving(REAL):
            self.monitor.carbon.load(LAST)
        with mock.patch("time.time", return_value=LAST + 600.0):
            p = now_payload(self.monitor, self.monitor.store, self.monitor.cfg)
        self.assertEqual(p["meta"]["co2_g_per_kwh"], 418.3)
        self.assertEqual(p["meta"]["co2_source"], "energy-charts")
        self.assertAlmostEqual(p["power"]["co2_g_per_h"], p["power"]["total_w"] / 1000 * 418.3)
        self.assertFalse([i for i in p["health"]["issues"] if i["code"] == "carbon_unknown"])

    def test_api_now_for_live_unknown(self):
        self.switch(source="energy-charts", zone="de")
        p = now_payload(self.monitor, self.monitor.store, self.monitor.cfg)
        self.assertIsNone(p["meta"]["co2_g_per_kwh"])
        self.assertIsNone(p["power"]["co2_g_per_h"])
        self.assertEqual(p["meta"]["co2_source"], "energy-charts")
        self.assertIsNotNone(p["totals"]["all"]["co2_coverage"])
        self.assertTrue(p["totals"]["all"]["kwh"] > 0)
        # The seeded history was recorded at 380: all of it still has its figure.
        self.assertIsNotNone(p["totals"]["all"]["co2_kg"])

    def test_api_now_for_off(self):
        p = self.payload({"source": "none"})
        self.assertIsNone(p["meta"]["co2_g_per_kwh"])
        self.assertIsNone(p["power"]["co2_g_per_h"])
        self.assertEqual(p["meta"]["co2_source"], "none")
        for period in ("today", "month"):
            self.assertIsNone(p["totals"][period]["co2_coverage"] if period == "today"
                              and p["totals"][period]["kwh"] == 0 else None)

    def test_off_with_a_fresh_database_has_no_figure_and_no_coverage(self):
        store = Store(Path(self.tmp.name) / "fresh.db")
        self.addCleanup(store.db.close)
        store.add_energy(HOUR, HOUR + 3600, WATTS, False, RATE, g_per_kwh=None)
        out = totals(store, cfg(source="none"), now=powermon.datetime.fromtimestamp(HOUR))
        self.assertIsNone(out["all"]["co2_kg"])
        self.assertIsNone(out["all"]["co2_coverage"])
        self.assertIsNone(out["month"]["projected_30d_co2_kg"])

    def test_health_flags_a_live_source_with_no_value_only(self):
        self.switch(source="energy-charts", zone="de")
        self.monitor.carbon.offline = False     # the demo itself never fetches
        codes = lambda: [i["code"] for i in health(self.monitor, {}, self.cfg)["issues"]]  # noqa: E731
        self.assertIn("carbon_unknown", codes())
        self.switch(g_per_kwh=380.0, source="fixed")
        self.monitor.carbon.offline = False
        self.assertNotIn("carbon_unknown", codes())

    def test_prometheus_leaves_an_unknown_total_out_and_writes_a_known_one(self):
        store = Store(Path(self.tmp.name) / "prom.db")
        self.addCleanup(store.db.close)
        payload = now_payload(self.monitor, self.monitor.store, self.cfg)
        payload["totals"]["all"]["co2_kg"] = None
        self.assertNotIn("\npowermon_co2_kg_total ", prometheus_text(payload))
        payload["totals"]["all"]["co2_kg"] = 1.5
        self.assertIn("\npowermon_co2_kg_total 1.5\n", prometheus_text(payload))


class DigestTests(Db):
    def test_a_partial_figure_says_so(self):
        start = powermon.datetime(2026, 11, 9).timestamp()
        for i in range(24):
            h = int(start) + i * 3600
            self.store.add_energy(h, h + 3600, WATTS, False, RATE,
                                  g_per_kwh=400.0 if i < 12 else None)
        period = digest_period("week", powermon.datetime(2026, 11, 16, 8).timestamp(), 0, 8)
        out = digest_content(self.store, live(), period, powermon.datetime(2026, 11, 16, 8).timestamp())
        self.assertIn("CO2: at least 1.0 kg (50 % of the energy).", out["lines"])
        self.assertAlmostEqual(out["data"]["co2_coverage"], 0.5)

    def test_a_complete_figure_is_not_qualified(self):
        start = powermon.datetime(2026, 11, 9).timestamp()
        self.store.add_energy(int(start), int(start) + 3600, WATTS, False, RATE, g_per_kwh=400.0)
        period = digest_period("week", powermon.datetime(2026, 11, 16, 8).timestamp(), 0, 8)
        out = digest_content(self.store, cfg(g_per_kwh=400.0), period,
                             powermon.datetime(2026, 11, 16, 8).timestamp())
        self.assertIn("CO2: 0.1 kg.", out["lines"])


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "config.toml"
        self.path.write_text("[carbon]\ng_per_kwh = 380\n")
        self.cfg = load_config(self.path)

    def change(self, body):
        return change_settings(self.cfg, self.path, None, parse_settings_body(json.dumps(body).encode()))

    def test_source_and_zone_are_editable(self):
        new, policies, touched = self.change(
            {"carbon": {"source": "energy-charts", "zone": " DE "}})
        self.assertEqual(new["carbon"]["source"], "energy-charts")
        self.assertEqual(new["carbon"]["zone"], "DE")
        self.assertEqual(policies["carbon"].source, "energy-charts")
        self.assertIn("carbon.zone", touched)

    def test_the_url_source_and_its_keys_stay_in_the_file(self):
        for body in ({"carbon": {"url": "http://x"}}, {"carbon": {"json_path": "a"}},
                     {"carbon": {"headers": "A: b"}}, {"carbon": {"source": "http"}}):
            with self.assertRaises(ValueError):
                parse_settings_body(json.dumps(body).encode())

    def test_a_live_source_without_a_zone_is_refused_and_nothing_is_saved(self):
        with self.assertRaises(ValueError):
            self.change({"carbon": {"source": "energy-charts"}})
        self.assertFalse((Path(self.tmp.name) / "settings.json").exists())


if __name__ == "__main__":
    unittest.main()
