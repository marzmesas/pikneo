"""Tracked runs: runs a job declares itself (POST /api/track, pikneo.track()).

Run from the repository root:  python3 -m unittest discover -s tests

The server side is driven by a fake clock (see test_robustness.MonitorCase);
the Python API runs against the demo server in this process, a dead port and
a socket that never answers.
"""
import csv
import io
import json
import math
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import warnings
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pikneo  # noqa: E402
from pikneo import (ROUTES, Handler, IdleAlert, Notifier, Store, build_demo,  # noqa: E402
                    hash_token, parse_trusted_proxies, run_fields, runs_csv, runs_list)
from test_robustness import START, FlakyConnection, FlatCpu, MonitorCase, StubGpu, config  # noqa: E402


_QUIET = mock.patch("sys.stderr", io.StringIO())   # the daemon's log lines


def setUpModule():
    _QUIET.start()


def tearDownModule():
    _QUIET.stop()


class UnreadableGpu(StubGpu):
    """A GPU whose power sensor fails on command: the interval is then incomplete."""

    def __init__(self):
        super().__init__()
        self.broken = False

    def sample(self):
        out = super().sample()
        if self.broken:
            out["power_w"] = None
        return out


def wh(watts, seconds):
    return watts * seconds / 3600.0


class TrackCase(MonitorCase):
    def open(self, **fields):
        return self.m.tracked.open(fields, self.clock.wall)

    def stop(self, rid, status="done"):
        self.assertTrue(self.m.tracked.stop(rid, status, self.clock.wall, self.m._write))

    def row(self, rid):
        live = self.m.tracked.rows().get(rid, {})
        return {**dict(self.store.query("SELECT * FROM runs WHERE id=?", (rid,))[0]), **live}

    def hourly(self):
        return dict(self.store.query("SELECT SUM(wh) wh, SUM(cost) cost, SUM(co2_g) co2_g,"
                                     " SUM(secs) secs FROM hourly")[0])

    def autos(self):
        return self.store.query("SELECT * FROM runs WHERE COALESCE(source, 'auto') = 'auto'"
                                " ORDER BY id")


class EnergyTests(TrackCase):
    def test_a_run_gets_what_hourly_booked_across_an_hour_and_a_price_change(self):
        cfg = config(tariff={"mode": "tou", "tou_weekday": "0-12=0.10, 12-24=0.30",
                             "tou_weekend": "0-12=0.10, 12-24=0.30"},
                     carbon={"g_per_kwh": 400.0})
        self.make(cfg, wall=START + 3600 - 61)          # 11:58:59, so 12:00 falls inside
        self.gpu.busy = True
        rid = self.open(label="x")
        self.run_for(120)
        self.stop(rid)
        self.run_for(10)                                # after the stop: not the run's
        booked = self.store.query("SELECT SUM(wh) wh, SUM(cost) cost, SUM(co2_g) co2_g FROM hourly")[0]
        r = self.row(rid)
        self.assertAlmostEqual(r["wh"], booked["wh"] - wh(400, 10), places=9)
        self.assertAlmostEqual(r["cost"], booked["cost"] - wh(400, 10) / 1000 * 0.30, places=9)
        self.assertAlmostEqual(r["co2_g"], booked["co2_g"] - wh(400, 10) / 1000 * 400, places=9)
        self.assertAlmostEqual(r["secs_known"], 120.0)
        self.assertAlmostEqual(r["cost"], wh(400, 61) / 1000 * 0.10 + wh(400, 59) / 1000 * 0.30,
                               delta=wh(400, 2) / 1000 * 0.2)     # the price changed mid-run
        self.assertEqual((r["status"], r["source"], r["shared"]), ("done", "tracked", 0))

    def test_staggered_runs_share_and_never_add_up_to_more_than_the_machine(self):
        self.make()
        a = self.open()
        self.run_for(20)
        b = self.open()
        self.run_for(20)
        self.stop(a)
        self.run_for(20)
        self.stop(b)
        ra, rb = self.row(a), self.row(b)
        self.assertAlmostEqual(ra["wh"], wh(100, 20) + wh(100, 20) / 2)
        self.assertAlmostEqual(rb["wh"], wh(100, 20) / 2 + wh(100, 20))
        self.assertAlmostEqual(ra["wh"] + rb["wh"], self.hourly()["wh"])   # the union of intervals
        self.assertEqual((ra["shared"], rb["shared"]), (1, 1))
        self.assertAlmostEqual(ra["secs_known"], 40.0)     # it ran the whole time: avg_w is its share
        c = self.open()
        self.run_for(10)
        self.stop(c)
        self.assertEqual(self.row(c)["shared"], 0)

    def test_an_unreadable_interval_is_missing_time_not_energy(self):
        self.make(gpu=UnreadableGpu())
        rid = self.open()
        self.run_for(10)
        self.gpu.broken = True
        self.run_for(10)
        self.gpu.broken = False
        self.run_for(10)
        self.stop(rid)
        run = runs_list(self.store, now=self.clock.wall)[0]
        self.assertAlmostEqual(run["kwh"], wh(100, 20) / 1000)
        self.assertAlmostEqual(run["seconds"], 30.0)
        self.assertAlmostEqual(run["avg_w"], 100.0)         # over the 20 s it could measure
        self.assertAlmostEqual(self.row(rid)["secs_known"], 20.0)

    def test_a_sampling_gap_adds_nothing(self):
        self.make()
        rid = self.open()
        self.run_for(10)
        self.clock.tick(100)                                # past gap_max: downtime
        self.m.sample_once()
        self.run_for(10)
        self.stop(rid)
        self.assertAlmostEqual(self.row(rid)["wh"], wh(100, 20))


class AutoDetectionTests(TrackCase):
    def test_an_open_auto_run_ends_when_a_tracked_run_starts_and_detection_resumes_after(self):
        self.make()
        self.gpu.busy = True
        self.run_for(100)
        (auto,) = self.autos()
        self.assertIsNone(auto["end_ts"])
        at = self.clock.wall + 0.5
        self.clock.tick(0.5)
        rid = self.m.tracked.open({}, at)
        self.run_for(300)                                   # busy throughout: still one auto run
        (auto,) = self.autos()
        self.assertEqual(auto["end_ts"], at)
        self.stop(rid)
        stopped = self.clock.wall
        self.run_for(100)
        first, second = self.autos()
        self.assertGreaterEqual(second["start_ts"], stopped)
        # The two kinds never hold the same interval.
        total = sum(r["wh"] for r in self.store.query("SELECT wh FROM runs"))
        self.assertLessEqual(total, self.hourly()["wh"] + 1e-9)

    def test_no_auto_run_opens_while_a_tracked_one_is_open(self):
        self.make()
        rid = self.open()
        self.gpu.busy = True
        self.run_for(300)
        self.assertEqual(list(self.autos()), [])
        self.stop(rid)
        stopped = self.clock.wall
        self.run_for(30)                                    # under run_min_s: not yet
        self.assertEqual(list(self.autos()), [])
        self.run_for(60)
        (auto,) = self.autos()
        self.assertGreaterEqual(auto["start_ts"], stopped)  # a clean start, nothing carried over

    def test_a_tracked_run_keeps_the_machine_awake(self):
        self.make(config(suspend={"after_idle_min": 1.0}))
        self.open()
        with mock.patch.object(self.m.suspend, "observe") as observe:
            self.run_for(4)
        self.assertTrue(observe.call_args[0][3])


class LivenessTests(TrackCase):
    def test_a_silent_client_is_lost_at_its_last_heartbeat(self):
        self.make(config(activity={"track_timeout_s": 60.0}))
        self.gpu.busy = True
        rid = self.open()
        self.run_for(20)
        beat = self.clock.wall
        self.assertTrue(self.m.tracked.heartbeat(rid, beat))
        at_beat = self.row(rid)["wh"]
        self.run_for(60)
        self.assertEqual(self.row(rid)["status"], "running")    # 60 s is not past 60 s
        self.run_for(30)
        r = self.row(rid)
        self.assertEqual((r["status"], r["end_ts"]), ("lost", beat))
        self.assertAlmostEqual(r["wh"], at_beat)                # not the minutes after
        self.assertNotIn(rid, self.m.tracked.runs)

    def test_a_late_client_gets_its_run_back_without_double_booking(self):
        self.make(config(activity={"track_timeout_s": 60.0}))
        rid = self.open()
        self.run_for(20)
        self.m.tracked.heartbeat(rid, self.clock.wall)
        self.run_for(100)
        self.assertEqual(self.row(rid)["status"], "lost")
        self.assertTrue(self.m.tracked.heartbeat(rid, self.clock.wall))
        self.run_for(10)
        self.stop(rid)
        r = self.row(rid)
        self.assertEqual(r["status"], "done")
        self.assertAlmostEqual(r["wh"], wh(100, 30))           # 20 s, then 10 s; the gap is missing
        self.assertAlmostEqual(r["secs_known"], 30.0)
        self.assertGreater(r["end_ts"] - r["start_ts"], 120)
        self.assertFalse(self.m.tracked.heartbeat(rid, self.clock.wall))   # done stays done

    def test_a_restart_resumes_a_live_run_and_loses_a_silent_one(self):
        cfg = config(activity={"track_timeout_s": 60.0})
        self.make(cfg)
        a, b = self.open(label="alive"), self.open(label="dead")
        self.run_for(40)
        self.m.tracked.heartbeat(a, self.clock.wall)
        a_wh = self.row(a)["wh"]
        self.m.tracked.tick(self.clock.wall, self.m._write, force=True)   # shutdown
        self.clock.tick(30)                                 # b silent 70 s, a 30 s
        m2 = pikneo.Monitor(cfg, self.store, FlatCpu(), self.gpu, pikneo.demo_system())
        self.assertEqual(set(m2.tracked.runs), {a})
        dead = self.store.query("SELECT * FROM runs WHERE id=?", (b,))[0]
        self.assertEqual((dead["status"], dead["end_ts"]), ("lost", dead["start_ts"]))
        m2.sample_once()
        for _ in range(5):
            self.clock.tick(2)
            m2.sample_once()
        self.assertTrue(m2.tracked.stop(a, "done", self.clock.wall, m2._write))
        r = self.store.query("SELECT * FROM runs WHERE id=?", (a,))[0]
        self.assertAlmostEqual(r["wh"], a_wh + wh(100, 10))
        self.assertAlmostEqual(r["secs_known"], 50.0)       # the restart is missing time

    def test_a_storage_outage_neither_loses_nor_doubles(self):
        self.make(config(sampling={"gap_max_s": 120.0}))
        rid = self.open()
        self.run_for(20)
        flaky = self.store.db = FlakyConnection(self.store.db)
        flaky.fail = True
        with mock.patch("sys.stderr", io.StringIO()):
            with self.assertRaises(sqlite3.Error):
                self.m.tracked.open({}, self.clock.wall)       # the route answers 503
            self.run_for(60)
            self.stop(rid)                                  # stored once writes work
            self.assertIn(rid, self.m.tracked.runs)
            self.run_for(4)
            flaky.fail = False
            self.run_for(4)
        self.assertNotIn(rid, self.m.tracked.runs)
        r = self.store.query("SELECT * FROM runs WHERE id=?", (rid,))[0]
        self.assertEqual(r["status"], "done")
        self.assertAlmostEqual(r["wh"], wh(100, 80))
        self.assertAlmostEqual(self.hourly()["wh"], wh(100, 88))   # hourly caught up too


class AboveIdleTests(TrackCase):
    def drive(self, idle_levels):
        self.make()
        self.gpu.busy = True
        rid = self.open()
        for level in idle_levels:
            with mock.patch.object(self.m.alert, "learned", lambda now, v=level: (24, v)):
                self.run_for(10)
        self.stop(rid)
        return runs_list(self.store, now=self.clock.wall)[0]

    def test_known(self):
        run = self.drive([100.0, 100.0])
        self.assertAlmostEqual(run["kwh_above_idle"], wh(300, 20) / 1000)
        self.assertAlmostEqual(run["cost_above_idle"], wh(300, 20) / 1000 * 0.15)

    def test_nothing_booked_yet_is_unknown_not_zero(self):
        self.make()
        rid = self.open()
        self.assertIsNone(self.m.tracked.rows()[rid]["above_idle_wh"])
        self.stop(rid)
        run = runs_list(self.store, now=self.clock.wall)[0]
        self.assertIsNone(run["kwh_above_idle"])
        self.assertIsNone(run["cost_above_idle"])
        # ...and a run resumed at that point can still earn a figure.
        row = dict(self.store.query("SELECT * FROM runs WHERE id=?", (rid,))[0])
        self.assertTrue(pikneo.TrackedRuns._from_row(row, 0.0)["acc"]["idle_ok"])

    def test_unknown_and_partly_unknown_are_none_not_a_part(self):
        self.assertIsNone(self.drive([None])["kwh_above_idle"])
        self.assertIsNone(self.drive([None, 100.0])["kwh_above_idle"])
        self.assertIsNone(self.drive([100.0, None])["cost_above_idle"])

    def test_a_tracked_hour_does_not_teach_the_idle_level(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Store(Path(tmp.name) / "i.db")
        self.addCleanup(store.db.close)
        cfg = config()
        end = pikneo.hour_floor(START)
        for n in range(1, 61):       # 30 idle hours at 100 W, then 30 at 500 W inside a tracked run
            hour = end - n * 3600
            watts = 500.0 if n <= 30 else 100.0
            store.add_energy(hour, hour + 3600, {"total": watts, "cpu": watts, "gpu": 0.0,
                                                 "other": 0.0}, False, 0.1)
        store.execute("INSERT INTO runs (start_ts, end_ts, updated_ts, source, status)"
                      " VALUES (?,?,?,'tracked','done')", (end - 30 * 3600, end, end))
        self.assertEqual(IdleAlert(cfg, Notifier(cfg), store).learned(START), (30, 100.0))


class MigrationTests(unittest.TestCase):
    OLD = """CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT,
      start_ts REAL NOT NULL, end_ts REAL, updated_ts REAL NOT NULL,
      wh REAL NOT NULL DEFAULT 0, cost REAL NOT NULL DEFAULT 0, peak_w REAL,
      secs_known REAL NOT NULL DEFAULT 0, name TEXT, user TEXT, container TEXT, cmd TEXT,
      label TEXT, tags TEXT, co2_g REAL, co2_wh REAL)"""

    def test_a_file_from_before_tracked_runs_opens_and_reads_as_auto(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            db = sqlite3.connect(path)
            db.execute(self.OLD)
            db.execute("INSERT INTO runs (start_ts, end_ts, updated_ts, wh, cost, secs_known)"
                       " VALUES (100, 400, 400, 30, 0.01, 300)")
            db.execute("INSERT INTO runs (start_ts, updated_ts) VALUES (500, 600)")   # left open
            db.commit()
            db.close()
            store = Store(path)
            try:
                cols = {r["name"] for r in store.query("PRAGMA table_info(runs)")}
                self.assertTrue({"source", "status", "link", "client", "above_idle_wh",
                                 "above_idle_cost", "shared", "heartbeat_ts"} <= cols)
                pikneo.RunTracker(config(), store)        # closes the open auto row, as ever
                pikneo.TrackedRuns(config(), store)       # and leaves it alone
                closed, done = runs_list(store, now=1000)
                self.assertEqual((closed["end"], closed["status"]), (600, "done"))
                self.assertEqual((done["source"], done["status"], done["shared"], done["link"],
                                  done["kwh_above_idle"]), ("auto", "done", False, None, None))
            finally:
                store.db.close()


class ValidationTests(unittest.TestCase):
    ALL = ("label", "tags", "link", "client", "cmd", "user", "pid")

    def bad(self, **data):
        with self.assertRaises(ValueError, msg=data):
            run_fields(data, self.ALL, lists=True)

    def test_rejects(self):
        for link in ("javascript:alert(1)", "ftp://x.example/a", "http://", "https:///x",
                     "http://a b.example", "x" * 10, "https://e.example/" + "a" * 490):
            self.bad(link=link)
        self.bad(label="x" * 81)
        self.bad(client="c" * 65)
        self.bad(user="u" * 65)
        for text in ("a\nb", "a\x1b[31mb", "a b"):
            for key in ("label", "client", "user", "link"):
                self.bad(**{key: text})
        self.bad(tags=["ok", "no spaces"])
        self.bad(tags=["t"] * 9 and [f"t{i}" for i in range(9)])
        self.bad(pid=True)
        self.bad(pid=-1)
        self.bad(cmd={"a": 1})
        self.bad(colour="red")

    def test_accepts_and_masks(self):
        out = run_fields({"label": " a ", "tags": ["Vision", "vision", "nlp"],
                          "link": "https://wandb.ai/x/runs/1", "client": "python-api 0.2.0",
                          "cmd": ["python", "train.py", "--token", "s3cret", "API_KEY=x"],
                          "user": "ana", "pid": 42}, self.ALL, lists=True)
        self.assertEqual(out, {"label": "a", "tags": "vision,nlp", "link": "https://wandb.ai/x/runs/1",
                               "client": "python-api 0.2.0",
                               "cmd": "python train.py --token *** API_KEY=***",
                               "user": "ana", "pid": 42})
        self.assertEqual(run_fields({"cmd": "python t.py --password 'a b'"}, self.ALL)["cmd"],
                         "python t.py --password ***")
        self.assertEqual(len(run_fields({"cmd": "x" * 500}, self.ALL)["cmd"]), 120)
        with self.assertRaises(ValueError):
            run_fields({"tags": ["a"]}, ("tags",))        # lists only where the route allows them


class RouteTests(unittest.TestCase):
    """The routes over the demo server, through every guard."""
    STATE = ("monitor", "store", "cfg", "cfg_path", "keys", "trusted_proxies", "throttle", "tls",
             "peers")
    GOOD = {"Content-Type": "application/json", "X-Pikneo-Write": "1"}

    @classmethod
    def setUpClass(cls):
        cls.saved = {k: getattr(Handler, k, None) for k in cls.STATE}
        cls.tmp = tempfile.TemporaryDirectory()
        cls.monitor = build_demo(Path(cls.tmp.name))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.monitor.store.db.close()
        cls.tmp.cleanup()
        for k, v in cls.saved.items():
            setattr(Handler, k, v)

    def setUp(self):
        Handler.keys, Handler.trusted_proxies, Handler.throttle = [], [], None
        server = Handler.cfg["server"]
        self.addCleanup(server.update, dict(server))
        self.addCleanup(self.close_all)
        self.monitor.sample_once()

    def close_all(self):
        for rid in list(self.monitor.tracked.runs):
            self.monitor.tracked.stop(rid, "done", time.time(), self.monitor._write)

    def call(self, method, path, body=None, headers=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers=self.GOOD if headers is None else headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_open_read_update_stop(self):
        code, out = self.call("POST", "/api/track", {"label": "bert", "tags": ["nlp"],
                                                     "link": "https://example.com/r/1",
                                                     "client": "test", "cmd": "python t.py"})
        self.assertEqual(code, 200)
        rid = out["id"]
        self.assertEqual(set(out), {"id", "run", "heartbeat_s", "symbol"})
        self.assertEqual(out["heartbeat_s"], 60.0)
        self.assertEqual((out["run"]["status"], out["run"]["source"], out["run"]["tags"]),
                         ("running", "tracked", ["nlp"]))
        self.monitor.sample_once()
        self.monitor.sample_once()
        code, live = self.call("GET", f"/api/track/{rid}", headers={})
        self.assertEqual((code, live["running"], live["status"]), (200, True, "running"))
        self.assertEqual(set(live["now"]), {"power_w", "gpu_w", "cpu_w", "cost_per_h", "co2_g_per_h"})
        self.assertGreater(live["kwh"], 0)
        now = self.call("GET", "/api/now", headers={})[1]["run"]
        self.assertEqual((now["id"], now["tracked_open"]), (rid, 1))
        code, upd = self.call("POST", f"/api/track/{rid}", {"label": "bert 2", "tags": "a,b"})
        self.assertEqual((code, upd["label"], upd["tags"]), (200, "bert 2", ["a", "b"]))
        self.assertEqual(self.call("POST", f"/api/track/{rid}", {})[0], 200)   # a bare heartbeat
        code, done = self.call("POST", f"/api/track/{rid}/stop", {"status": "failed"})
        self.assertEqual((code, done["status"], done["running"]), (200, "failed", False))
        again = self.call("POST", f"/api/track/{rid}/stop", {})      # idempotent, unchanged
        self.assertEqual((again[0], again[1]["status"], again[1]["end"]), (200, "failed", done["end"]))
        listed = self.call("GET", "/api/runs?source=tracked&limit=1000", headers={})[1]["runs"]
        self.assertIn(rid, [r["id"] for r in listed])
        self.assertTrue(all(r["source"] == "tracked" for r in listed))
        self.assertIn("lost", {r["status"] for r in listed})          # the demo's lost one
        autos = self.call("GET", "/api/runs?source=auto&limit=1000", headers={})[1]["runs"]
        self.assertTrue(autos and all(r["source"] == "auto" for r in autos))
        self.assertEqual(self.call("GET", "/api/runs?source=x", headers={})[0], 400)

    def test_errors_and_limits(self):
        self.assertEqual(self.call("GET", "/api/track/999999", headers={})[0], 404)
        self.assertEqual(self.call("POST", "/api/track/999999/stop", {})[0], 404)
        auto = self.call("GET", "/api/runs?source=auto&limit=1", headers={})[1]["runs"][0]["id"]
        self.assertEqual(self.call("POST", f"/api/track/{auto}/stop", {})[0], 404)
        self.assertEqual(self.call("POST", "/api/track", {"link": "javascript:x"})[0], 400)
        self.assertEqual(self.call("POST", "/api/track", {"label": "x" * 81})[0], 400)
        self.assertEqual(self.call("POST", "/api/track", raw=b"[]")[0], 400)
        self.assertEqual(self.call("POST", "/api/track", raw=b"x" * 5000)[0], 413)
        rid = self.call("POST", "/api/track", {})[1]["id"]
        self.assertEqual(self.call("POST", f"/api/track/{rid}/stop", {"status": "meh"})[0], 400)
        self.assertEqual(self.call("POST", f"/api/track/{rid}", {"client": "x"})[0], 400)
        for _ in range(31):
            self.assertEqual(self.call("POST", "/api/track", {})[0], 200)
        code, body = self.call("POST", "/api/track", {})
        self.assertEqual(code, 429, body)

    def test_guards(self):
        Handler.keys = [{"name": "r", "scope": "read", "hash": hash_token("rt")},
                        {"name": "a", "scope": "admin", "hash": hash_token("at")}]
        rid = self.call("POST", "/api/track", {})[1]["id"]          # keyless loopback is admin
        Handler.cfg["server"]["require_token_always"] = True    # else loopback is exempt
        read = dict(self.GOOD, **{"X-Pikneo-Token": "rt"})
        for path in ("/api/track", f"/api/track/{rid}", f"/api/track/{rid}/stop"):
            with self.subTest(path=path):
                self.assertEqual(self.call("POST", path, {}, headers=read)[0], 403)
                self.assertEqual(self.call("POST", path, {}, headers={"X-Pikneo-Token": "at"})[0], 403)
                self.assertEqual(self.call("POST", path, {},
                                           headers=dict(self.GOOD, Host="evil.example"))[0], 403)
        # A read key may read the run, but not keep it alive.
        before = self.monitor.tracked.runs[rid]["hb"]
        time.sleep(0.01)
        code, _ = self.call("GET", f"/api/track/{rid}", headers=read)
        self.assertEqual((code, self.monitor.tracked.runs[rid]["hb"]), (200, before))
        self.call("GET", f"/api/track/{rid}", headers={"X-Pikneo-Token": "at"})   # no write header
        self.assertEqual(self.monitor.tracked.runs[rid]["hb"], before)
        self.call("GET", f"/api/track/{rid}", headers={"X-Pikneo-Token": "at", "X-Pikneo-Write": "1"})
        self.assertGreater(self.monitor.tracked.runs[rid]["hb"], before)
        # Keyless from elsewhere (through a trusted proxy): 401, and a remote pid is not read.
        Handler.trusted_proxies = parse_trusted_proxies("127.0.0.1")
        remote = {"X-Forwarded-For": "203.0.113.9"}
        self.assertEqual(self.call("POST", "/api/track", {}, headers=dict(self.GOOD, **remote))[0], 401)
        self.assertEqual(self.call("GET", f"/api/track/{rid}", headers=remote)[0], 401)
        admin = dict(self.GOOD, **remote, **{"X-Pikneo-Token": "at"})
        with mock.patch.object(pikneo, "resolve_process") as resolve:
            code, out = self.call("POST", "/api/track", {"pid": os.getpid()}, headers=admin)
        self.assertEqual(code, 200)
        resolve.assert_not_called()

    def test_a_loopback_pid_is_resolved_and_explicit_fields_win(self):
        found = {"user": "ana", "container": "c1", "cmd": "python train.py"}
        with mock.patch.object(pikneo, "resolve_process", return_value=found) as resolve:
            out = self.call("POST", "/api/track", {"pid": 4242, "user": "ben"})[1]["run"]
        resolve.assert_called_once_with(4242)
        self.assertEqual((out["user"], out["container"], out["cmd"], out["label"]),
                         ("ben", "c1", "python train.py", "python train.py"))

    def test_record_commands_off_drops_the_command(self):
        act = Handler.cfg["activity"]
        self.addCleanup(act.update, {"record_commands": act["record_commands"]})
        act["record_commands"] = False
        out = self.call("POST", "/api/track", {"cmd": "python secret.py"})[1]["run"]
        self.assertIsNone(out["cmd"])
        self.assertIsNone(out["label"])

    def test_locked_settings_still_record_runs(self):
        Handler.cfg["server"]["settings_writable"] = False
        self.assertEqual(self.call("POST", "/api/track", {})[0], 200)
        self.assertEqual(self.call("POST", "/api/settings", {"tariff": {"rate": 0.2}})[0], 403)

    def test_csv_has_the_columns_and_guards_the_new_text(self):
        rid = self.call("POST", "/api/track", {"label": "=HYPERLINK(1)", "client": "@x",
                                               "link": "https://e.example/a"})[1]["id"]
        rows = list(csv.reader(io.StringIO(runs_csv(runs_list(self.monitor.store, 1000,
                                                              live=self.monitor.tracked.rows())))))
        head = rows[0]
        for col in ("source", "status", "link", "client", "shared", "kwh_above_idle",
                    "cost_above_idle"):
            self.assertIn(col, head)
        row = next(dict(zip(head, r)) for r in rows[1:] if r[0] == str(rid))
        self.assertEqual((row["label"], row["client"], row["status"], row["source"]),
                         ("'=HYPERLINK(1)", "'@x", "running", "tracked"))

    def test_the_routes_are_listed_and_documented(self):
        listed = {(r["method"], r["path"]) for r in ROUTES}
        docs = (ROOT / "docs" / "api.md").read_text(encoding="utf-8")
        for method, path in (("GET", "/api/track/<id>"), ("POST", "/api/track"),
                             ("POST", "/api/track/<id>"), ("POST", "/api/track/<id>/stop")):
            self.assertIn((method, path), listed)
            self.assertIn(f"## `{method} {path}`", docs)


# ------------------------------------------------------------------ the Python API

class Counting(Handler):
    """The demo handler, counting requests."""
    hits = 0

    def do_GET(self):
        type(self).hits += 1
        super().do_GET()

    def do_POST(self):
        type(self).hits += 1
        super().do_POST()


class ApiTests(unittest.TestCase):
    STATE = RouteTests.STATE

    @classmethod
    def setUpClass(cls):
        cls.saved = {k: getattr(Handler, k, None) for k in cls.STATE}
        cls.tmp = tempfile.TemporaryDirectory()
        cls.monitor = build_demo(Path(cls.tmp.name))
        Handler.throttle = None
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Counting)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.monitor.store.db.close()
        cls.tmp.cleanup()
        for k, v in cls.saved.items():
            setattr(Handler, k, v)

    def setUp(self):
        warnings.simplefilter("ignore", RuntimeWarning)
        self.addCleanup(warnings.resetwarnings)
        self.monitor.sample_once()

    def track(self, label="t", **kw):
        return pikneo.track(label, url=self.base, **kw)

    def stored(self, rid):
        return self.monitor.store.query("SELECT * FROM runs WHERE id=?", (rid,))[0]

    def test_a_run_round_trip(self):
        with self.track("resnet50 baseline", tags=["vision"], link="https://example.com/x") as run:
            self.assertTrue(run.measured)
            self.monitor.sample_once()
            self.monitor.sample_once()
            run.refresh()
            m = run.metrics()
            for key in ("power_w", "energy_kwh", "cost", "cost_per_h", "elapsed_s"):
                self.assertIn("pikneo/" + key, m)
            for value in m.values():
                self.assertIsInstance(value, float)
                self.assertTrue(math.isfinite(value))
            self.assertEqual(set(run.metrics(prefix="e/")), {"e/" + k[7:] for k in m})
        row = self.stored(run.id)
        self.assertEqual((row["status"], row["label"], row["tags"], row["link"], row["client"]),
                         ("done", "resnet50 baseline", "vision", "https://example.com/x",
                          f"python-api {pikneo.__version__}"))
        self.assertEqual(run.symbol, "€")
        self.assertGreater(run.kwh, 0)
        self.assertTrue(str(run).startswith("resnet50 baseline: "))
        self.assertIn("€", str(run))
        self.assertIn("kWh", repr(run))
        s = run.summary()
        self.assertEqual(s["pikneo/run_id"], run.id)
        self.assertNotIn(None, s.values())
        self.assertIsNone(run.error)

    def test_unknown_values_are_left_out(self):
        s = pikneo._TrackSession("x", "http://h", None, 1.0, {}, 10.0)
        s.apply({"kwh": 0.5, "cost": None, "co2_kg": float("nan"), "kwh_above_idle": True,
                 "now": {"power_w": None, "gpu_w": float("inf"), "cpu_w": 40}})
        self.assertEqual(s.metrics, {"energy_kwh": 0.5, "cpu_w": 40.0})

    def test_metrics_is_cheap_and_makes_few_requests(self):
        run = self.track().start()
        self.addCleanup(run.stop)
        run.metrics()                 # the first call asks for a reading
        deadline = time.monotonic() + 5
        while "pikneo/power_w" not in run.metrics() and time.monotonic() < deadline:
            time.sleep(0.01)
        before = Counting.hits
        t0 = time.perf_counter()
        for _ in range(100_000):
            run.metrics()
        took = time.perf_counter() - t0
        self.assertLess(took, 1.0)
        self.assertLessEqual(Counting.hits - before, 3)

    def test_decorator_nested_double_stop_and_an_exception(self):
        @pikneo.track("eval", url=self.base)
        def evaluate(x):
            return x * 2

        self.assertEqual((evaluate(2), evaluate(3)), (4, 6))
        evals = self.monitor.store.query("SELECT status FROM runs WHERE label='eval'")
        self.assertEqual([r["status"] for r in evals], ["done", "done"])
        with self.track("outer") as outer:
            with self.track("inner") as inner:
                self.monitor.sample_once()
                self.monitor.sample_once()
        self.assertNotEqual(outer.id, inner.id)
        self.assertEqual((self.stored(outer.id)["shared"], self.stored(inner.id)["shared"]), (1, 1))
        outer.stop()
        outer.stop()
        self.assertEqual(self.stored(outer.id)["status"], "done")

        class Boom(Exception):
            pass
        with self.assertRaises(Boom):
            with self.track("boom") as run:
                raise Boom
        self.assertEqual(self.stored(run.id)["status"], "failed")

    def test_dead_and_hanging_servers_never_raise_or_hold_up(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
        s.close()
        hang = socket.socket()
        hang.bind(("127.0.0.1", 0))
        hang.listen(8)                 # accepts (the kernel does), never answers
        self.addCleanup(hang.close)
        for port in (dead, hang.getsockname()[1]):
            with self.subTest(port=port):
                t0 = time.monotonic()
                run = pikneo.track("x", url=f"http://127.0.0.1:{port}").start()
                self.assertLess(time.monotonic() - t0, 3.0)
                self.assertFalse(run.measured)
                self.assertEqual(run.metrics(), {})
                self.assertIsNone(run.kwh)
                self.assertTrue(run.error)
                self.assertIn("not measured", str(run))
                t0 = time.monotonic()
                run.stop()
                self.assertLess(time.monotonic() - t0, 3.0)

    def test_failure_is_warned_once_and_never_raised(self):
        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always")
            run = pikneo.track("x", url="ftp://nope").start()
            run.metrics()
            run.update(label="y")
            run.refresh()
            run.stop()
        self.assertEqual(len(seen), 1)
        self.assertIn("http", run.error)
        self.assertNotIn("ftp://nope", run.error)

    def test_the_token_goes_in_both_headers_never_the_url(self):
        seen = []
        with mock.patch.object(pikneo, "_open", side_effect=lambda req, timeout: seen.append(req)
                               or (_ for _ in ()).throw(OSError("no"))):
            run = pikneo.track("x", url="http://127.0.0.1:9", token="s3cret").start()
        req = seen[0]
        self.assertEqual((req.get_header("X-pikneo-token"), req.get_header("X-powermon-token")),
                         ("s3cret", "s3cret"))
        self.assertEqual(req.get_header("X-pikneo-write"), "1")
        self.assertNotIn("s3cret", req.full_url)
        self.assertNotIn("s3cret", run.error + str(run))
        body = json.loads(req.data)
        self.assertEqual(body["client"], f"python-api {pikneo.__version__}")
        self.assertEqual(body["pid"], os.getpid())

    def test_a_daemon_that_comes_up_later_is_picked_up(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        with mock.patch.object(pikneo, "_TRACK_RETRY_S", 0.05):
            run = pikneo.track("late", url=f"http://127.0.0.1:{port}").start()
            self.assertFalse(run.measured)
            late = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            threading.Thread(target=late.serve_forever, daemon=True).start()
            self.addCleanup(late.server_close)
            self.addCleanup(late.shutdown)
            deadline = time.monotonic() + 5
            while not run.measured and time.monotonic() < deadline:
                time.sleep(0.02)
        run.stop()
        self.assertTrue(run.measured)
        self.assertIn("measured", run.note)
        self.assertEqual(self.stored(run.id)["status"], "done")

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_a_forked_child_is_inert_and_leaves_the_parents_run_open(self):
        run = self.track("parent").start()
        self.addCleanup(run.stop)
        before = Counting.hits
        r, w = os.pipe()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)   # fork with threads, 3.12+
            pid = os.fork()
        if pid == 0:                   # the child: a DataLoader worker
            try:
                ok = run.metrics() == {} and run.stop() is run
                run.update(label="child")
                run.refresh()
                pikneo._track_exit()   # what the child's own exit would run
                os.write(w, b"1" if ok else b"0")
            finally:
                os._exit(0)
        os.close(w)
        self.assertEqual(os.read(r, 1), b"1")
        os.close(r)
        os.waitpid(pid, 0)
        self.assertEqual(Counting.hits, before)              # the child sent nothing
        self.assertIn(run.id, self.monitor.tracked.runs)
        self.assertEqual(self.stored(run.id)["label"], "parent")

    def test_interpreter_exit_without_stop_closes_the_run_as_done(self):
        script = ("import sys; sys.path.insert(0, sys.argv[1]); import pikneo; "
                  "r = pikneo.track('forgot', url=sys.argv[2]).start(); print(r.id)")
        out = subprocess.run([sys.executable, "-c", script, str(ROOT), self.base],
                             capture_output=True, text=True, timeout=30)
        rid = int(out.stdout.strip())
        row = self.stored(rid)
        self.assertEqual((row["status"], row["end_ts"] is not None), ("done", True))

    def test_importing_starts_nothing(self):
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(0.3)
        self.addCleanup(listener.close)
        env = dict(os.environ, PIKNEO_URL=f"http://127.0.0.1:{listener.getsockname()[1]}")
        script = ("import sys, threading; sys.path.insert(0, sys.argv[1]); import pikneo; "
                  "print(threading.active_count())")
        out = subprocess.run([sys.executable, "-c", script, str(ROOT)], capture_output=True,
                             text=True, timeout=30, env=env)
        self.assertEqual((out.stdout.strip(), out.stderr), ("1", ""))
        with self.assertRaises(socket.timeout):
            listener.accept()

    def test_an_abandoned_run_is_collected_without_waiting_and_closed(self):
        import gc
        import weakref
        run = self.track("abandoned").start()
        rid, ref = run.id, weakref.ref(run)
        del run
        t0 = time.monotonic()
        gc.collect()
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertIsNone(ref())
        deadline = time.monotonic() + 5            # its thread closes it, off the GC's back
        while self.stored(rid)["status"] == "running" and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.stored(rid)["status"], "done")

    def test_the_label_defaults_to_the_script(self):
        with mock.patch.object(sys, "argv", ["/x/train_resnet.py", "--lr", "1"]):
            self.assertEqual(pikneo.TrackedRun().label, "train_resnet.py")
        self.assertEqual(pikneo.TrackedRun("a\x1bb" + "c" * 100).label[:3], "abc")
        self.assertEqual(len(pikneo.TrackedRun("c" * 100).label), 80)


if __name__ == "__main__":
    unittest.main()
