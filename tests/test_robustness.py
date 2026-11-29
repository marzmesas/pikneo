"""Storage failures, damaged databases, clocks, daylight saving, operator
commands and memory over a long run.

Run from the repository root:  python3 -m unittest discover -s tests

The rule from CONTRIBUTING.md governs every case here: a failure must never
make the numbers smaller or invent data. Missing data reduces coverage, never
consumption.
"""
import contextlib
import io
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import powermon  # noqa: E402
from powermon import (Monitor, Store, Tariff, Throttle, _day_start, _next_day_start,  # noqa: E402
                      health, load_config, totals)

START = datetime(2026, 11, 18, 11, 0).timestamp()   # a Wednesday, before any test's TZ is set
WATTS = {"total": 100.0, "cpu": 40.0, "gpu": 0.0, "other": 60.0}


# ---------------------------------------------------------------- test doubles

class Clock:
    """Wall clock and steady clock, moved by hand. tick() is real time passing;
    step() is someone setting the wall clock."""

    def __init__(self, wall: float):
        self.wall, self.steady = wall, 5000.0

    def tick(self, seconds: float) -> None:
        self.wall += seconds
        self.steady += seconds

    def step(self, seconds: float) -> None:
        self.wall += seconds


class FlatCpu:
    """40 W, so with a 60 W baseline and a perfect PSU the wall reads 100 W."""
    source, ncpu, packages = "estimated", 4, 1

    def util(self):
        return 5.0

    def power(self, util, now):
        return 40.0

    def temp(self):
        return None

    def freq_mhz(self):
        return None


class StubGpu:
    """Idle or busy on command; optional distinct process names per sample."""
    enabled, nvidia, source, name, power_limit, fail_count = True, True, "stub", "Stub", 350.0, 0

    def __init__(self):
        self.busy, self.unique_procs, self.n = False, False, 0

    def close(self):
        pass

    def sample(self):
        self.n += 1
        procs = [{"pid": "1", "name": f"job-{self.n}" if self.unique_procs else "train.py"}]
        return {"present": True, "power_w": 300.0 if self.busy else 0.0,
                "util": 99.0 if self.busy else 0.0, "temp": 40.0, "mem_used": 0.0,
                "mem_total": 1.0, "count": 1, "devices": [], "procs": procs if self.busy else []}


class FlakyConnection:
    """Stands in for Store.db: fails on demand, like a full disk would."""

    def __init__(self, real):
        self.real = real
        self.fail = False          # every execute fails
        self.allow = None          # this many more executes succeed, then they fail
        self.fail_commit = False

    def execute(self, sql, *args):
        if not sql.lstrip().upper().startswith(("SELECT", "PRAGMA")):
            if self.fail or self.allow == 0:
                raise sqlite3.OperationalError("database or disk is full")
            if self.allow is not None:
                self.allow -= 1
        return self.real.execute(sql, *args)

    def commit(self):
        if self.fail_commit:
            raise sqlite3.OperationalError("disk I/O error")
        return self.real.commit()

    def __getattr__(self, name):
        return getattr(self.real, name)


def config(**sections):
    cfg = load_config(Path("/nonexistent.toml"))
    cfg["power"].update(psu_efficiency=1.0, baseline_w=60.0)
    for section, values in sections.items():
        cfg[section].update(values)
    return cfg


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


class MonitorCase(unittest.TestCase):
    """A Monitor over a temp database, driven by a fake clock."""

    def make(self, cfg=None, gpu=None, wall=START, cpu=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "p.db"
        self.store = Store(self.path)
        self.addCleanup(self.store.db.close)
        self.clock = Clock(wall)
        patches = [mock.patch.object(powermon.time, "time", lambda: self.clock.wall),
                   mock.patch.object(powermon, "steady_clock", lambda: self.clock.steady)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.gpu = gpu or StubGpu()
        self.m = Monitor(cfg or config(), self.store, cpu or FlatCpu(), self.gpu,
                         powermon.demo_system())
        self.m.sample_once()
        return self.m

    def run_for(self, seconds, step=2.0):
        end = self.clock.steady + seconds
        while self.clock.steady < end - 1e-9:
            self.clock.tick(step)
            self.m.sample_once()

    def recorded(self):
        row = self.store.query("SELECT COALESCE(SUM(wh),0) wh, COALESCE(SUM(secs),0) secs,"
                               " COALESCE(SUM(secs_missing),0) missing FROM hourly")[0]
        return dict(row)

    def issues(self):
        return {i["code"]: i for i in health(self.m, {}, self.m.cfg, now=self.clock.wall)["issues"]}


# ---------------------------------------------------------------- A4.1 write failures

class TransactionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "t.db")
        self.flaky = FlakyConnection(self.store.db)
        self.store.db = self.flaky

    def hours(self):
        return self.store.query("SELECT hour, wh FROM hourly ORDER BY hour")

    def test_an_interval_across_an_hour_boundary_is_all_or_nothing(self):
        hour = 1_786_200_000 // 3600 * 3600
        self.flaky.allow = 1                       # first segment written, second fails
        with self.assertRaises(sqlite3.OperationalError):
            self.store.add_energy(hour + 3000, hour + 4200, WATTS, False, 0.15)
        self.assertFalse(self.flaky.real.in_transaction)
        self.flaky.allow = None
        # The next successful commit must not publish the orphaned first segment.
        self.store.add_sample({"ts": 1.0, "total_w": 1.0, "cpu_w": 1.0, "gpu_w": 0.0,
                               "other_w": 0.0, "cpu_pct": 0.0, "ram_pct": 0.0, "gpu_util": 0.0,
                               "gpu_mem_pct": 0.0, "cpu_temp": None, "gpu_temp": None, "busy": 0})
        self.assertEqual(self.hours(), [])
        self.store.add_energy(hour + 3000, hour + 4200, WATTS, False, 0.15)
        self.assertAlmostEqual(sum(r["wh"] for r in self.hours()), 100.0 * 1200 / 3600)

    def test_a_failed_commit_is_rolled_back_not_left_pending(self):
        self.flaky.fail_commit = True
        with self.assertRaises(sqlite3.OperationalError):
            self.store.note_day(86400, 0.5)
        self.assertFalse(self.flaky.real.in_transaction)
        self.flaky.fail_commit = False
        self.store.add_energy(0, 60, WATTS, False, 0.15)
        self.assertEqual(self.store.query("SELECT COUNT(*) FROM days")[0][0], 0)


class SamplerWriteFailureTests(MonitorCase):
    def fail(self, on=True):
        if not isinstance(self.store.db, FlakyConnection):
            self.store.db = FlakyConnection(self.store.db)
        self.store.db.fail = on

    def test_energy_is_held_through_a_short_failure_and_written_once(self):
        self.make(config(sampling={"gap_max_s": 120.0}))
        self.gpu.busy = True
        self.run_for(30)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.fail()
            for _ in range(50):                    # 100 s, inside gap_max
                self.clock.tick(2)
                self.m.sample_once()
                self.assertEqual(self.m.latest["ts"], self.clock.wall)   # live view current
            self.assertEqual(self.issues()["storage_failing"]["level"], "error")
            self.assertIn("disk is full", self.issues()["storage_failing"]["message"])
            self.assertIn("100 s", self.issues()["storage_failing"]["message"])
            self.fail(False)
            self.run_for(10)
        self.assertNotIn("storage_failing", self.issues())
        lines = err.getvalue().splitlines()
        self.assertEqual(sum("writes failing" in line for line in lines), 1)
        self.assertEqual(sum("working again" in line for line in lines), 1)
        self.assertEqual(len(lines), 2)
        got = self.recorded()
        self.assertAlmostEqual(got["wh"], self.m.session_wh, places=6)   # nothing lost or doubled
        self.assertAlmostEqual(got["secs"], 140.0, places=6)
        self.assertEqual(got["missing"], 0.0)
        # The run that was open throughout reached the database once writes worked.
        self.assertEqual(self.store.query("SELECT COUNT(*) FROM runs")[0][0], 1)

    def test_beyond_gap_max_the_rest_becomes_missing_time_not_energy(self):
        self.make(config(sampling={"gap_max_s": 60.0}))
        self.run_for(20)
        before = self.recorded()["wh"]
        self.fail()
        with contextlib.redirect_stderr(io.StringIO()):
            for _ in range(100):                   # 200 s of failure
                self.clock.tick(2)
                self.m.sample_once()
                self.assertLessEqual(sum(i[1] - i[0] for i in self.m._pending), 60.0)
            self.fail(False)
            self.clock.tick(2)
            self.m.sample_once()
        got = self.recorded()
        self.assertAlmostEqual(got["secs"] + got["missing"], 20 + 200 + 2, places=6)
        self.assertAlmostEqual(got["missing"], 200 - 60, places=6)
        self.assertAlmostEqual(got["wh"] - before, 100.0 * (60 + 2) / 3600, places=6)
        self.assertLessEqual(got["wh"], self.m.session_wh + 1e-9)   # never more than measured

    def test_the_loop_survives_failing_writes_and_keeps_its_pace(self):
        self.make(config(sampling={"interval": 2.0}))
        self.fail()
        waits = []

        class Stop:
            def is_set(self):
                return len(waits) >= 3

            def wait(self, timeout):
                waits.append(timeout)
        self.m._stop = Stop()
        self.m._last_prune = 0.0                   # prune is due, and fails too
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.m.run()
        self.assertEqual(len(waits), 3)
        self.assertTrue(all(w > 1.5 for w in waits), waits)        # not spinning
        self.assertIn("prune failed", err.getvalue())
        self.assertNotIn("sample failed", err.getvalue())
        self.assertFalse(self.store.db.real.in_transaction)


# ---------------------------------------------------------------- A4.2 damaged database

class DamagedDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "powermon.db"

    def open(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            store = Store(self.path)
        self.addCleanup(store.db.close)
        return store, err.getvalue()

    def moved(self):
        return sorted(p for p in self.dir.iterdir()
                      if ".corrupt-" in p.name and not p.name.endswith(("-wal", "-shm")))

    def test_garbage_is_moved_aside_with_its_wal_and_reported_until_removed(self):
        garbage = os.urandom(8192)
        self.path.write_bytes(garbage)
        Path(f"{self.path}-wal").write_bytes(b"stale wal")
        store, err = self.open()

        moved = self.moved()
        self.assertEqual(len(moved), 1)
        self.assertEqual(moved[0].read_bytes(), garbage)               # kept, byte for byte
        # Never left beside the new file. Whether the junk -wal survives to be
        # moved depends on the SQLite build: some empty it on the failed open,
        # some delete it. Either way the stale bytes must not sit next to the
        # fresh database.
        self.assertFalse(Path(f"{self.path}-wal").exists() and
                         Path(f"{self.path}-wal").read_bytes() == b"stale wal")
        self.assertIn(str(self.path), err)
        self.assertIn(str(moved[0]), err)
        self.assertEqual(store.query("SELECT COUNT(*) FROM hourly")[0][0], 0)   # fresh, usable
        store.add_energy(0, 60, WATTS, False, 0.15)

        monitor = mock.Mock(latest={"ts": time.time()}, store=store, storage_error=None)
        monitor.meter.meter = None
        monitor.tariff.source = "flat"
        monitor.cpu.source = "rapl"
        cfg = load_config(Path("/nonexistent.toml"))
        issue = {i["code"]: i for i in health(monitor, {}, cfg)["issues"]}["database_replaced"]
        self.assertEqual(issue["level"], "error")
        self.assertIn(str(moved[0]), issue["message"])
        self.assertEqual(store.replaced(), moved)                       # survives a restart
        moved[0].unlink()
        self.assertNotIn("database_replaced",
                         {i["code"] for i in health(monitor, {}, cfg)["issues"]})

    def test_a_truncated_database_is_moved_aside(self):
        store = Store(self.path)
        for i in range(3000):
            store.add_energy(i * 3600, i * 3600 + 3600, WATTS, False, 0.15)
        store.close()
        data = self.path.read_bytes()
        self.assertGreater(len(data), 64 * 1024)
        self.path.write_bytes(data[:len(data) // 2])
        store, err = self.open()
        self.assertEqual(len(self.moved()), 1)
        self.assertIn("damaged", err)

    def test_a_healthy_database_is_left_alone(self):
        Store(self.path).add_energy(0, 3600, WATTS, False, 0.15)
        store, err = self.open()
        self.assertEqual(self.moved(), [])
        self.assertEqual(err, "")
        self.assertAlmostEqual(store.query("SELECT wh FROM hourly")[0][0], 100.0)

    def test_a_locked_or_unreadable_file_is_not_mistaken_for_damage(self):
        self.path.write_bytes(b"")
        with mock.patch.object(powermon, "check_database",
                               side_effect=sqlite3.OperationalError("database is locked")):
            with self.assertRaises(sqlite3.OperationalError):
                Store(self.path)
        self.assertEqual(self.moved(), [])

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores permissions")
    def test_unmovable_damage_is_fatal_at_startup(self):
        self.path.write_bytes(os.urandom(4096))
        cfg_path = self.dir / "config.toml"
        cfg_path.write_text(f'[sampling]\ndb = "{self.path}"\n', encoding="utf-8")
        os.chmod(self.dir, 0o500)
        self.addCleanup(os.chmod, self.dir, 0o700)
        err = io.StringIO()
        with mock.patch.object(sys, "argv", ["powermon.py", str(cfg_path)]), \
                contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(powermon.main(), 2)
        self.assertIn("could not be moved aside", err.getvalue())
        self.assertTrue(self.path.exists())


# ---------------------------------------------------------------- A4.3 WAL and shutdown

class WalAndShutdownTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_reads_hold_no_snapshot_and_the_wal_stays_bounded(self):
        store = Store(self.dir / "w.db")
        self.addCleanup(store.db.close)
        row = {"total_w": 1.0, "cpu_w": 1.0, "gpu_w": 0.0, "other_w": 0.0, "cpu_pct": 0.0,
               "ram_pct": 0.0, "gpu_util": 0.0, "gpu_mem_pct": 0.0, "cpu_temp": None,
               "gpu_temp": None, "busy": 0}
        wal = Path(f"{store.path}-wal")
        biggest = 0
        for i in range(4000):
            store.add_sample(dict(row, ts=float(i)))
            store.add_energy(i * 2.0, i * 2.0 + 2, WATTS, False, 0.15)
            if i % 10 == 0:
                totals(store, {"tariff": {"rate": 0.15, "mode": "flat"}})
                self.assertFalse(store.db.in_transaction)
                biggest = max(biggest, wal.stat().st_size)
        # wal_autocheckpoint=256 pages: the file is reused from the start, not grown.
        self.assertLess(biggest, 2 * 1024 * 1024)

    def test_close_checkpoints_the_wal_into_the_database(self):
        path = self.dir / "c.db"
        store = Store(path)
        store.add_energy(0, 3600, WATTS, False, 0.15)
        store.close()
        wal = Path(f"{path}-wal")
        self.assertTrue(not wal.exists() or wal.stat().st_size == 0)
        copy = self.dir / "only-main.db"
        copy.write_bytes(path.read_bytes())          # the main file alone has the data
        self.assertAlmostEqual(sqlite3.connect(copy).execute("SELECT wh FROM hourly").fetchone()[0],
                               100.0)

    def test_sigterm_shuts_the_daemon_down_cleanly(self):
        db = self.dir / "d.db"
        cfg = self.dir / "config.toml"
        cfg.write_text(f'[server]\nport = 0\n[sampling]\ndb = "{db}"\n[gpu]\nenabled = false\n',
                       encoding="utf-8")
        proc = subprocess.Popen([sys.executable, str(ROOT / "powermon.py"), str(cfg)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            line = proc.stdout.readline()
            self.assertIn("powermon:", line)
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.wait(20), 0, proc.stderr.read())
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdout.close()
            proc.stderr.close()
        wal = Path(f"{db}-wal")
        self.assertTrue(not wal.exists() or wal.stat().st_size == 0)
        self.assertGreaterEqual(sqlite3.connect(db).execute("SELECT COUNT(*) FROM samples")
                                .fetchone()[0], 1)


# ---------------------------------------------------------------- A5 clocks

class ClockStepTests(MonitorCase):
    def test_a_backward_step_adds_real_time_only_and_survives_a_repeated_timestamp(self):
        self.make()
        self.run_for(10)
        repeat = self.clock.wall - 4                 # a timestamp already in `samples`
        before = self.recorded()["wh"]
        self.clock.tick(2)
        self.clock.step(repeat - self.clock.wall)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.m.sample_once()
        self.assertIn("clock stepped", err.getvalue())
        self.assertIsNone(self.m.storage_error)
        self.assertAlmostEqual(self.recorded()["wh"] - before, 100.0 * 2 / 3600)
        self.assertGreaterEqual(self.store.query("SELECT MIN(wh) FROM hourly")[0][0], 0.0)

    def test_a_forward_step_invents_no_energy(self):
        for jump in (30.0, 7200.0):                  # inside gap_max, and far beyond it
            with self.subTest(jump=jump):
                self.make()
                self.run_for(10)
                before = self.recorded()
                self.clock.tick(2)
                self.clock.step(jump)
                with contextlib.redirect_stderr(io.StringIO()):
                    self.m.sample_once()
                after = self.recorded()
                self.assertAlmostEqual(after["wh"] - before["wh"], 100.0 * 2 / 3600)
                self.assertAlmostEqual(after["secs"] - before["secs"], 2.0)

    def test_waking_from_suspend_is_a_gap(self):
        self.make()
        self.run_for(10)
        before = self.recorded()
        self.clock.tick(3 * 3600)                    # CLOCK_BOOTTIME counts the sleep
        self.m.sample_once()
        self.assertEqual(self.recorded(), before)
        self.run_for(4)
        self.assertAlmostEqual(self.recorded()["secs"] - before["secs"], 4.0)

    def test_idle_alert_neither_fires_on_a_forward_step_nor_sticks_on_a_backward_one(self):
        cfg = config(alerts={"idle_w": 50.0, "after_min": 10.0, "remind_min": 0.0})
        self.make(cfg)
        self.run_for(60)
        with contextlib.redirect_stderr(io.StringIO()):
            self.clock.tick(2)
            self.clock.step(3600)
            self.m.sample_once()
        self.assertFalse(self.m.latest["alert"]["active"])
        self.run_for(540)                            # ten real minutes in all
        self.assertTrue(self.m.latest["alert"]["active"])

        self.make(cfg)
        self.run_for(500)
        with contextlib.redirect_stderr(io.StringIO()):
            self.clock.tick(2)
            self.clock.step(-3600)
            self.m.sample_once()
        self.run_for(100)
        self.assertTrue(self.m.latest["alert"]["active"])

    def test_a_run_closes_on_time_after_a_backward_step_and_keeps_its_length(self):
        self.make(config(activity={"run_min_s": 60, "run_gap_s": 120}))
        self.gpu.busy = True
        self.run_for(300)
        self.gpu.busy = False
        self.run_for(20)
        with contextlib.redirect_stderr(io.StringIO()):
            self.clock.tick(2)
            self.clock.step(-3600)
            self.m.sample_once()
        self.run_for(110)                            # past run_gap_s of real idle time
        (run,) = powermon.runs_list(self.store, now=self.clock.wall)
        self.assertFalse(run["running"])
        self.assertAlmostEqual(run["seconds"], 300, delta=3)
        self.assertAlmostEqual(run["avg_w"], 400.0)

    def test_a_forward_step_does_not_dilute_an_open_run(self):
        self.make(config(activity={"run_min_s": 60, "run_gap_s": 120}))
        self.gpu.busy = True
        self.run_for(100)
        with contextlib.redirect_stderr(io.StringIO()):
            self.clock.tick(2)
            self.clock.step(3600)
            self.m.sample_once()
        self.run_for(100)
        run = self.m.runs.current()
        self.assertAlmostEqual(run["avg_w"], 400.0)
        self.assertAlmostEqual(run["seconds"], 202, delta=3)

    def test_suspend_countdown_survives_a_step_but_restarts_after_a_real_gap(self):
        cfg = config(suspend={"after_idle_min": 10.0, "command": "true",
                              "max_cpu_pct": 100.0, "skip_if_logged_in": False})
        self.make(cfg)
        fired = []
        self.m.suspend._runner = fired.append
        self.run_for(300)
        with contextlib.redirect_stderr(io.StringIO()):
            self.clock.tick(2)
            self.clock.step(3600)
            self.m.sample_once()
        self.assertEqual(fired, [])
        self.run_for(300)
        self.assertEqual(fired, ["true"])            # ten real minutes, not one hour
        self.run_for(300)
        self.clock.tick(3600)                        # asleep: the countdown starts over
        self.run_for(300)
        self.assertEqual(fired, ["true"])


# ---------------------------------------------------------------- A5 days, DST, half-hour zones

class LocalDayTests(MonitorCase):
    """Buckets are local clock hours; days and months are local. Every bucket
    belongs to exactly one day, so the days add up to "all"."""

    def drive(self, start, end, step=300.0):
        """100 W from local `start` to `end`, sampled every `step` seconds."""
        self.make(config(sampling={"gap_max_s": 600.0},
                         tariff={"standing_charge_per_day": 0.5}), wall=start)
        self.run_for(end - start, step)

    def kwh(self, period, when):
        return totals(self.store, self.m.cfg, now=when)[period]

    def check_days(self, first_day: datetime, days: int):
        start = _day_start(first_day)
        end = _day_start(first_day + timedelta(days=days))
        self.drive(start, end)
        everything = self.kwh("all", datetime.fromtimestamp(start))
        self.assertAlmostEqual(everything["kwh"], 0.1 * (end - start) / 3600, places=9)
        summed, lengths = 0.0, []
        for d in range(days):
            noon = (first_day + timedelta(days=d)).replace(hour=12)
            today = self.kwh("today", noon)
            hours = (_next_day_start(noon) - _day_start(noon)) / 3600
            lengths.append(hours)
            self.assertAlmostEqual(today["kwh"], 0.1 * hours, places=9, msg=noon)
            self.assertEqual(today["days"], 1, msg=noon)
            self.assertAlmostEqual(today["standing_cost"], 0.5, msg=noon)
            summed += today["kwh"]
        self.assertAlmostEqual(summed, everything["kwh"], places=9)
        return lengths

    def test_daylight_saving_days_count_every_hour_once(self):
        zones = {"Europe/Berlin": ((2026, 3, 28), (2026, 10, 24)),
                 "Australia/Sydney": ((2026, 4, 4), (2026, 10, 3)),
                 "Australia/Adelaide": ((2026, 4, 4), (2026, 10, 3))}   # half-hour zone with DST
        for zone, days in zones.items():
            for first in days:
                with self.subTest(zone=zone, day=first), timezone_set(zone):
                    lengths = self.check_days(datetime(*first), 3)
                    self.assertIn(sorted(lengths), ([23.0, 24.0, 24.0], [24.0, 24.0, 25.0]))

    def test_half_hour_zone_midnight_does_not_split_a_bucket(self):
        with timezone_set("Asia/Kolkata"):
            evening = datetime(2026, 11, 18, 23, 0).timestamp()
            self.drive(evening, evening + 75 * 60)                 # until 00:15
            after_midnight = datetime(2026, 11, 19, 0, 15)
            self.assertAlmostEqual(self.kwh("today", after_midnight)["kwh"], 0.1 * 0.25, places=9)
            self.assertAlmostEqual(self.kwh("today", datetime(2026, 11, 18, 23, 30))["kwh"],
                                   0.1 * 1.0, places=9)
            self.assertAlmostEqual(self.kwh("all", after_midnight)["kwh"], 0.1 * 1.25, places=9)
            hours = [r[0] for r in self.store.query("SELECT hour FROM hourly")]
            self.assertTrue(all(h % 3600 == 1800 for h in hours), hours)   # local hours

    def test_rows_bucketed_by_utc_hour_before_the_change_still_count(self):
        with timezone_set("Asia/Kolkata"):
            store = Store(Path(tempfile.mkdtemp()) / "old.db")
            self.addCleanup(store.db.close)
            utc_hour = datetime(2026, 11, 18, 22, 0).timestamp() // 3600 * 3600
            store.execute("INSERT INTO hourly (hour, wh, wh_busy, wh_idle, gpu_wh, cpu_wh,"
                          " other_wh, cost, rate, secs, max_w) VALUES (?,100,0,100,0,40,60,"
                          "0.015,0.15,3600,100)", (int(utc_hour),))
            store.add_energy(utc_hour + 3600, utc_hour + 7200, WATTS, False, 0.15)
            got = totals(store, {"tariff": {"rate": 0.15, "mode": "flat"}})["all"]
            self.assertAlmostEqual(got["kwh"], 0.2)
            self.assertAlmostEqual(got["hours"], 2.0)

    def test_month_across_fall_back_and_its_projection(self):
        with timezone_set("Europe/Berlin"):
            start = datetime(2026, 10, 1).timestamp()
            end = datetime(2026, 11, 1).timestamp()
            store = Store(Path(tempfile.mkdtemp()) / "m.db")
            self.addCleanup(store.db.close)
            store.add_energy(start - 7200, end + 7200, WATTS, False, 0.15)
            month = totals(store, {"tariff": {"rate": 0.15, "mode": "flat"}},
                           now=datetime(2026, 10, 31, 23, 0))["month"]
            self.assertAlmostEqual(month["hours"], 31 * 24 + 1)    # 745 h in October
            self.assertAlmostEqual(month["kwh"], 0.1 * 745)
            self.assertAlmostEqual(month["projected_30d_kwh"], 0.1 * 720)   # real hours, not days


# ---------------------------------------------------------------- A6 operator commands

class OperatorCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.db = self.dir / "powermon.db"
        self.cfg = self.dir / "config.toml"
        self.cfg.write_text(f'[sampling]\ndb = "{self.db}"\n', encoding="utf-8")

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["powermon.py", *args]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = powermon.main()
        return code, out.getvalue(), err.getvalue()

    def populate(self):
        store = Store(self.db)
        store.add_energy(0, 7200, WATTS, False, 0.15)
        store.note_day(0, 0.5)
        return store

    def test_check(self):
        code, out, _ = self.run_main("--check", str(self.cfg))
        self.assertEqual((code, out.count("\n")), (0, 1))
        self.assertIn("ok", out)
        self.assertFalse(self.db.exists())                       # nothing created

        self.populate().close()
        self.assertEqual(self.run_main("--check", str(self.cfg))[0], 0)

        self.db.write_bytes(os.urandom(4096))
        code, _, err = self.run_main("--check", str(self.cfg))
        self.assertNotEqual(code, 0)
        self.assertIn(str(self.db), err)

        self.db.unlink()
        self.cfg.write_text(f'[sampling]\ndb = "{self.db}"\n[tariff]\nmode = "sometimes"\n',
                            encoding="utf-8")
        code, _, err = self.run_main("--check", str(self.cfg))
        self.assertNotEqual(code, 0)
        self.assertIn("tariff.mode", err)

    def test_backup_is_consistent_online_and_never_overwrites(self):
        store = self.populate()                                   # daemon-style, still open
        self.addCleanup(store.db.close)
        dest = self.dir / "copy.db"
        code, out, _ = self.run_main(str(self.cfg), "--backup", str(dest))
        self.assertEqual(code, 0)
        self.assertIn("hourly 2", out)
        self.assertIn("days 1", out)
        self.assertIn(str(dest.stat().st_size), out)
        copy = sqlite3.connect(dest)
        self.assertEqual(copy.execute("PRAGMA journal_mode").fetchone()[0], "delete")
        self.assertAlmostEqual(copy.execute("SELECT SUM(wh) FROM hourly").fetchone()[0], 200.0)
        copy.close()

        dest.write_bytes(b"precious")
        code, _, err = self.run_main(str(self.cfg), "--backup", str(dest))
        self.assertEqual(code, 2)
        self.assertIn("not overwriting", err)
        self.assertEqual(dest.read_bytes(), b"precious")

    def test_restore_refuses_while_open_verifies_and_keeps_the_old_database(self):
        backup = self.dir / "backup.db"
        self.populate().close()
        self.assertEqual(self.run_main(str(self.cfg), "--backup", str(backup))[0], 0)

        store = Store(self.db)                                    # the "daemon" carries on
        store.add_energy(7200, 10800, WATTS, False, 0.15)
        code, _, err = self.run_main(str(self.cfg), "--restore", str(backup))
        self.assertEqual(code, 2)
        self.assertIn("powermon running", err)
        store.close()

        garbage = self.dir / "garbage.db"
        garbage.write_bytes(os.urandom(4096))
        self.assertEqual(self.run_main(str(self.cfg), "--restore", str(garbage))[0], 2)
        alien = self.dir / "alien.db"
        sqlite3.connect(alien).execute("CREATE TABLE other (x)").connection.close()
        code, _, err = self.run_main(str(self.cfg), "--restore", str(alien))
        self.assertEqual(code, 2)
        self.assertIn("not a powermon database", err)

        code, out, _ = self.run_main(str(self.cfg), "--restore", str(backup))
        self.assertEqual(code, 0, out)
        aside = [p for p in self.dir.iterdir() if ".before-restore-" in p.name
                 and not p.name.endswith(("-wal", "-shm"))]
        self.assertEqual(len(aside), 1)
        self.assertIn(str(aside[0]), out)
        old = sqlite3.connect(aside[0])
        self.assertAlmostEqual(old.execute("SELECT SUM(wh) FROM hourly").fetchone()[0], 300.0)
        old.close()
        restored = Store(self.db)
        self.addCleanup(restored.db.close)
        self.assertAlmostEqual(restored.query("SELECT SUM(wh) FROM hourly")[0][0], 200.0)
        self.assertTrue(backup.exists())                          # the backup is not consumed


# ---------------------------------------------------------------- A7 memory

class LongRunMemoryTests(MonitorCase):
    SAMPLES = 40_000      # x 30 s = two weeks of uptime in about three seconds

    def test_two_weeks_of_samples_leave_every_structure_bounded(self):
        cfg = config(sampling={"gap_max_s": 60.0, "raw_retention_days": 7},
                     activity={"run_min_s": 60, "run_gap_s": 120})
        self.make(cfg, cpu=powermon.DemoCpu())
        with self.store.lock:
            self.store.db.execute("PRAGMA synchronous=OFF")
        self.gpu.unique_procs = True
        for i in range(self.SAMPLES):
            self.gpu.busy = (i // 200) % 2 == 0           # 100-minute runs, every new name
            self.clock.tick(30)
            self.m.sample_once()
            self.m.prune_due(self.clock.wall)
            if self.m.runs._run:
                self.assertLessEqual(len(self.m.runs._run["names"]), self.m.runs.MAX_NAMES)
        self.assertLessEqual(len(self.m.recent), 180)
        self.assertEqual(self.m._pending, [])
        self.assertIsNone(self.m._lost)
        oldest = self.store.query("SELECT MIN(ts) FROM samples")[0][0]
        self.assertGreaterEqual(oldest, self.clock.wall - 7 * 86400 - 3600)   # pruned
        self.assertEqual(self.store.query("SELECT COUNT(*) FROM days")[0][0], 15)

        # The auth throttle, under a spray of forged addresses.
        throttle = Throttle()
        for i in range(10_000):
            throttle.record_failure(f"10.{i // 65536}.{i // 256 % 256}.{i % 256}")
        self.assertLessEqual(len(throttle._fails), 4097)
        # A "now"-only dynamic price, one point per 5 minutes for two weeks.
        tariff = Tariff({"tariff": {"mode": "dynamic", "rate": 0.15, "dynamic_source": "http",
                                    "dynamic_url": "http://127.0.0.1/p"}},
                        fetch=lambda ts: {ts: 0.2})
        for i in range(14 * 288):
            tariff.load(START + i * 300)
        self.assertLessEqual(len(tariff._points), 2 * 288 + 1)


if __name__ == "__main__":
    unittest.main()
