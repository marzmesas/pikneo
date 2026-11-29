"""Training runs: the busy/idle state machine and the API shaping.

Run from the repository root:  python3 -m unittest discover -s tests
"""
import csv
import io
import json
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from powermon import (  # noqa: E402
    RUN_FIELDS, Handler, RunTracker, Store, build_demo, edit_run, hash_token, parse_run_edit,
    runs_csv, runs_list, runs_summary, shape_run)

CFG = {"activity": {"run_min_s": 60, "run_gap_s": 120}}
PROC = [{"pid": 1, "name": "train.py", "mem_mib": 100}]


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "p.db"
        self.store = Store(self.path)
        self.tr = RunTracker(CFG, self.store)
        self.t = 1000.0
        self.tr.observe(self.t, False, None, None, None, [])   # first sample: no interval

    def feed(self, seconds, busy, watts=360.0, rate=0.30, known=True, procs=PROC, step=2):
        end = self.t + seconds
        while self.t < end:
            self.t += step
            wh = watts * step / 3600.0 if known else None
            self.tr.observe(self.t, busy, wh, wh / 1000.0 * rate if known else None,
                            watts if known else None, procs if busy else [])

    def runs(self):
        return runs_list(self.store, now=self.t)

    def test_blip_is_not_a_run(self):
        self.feed(40, True)
        self.feed(600, False)
        self.assertEqual(self.runs(), [])

    def test_short_pause_does_not_split_and_end_is_when_it_went_idle(self):
        self.feed(100, True)
        self.feed(60, False)                  # shorter than the gap
        self.feed(100, True)
        busy_end = self.t
        self.feed(300, False)
        (run,) = self.runs()
        self.assertFalse(run["running"])
        self.assertEqual(run["end"], busy_end)
        self.assertEqual(run["start"], 1000.0)
        self.assertEqual(run["name"], "train.py")

    def test_long_pause_splits(self):
        self.feed(100, True)
        self.feed(200, False)
        self.feed(100, True)
        self.assertEqual([r["running"] for r in self.runs()], [True, False])

    def test_energy_and_cost_follow_the_changing_rate(self):
        self.feed(100, True, watts=360, rate=0.10)   # 10 Wh
        self.feed(100, True, watts=720, rate=0.20)   # 20 Wh
        self.feed(500, False)                        # closing gap is not charged
        (run,) = self.runs()
        self.assertAlmostEqual(run["kwh"], 0.030)
        self.assertAlmostEqual(run["cost"], 0.010 * 0.10 + 0.020 * 0.20)
        self.assertEqual(run["peak_w"], 720)
        self.assertAlmostEqual(run["avg_w"], 540)

    def test_unknown_gpu_interval_adds_nothing(self):
        self.feed(100, True, watts=360)
        self.feed(20, True, known=False)
        self.feed(80, True, watts=360)
        self.feed(500, False)
        (run,) = self.runs()
        self.assertAlmostEqual(run["kwh"], 360 * 180 / 3600 / 1000)
        self.assertAlmostEqual(run["avg_w"], 360)   # not diluted by the gap

    def test_open_run_is_closed_on_restart(self):
        self.feed(100, True)
        self.feed(40, True)                         # flushed at most ~30 s ago
        self.assertTrue(self.runs()[0]["running"])
        RunTracker(CFG, Store(self.path))
        (run,) = self.runs()
        self.assertFalse(run["running"])
        self.assertLessEqual(run["end"], self.t)
        self.assertGreater(run["end"], self.t - 31)

    def test_current_is_none_until_it_is_a_run(self):
        self.feed(30, True)
        self.assertIsNone(self.tr.current())
        self.feed(60, True)
        self.assertTrue(self.tr.current()["running"])


class ShapeTests(unittest.TestCase):
    ROW = {"id": 3, "start_ts": 100.0, "end_ts": None, "wh": 500.0, "cost": 0.15,
           "peak_w": None, "secs_known": 0.0, "name": None}

    def test_running_and_unknowns(self):
        r = shape_run(self.ROW, 400.0)
        self.assertTrue(r["running"])
        self.assertEqual(r["seconds"], 300.0)
        self.assertIsNone(r["avg_w"])
        self.assertIsNone(r["peak_w"])

    def test_csv_has_header_and_blanks_for_unknown(self):
        done = dict(self.ROW, end_ts=200.0, secs_known=100.0, name="a,b")
        rows = list(csv.reader(io.StringIO(runs_csv([shape_run(done, 0), shape_run(self.ROW, 400)]))))
        self.assertEqual(rows[0], RUN_FIELDS)
        self.assertEqual(rows[1][RUN_FIELDS.index("name")], "a,b")
        self.assertEqual(rows[2][RUN_FIELDS.index("avg_w")], "")
        self.assertEqual(rows[2][RUN_FIELDS.index("end")], "")

    def test_run_co2_from_its_kwh_and_the_factor(self):
        self.assertAlmostEqual(shape_run(self.ROW, 400.0, 400.0)["co2_kg"], 0.5 * 400.0 / 1000.0)
        self.assertIsNone(shape_run(self.ROW, 400.0)["co2_kg"])
        self.assertIsNone(shape_run(self.ROW, 400.0, None)["co2_kg"])

    def test_csv_co2_column_blank_when_not_configured(self):
        done = dict(self.ROW, end_ts=200.0, secs_known=100.0)
        off = list(csv.reader(io.StringIO(runs_csv([shape_run(done, 0)]))))
        on = list(csv.reader(io.StringIO(runs_csv([shape_run(done, 0, 400.0)]))))
        self.assertEqual(off[1][RUN_FIELDS.index("co2_kg")], "")
        self.assertAlmostEqual(float(on[1][RUN_FIELDS.index("co2_kg")]), 0.2)


def proc(**kw):
    return [dict({"pid": "1", "name": "python", "mem_mib": 1}, **kw)]


class MajorityTests(RunTests):
    """The tallies for who, where and what (inherits the fixtures, and so reruns RunTests' tests)."""

    def test_user_container_and_cmd_follow_the_majority(self):
        a = proc(user="ana", container="c1", cmd="python a.py")
        b = proc(user="ben", container=None, cmd="python b.py")
        self.feed(60, True, procs=b)          # 30 samples of ben
        self.feed(100, True, procs=a)         # 50 of ana: wins
        self.feed(300, False)
        (run,) = self.runs()
        self.assertEqual((run["user"], run["container"], run["cmd"]), ("ana", "c1", "python a.py"))

    def test_unknown_stays_none(self):
        self.feed(100, True)
        self.feed(300, False)
        (run,) = self.runs()
        self.assertEqual((run["user"], run["container"], run["cmd"]), (None, None, None))
        self.assertEqual(run["label"], None)
        self.assertEqual(run["tags"], [])

    def test_tallies_are_bounded(self):
        for i in range(RunTracker.MAX_NAMES + 20):
            self.feed(2, True, procs=proc(user=f"u{i}", cmd=f"c{i}"))
        for tally in ("users", "cmds"):
            self.assertLessEqual(len(self.tr._run[tally]), RunTracker.MAX_NAMES)

    def test_record_commands_false_stores_no_cmd(self):
        tr = RunTracker({"activity": dict(CFG["activity"], record_commands=False)}, self.store)
        tr._prev = None
        t = 5000.0
        tr.observe(t, False, None, None, None, [])
        for _ in range(60):
            t += 2
            tr.observe(t, True, 0.2, 0.0, 360.0, proc(user="ana", cmd="python secret.py"))
        row = self.store.query("SELECT * FROM runs WHERE start_ts >= 5000")[0]
        self.assertEqual(row["user"], "ana")
        self.assertIsNone(row["cmd"])
        # and a command stored earlier is not returned once the switch is off
        self.store.execute("UPDATE runs SET cmd='old' WHERE id=?", (row["id"],))
        shown = runs_list(self.store, now=t, cmds=False)
        self.assertTrue(all(r["cmd"] is None for r in shown))
        self.assertEqual(runs_summary(self.store, 30, "user", t, cmds=False)["rows"][0]["key"], "ana")


class MigrationTests(unittest.TestCase):
    def test_old_database_gains_the_columns_and_keeps_its_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "old.db"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, start_ts REAL NOT NULL,"
                       " end_ts REAL, updated_ts REAL NOT NULL, wh REAL NOT NULL DEFAULT 0,"
                       " cost REAL NOT NULL DEFAULT 0, peak_w REAL, secs_known REAL NOT NULL DEFAULT 0,"
                       " name TEXT)")
            db.execute("INSERT INTO runs (start_ts,end_ts,updated_ts,wh,cost,secs_known,name)"
                       " VALUES (10,100,100,50,0.1,90,'python')")
            db.commit()
            db.close()
            store = Store(path)
            self.addCleanup(store.close)
            cols = {r["name"] for r in store.query("PRAGMA table_info(runs)")}
            self.assertTrue({"user", "container", "cmd", "label", "tags"} <= cols)
            (run,) = runs_list(store, now=200)
            self.assertEqual((run["name"], run["user"], run["label"], run["tags"]), ("python", None, None, []))
            Store(path).close()      # opening again is harmless


class EditTests(unittest.TestCase):
    def test_validation(self):
        ok = parse_run_edit(b'{"label": "  resnet baseline ", "tags": "Vision, lr-sweep,vision,"}')
        self.assertEqual(ok, {"label": "resnet baseline", "tags": "vision,lr-sweep"})
        self.assertEqual(parse_run_edit(b'{"label": "", "tags": ""}'), {"label": None, "tags": None})
        self.assertEqual(parse_run_edit(b'{"tags": "a.b_c-1"}'), {"tags": "a.b_c-1"})
        bad = [b"nope", b"[]", b"{}", b'{"foo": 1}', b'{"label": 3}', b'{"tags": ["a"]}',
               b'{"label": "' + b"x" * 81 + b'"}', b'{"label": "a\nb"}', b'{"label": "a\u0007"}',
               b'{"tags": "has space"}', b'{"tags": "' + b"x" * 25 + b'"}', b'{"tags": "a/b"}',
               b'{"tags": "' + ",".join(f"t{i}" for i in range(9)).encode() + b'"}']
        for body in bad:
            with self.assertRaises(ValueError, msg=body):
                parse_run_edit(body)
        self.assertEqual(len(parse_run_edit(b'{"label": "' + b"x" * 80 + b'"}')["label"]), 80)
        self.assertEqual(len(parse_run_edit(b'{"tags": "' + ",".join(f"t{i}" for i in range(8)).encode()
                                            + b'"}')["tags"].split(",")), 8)


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "p.db")
        self.addCleanup(self.store.close)
        rows = [(100, "python", "ana", "c1", "python train.py", "baseline", "vision,lr-sweep", 1.0, 0.5),
                (1000, "python", "ben", None, "python tune.py", None, "nlp", 2.0, 1.0),
                (2000, "bash", "ana", None, None, "Other", None, 3.0, 1.5)]
        for start, name, user, cont, cmd, label, tags, wh, cost in rows:
            self.store.execute(
                "INSERT INTO runs (start_ts,end_ts,updated_ts,wh,cost,secs_known,name,user,container,cmd,label,tags)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (start, start + 3600, start + 3600, wh * 1000, cost, 3600, name, user, cont, cmd, label, tags))

    def ids(self, **kw):
        return [r["id"] for r in runs_list(self.store, now=9000, **kw)]

    def test_tag_and_text_filters(self):
        self.assertEqual(self.ids(), [3, 2, 1])
        self.assertEqual(self.ids(tag="lr-sweep"), [1])
        self.assertEqual(self.ids(tag="LR-SWEEP"), [1])
        self.assertEqual(self.ids(q="TUNE"), [2])         # cmd
        self.assertEqual(self.ids(q="ben"), [2])          # user
        self.assertEqual(self.ids(q="other"), [3])        # label
        self.assertEqual(self.ids(q="nlp"), [2])          # tags
        self.assertEqual(self.ids(q="bash"), [3])         # name
        self.assertEqual(self.ids(q="zzz"), [])
        self.assertEqual(self.ids(q="python", limit=1), [2])

    def test_filter_ignores_cmd_when_commands_are_off(self):
        self.assertEqual(self.ids(q="tune", cmds=False), [])

    def test_summary_groups_sorts_and_totals_with_a_null_group(self):
        out = runs_summary(self.store, 30, "container", now=3000)
        self.assertEqual([(g["key"], g["runs"]) for g in out["rows"]], [(None, 2), ("c1", 1)])
        self.assertAlmostEqual(out["rows"][0]["cost"], 2.5)
        self.assertAlmostEqual(out["rows"][0]["hours"], 2.0)
        self.assertAlmostEqual(out["total"]["kwh"], 6.0)
        self.assertEqual(out["total"]["runs"], 3)
        by_user = runs_summary(self.store, 30, "user", now=3000)
        self.assertEqual([g["key"] for g in by_user["rows"]], ["ana", "ben"])
        self.assertEqual(runs_summary(self.store, 1, "user", now=3000 + 86400 * 3)["rows"], [])

    def test_csv_has_the_new_columns_and_blanks(self):
        rows = list(csv.reader(io.StringIO(runs_csv(runs_list(self.store, now=9000)))))
        head = rows[0]
        for col in ("user", "container", "cmd", "label", "tags"):
            self.assertIn(col, head)
        first = dict(zip(head, rows[1]))            # run 3: no cmd, no tags
        self.assertEqual((first["cmd"], first["tags"], first["user"]), ("", "", "ana"))
        last = dict(zip(head, rows[3]))
        self.assertEqual(last["tags"], "vision,lr-sweep")

    def test_edit_run(self):
        self.assertIsNone(edit_run(self.store, 99, {"label": "x"}))
        row = edit_run(self.store, 2, {"label": "new", "tags": None})
        self.assertEqual((row["label"], row["tags"]), ("new", None))


class RouteTests(unittest.TestCase):
    """POST /api/runs/<id> and the GET parameters, over the demo server."""

    @classmethod
    def setUpClass(cls):
        names = ("monitor", "store", "cfg", "cfg_path", "keys", "trusted_proxies", "throttle", "tls", "peers")
        cls.saved = {k: getattr(Handler, k, None) for k in names}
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
        Handler.keys = []

    GOOD = {"Content-Type": "application/json", "X-Powermon-Write": "1"}

    def call(self, method, path, body=None, headers=None, raw=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers=self.GOOD if headers is None else headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_label_and_tags_round_trip(self):
        runs = self.call("GET", "/api/runs?limit=5", headers={})[1]["runs"]
        rid = runs[0]["id"]
        code, run = self.call("POST", f"/api/runs/{rid}", {"label": "mine", "tags": "x, Y"})
        self.assertEqual((code, run["label"], run["tags"], run["id"]), (200, "mine", ["x", "y"], rid))
        self.assertEqual(self.call("GET", "/api/runs?tag=y", headers={})[1]["runs"][0]["id"], rid)
        self.assertEqual(self.call("GET", "/api/runs?q=MINE", headers={})[1]["runs"][0]["label"], "mine")
        _, cleared = self.call("POST", f"/api/runs/{rid}", {"label": "", "tags": ""})
        self.assertEqual((cleared["label"], cleared["tags"]), (None, []))
        _, only = self.call("POST", f"/api/runs/{rid}", {"label": "again"})     # tags untouched
        self.assertEqual(only["label"], "again")

    def test_errors(self):
        self.assertEqual(self.call("POST", "/api/runs/999999", {"label": "x"})[0], 404)
        self.assertEqual(self.call("POST", "/api/runs/1", {"colour": "x"})[0], 400)
        self.assertEqual(self.call("POST", "/api/runs/1", {"label": "x" * 81})[0], 400)
        self.assertEqual(self.call("POST", "/api/runs/1", raw=b"{")[0], 400)
        self.assertEqual(self.call("POST", "/api/runs/1", {"label": "x"}, headers={})[0], 403)   # guards
        self.assertEqual(self.call("POST", "/api/runs/1", raw=b"x" * 2000)[0], 413)             # body cap
        self.assertEqual(self.call("DELETE", "/api/runs/1")[0], 405)       # history is not deleted
        self.assertEqual(self.call("POST", "/api/runs/abc", {"label": "x"})[0], 404)
        self.assertEqual(self.call("POST", "/api/runs/1", {"label": "x"},
                                   headers=dict(self.GOOD, Host="evil.example"))[0], 403)

    def test_admin_scope_only(self):
        Handler.keys = [{"name": "r", "scope": "read", "hash": hash_token("rt")},
                        {"name": "a", "scope": "admin", "hash": hash_token("at")}]
        Handler.cfg["server"]["require_token_always"] = True    # loopback is otherwise exempt
        self.addCleanup(Handler.cfg["server"].pop, "require_token_always")
        read = dict(self.GOOD, **{"X-Powermon-Token": "rt"})
        admin = dict(self.GOOD, **{"X-Powermon-Token": "at"})
        self.assertEqual(self.call("POST", "/api/runs/1", {"label": "x"}, headers=read)[0], 403)
        self.assertEqual(self.call("POST", "/api/runs/1", {"label": "x"}, headers=admin)[0], 200)

    def test_summary_route(self):
        out = self.call("GET", "/api/runs/summary?days=30&by=user", headers={})[1]
        self.assertEqual({g["key"] for g in out["rows"]}, {"ana", "ben"})
        self.assertEqual(out["total"]["runs"], sum(g["runs"] for g in out["rows"]))
        costs = [g["cost"] for g in out["rows"]]
        self.assertEqual(costs, sorted(costs, reverse=True))
        self.assertIn("key", self.call("GET", "/api/runs/summary?by=container", headers={})[1]["rows"][0])
        for q in ("by=colour", "days=0", "days=400", "days=x", "days=1.5"):
            code, body = self.call("GET", "/api/runs/summary?" + q, headers={})
            self.assertEqual(code, 400, q)
            self.assertIn("error", body)

    def test_live_processes_carry_attribution(self):
        self.monitor.sample_once()
        procs = self.call("GET", "/api/now", headers={})[1]["gpu"]["procs"]
        for p in procs:
            self.assertTrue({"user", "container", "cmd"} <= set(p))


if __name__ == "__main__":
    unittest.main()
