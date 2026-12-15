"""pikneo.autolog(): W&B and MLflow runs become tracked runs on their own.

Run from the repository root:  python3 -m unittest discover -s tests

No third-party package is needed or imported. The fakes below are written as
real packages into a temporary directory, so that importing them goes through
autolog's import hook, and they copy what the real libraries do in the ways
the hooks rely on (wandb 0.31: wandb.log rebound to the run's method at init,
Run._finish as the end of every way out, NoopRun; mlflow 3.18: start_run and
end_run in mlflow.tracking.fluent, ActiveRun.__exit__ calling the module's
end_run, a per-thread active run).
"""
import importlib
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
import warnings
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pikneo  # noqa: E402
from test_integrations import ServerCase  # noqa: E402
from test_track import setUpModule, tearDownModule  # noqa: E402,F401  (the daemon's log lines)

FAKE_WANDB = '''
import sys
LOADS = getattr(sys, "_fake_wandb_loads", 0) + 1     # how many times this module ran
sys._fake_wandb_loads = LOADS
run = None

class Config(dict):
    def update(self, d, allow_val_change=None):
        super().update(d)
        self.allow = allow_val_change

class Run:
    disabled = False
    def __init__(self, name=None, tags=None, mode="offline"):
        self.name, self.tags, self.offline = name, tuple(tags or ()), mode == "offline"
        self.id, self.url = "id%d" % id(self), None if self.offline else "https://wandb.example/r/1"
        self.config, self.summary, self.calls, self._is_finished = Config(), {}, [], False
        self.exit_code = None
    def log(self, data, step=None, commit=None):
        if self._is_finished:
            raise RuntimeError("finished")
        self.calls.append((data, step, commit))
    def rows(self):                 # what W&B would keep: one row per committed step
        rows, row, n = [], {}, 0
        for data, step, commit in self.calls:
            if step is not None and step > n and row:
                rows.append((n, row)); row = {}
            n = step if step is not None else n
            row.update(data)
            if (step is None and commit is None) or commit:
                rows.append((n, row)); row = {}; n += 1
        return rows + ([(n, row)] if row else [])
    def _finish(self, exit_code=None):
        global run, log
        if self._is_finished:
            return
        self._is_finished, self.exit_code = True, exit_code
        if run is self:
            run, log = None, _preinit
    def finish(self, exit_code=None):
        self._finish(exit_code)
    def __enter__(self):
        return self
    def __exit__(self, exc_type, exc, tb):
        self._finish(exit_code=1 if exc_type else 0)

class NoopRun(Run):
    disabled = True
    def log(self, data, *args, **kwargs):
        self.summary.update(data)
    def _finish(self, *args, **kwargs):
        pass

def _preinit(*args, **kwargs):
    raise RuntimeError("wandb.log before wandb.init")
log = _preinit

def init(name=None, tags=None, mode="offline", reinit="default", config=None):
    global run, log
    if mode == "disabled":
        run = NoopRun(name, tags, mode); log = run.log
        return run
    if run is not None and reinit == "default":
        return run                              # the run already going
    run = Run(name, tags, mode)
    log = run.log
    return run

def finish(exit_code=None):
    if run:
        run.finish(exit_code=exit_code)
'''

FAKE_FLUENT = '''
import threading
_stack = threading.local()
METRICS, TAGS, ENDED = [], [], []
_count = [0]

class Info:
    def __init__(self, run_id, run_name):
        self.run_id, self.run_name, self.experiment_id = run_id, run_name, "0"

class ActiveRun:
    def __init__(self, run_id, run_name):
        self.info = Info(run_id, run_name)
    def __enter__(self):
        return self
    def __exit__(self, exc_type, exc, tb):
        if any(r.info.run_id == self.info.run_id for r in _runs()):
            end_run("FINISHED" if exc_type is None else "FAILED")
        return exc_type is None

def _runs():
    if not hasattr(_stack, "runs"):
        _stack.runs = []
    return _stack.runs

def active_run():
    return _runs()[-1] if _runs() else None

class Metric:
    def __init__(self, key, value, timestamp, step, model_id=None, dataset_name=None,
                 dataset_digest=None, run_id=None):
        self.key, self.value, self.timestamp, self.step = key, value, timestamp, step

class MlflowClient:
    """As in mlflow: the fluent functions below go through it."""
    def __init__(self, tracking_uri=None):
        self.tracking_uri = tracking_uri or get_tracking_uri()
    def create_run(self, experiment_id, start_time=None, tags=None, run_name=None):
        _count[0] += 1
        return ActiveRun("r%d" % _count[0], run_name or "run-%d" % _count[0])
    def set_terminated(self, run_id, status=None, end_time=None):
        ENDED.append((run_id, status or "FINISHED"))
    def log_batch(self, run_id, metrics=(), params=(), tags=(), synchronous=None):
        for m in metrics:
            METRICS.append((run_id, m.key, m.value, m.step, m.timestamp))
    def log_metric(self, run_id, key, value, timestamp=None, step=None, synchronous=None,
                   dataset_name=None, dataset_digest=None, model_id=None):
        METRICS.append((run_id, key, value, step, timestamp))
    def set_tag(self, run_id, key, value):
        TAGS.append((run_id, key, value))

def start_run(run_id=None, experiment_id=None, run_name=None, nested=False, tags=None):
    if _runs() and not nested:
        raise Exception("Run is already active")
    tags = dict(tags or {})
    if nested and _runs():
        tags["mlflow.parentRunId"] = _runs()[-1].info.run_id
    run = MlflowClient().create_run("0", tags=tags, run_name=run_name)
    _runs().append(run)
    return run

def end_run(status="FINISHED"):
    if _runs():
        MlflowClient().set_terminated(_runs().pop().info.run_id, status)

def _target(run_id):
    if run_id:
        return run_id
    if not _runs():
        start_run()
    return _runs()[-1].info.run_id

def log_metric(key, value, step=None, synchronous=None, timestamp=None, run_id=None):
    MlflowClient().log_metric(_target(run_id), key, value, timestamp, step, synchronous)

def log_metrics(metrics, step=None, synchronous=None, run_id=None, timestamp=None):
    ts = timestamp
    MlflowClient().log_batch(_target(run_id), [Metric(k, v, ts, step or 0)
                                               for k, v in metrics.items()], synchronous=synchronous)

def get_tracking_uri():
    return "file:/tmp/mlruns"
'''

FAKE_MLFLOW = '''
from mlflow.tracking.fluent import (start_run, end_run, active_run, log_metric, log_metrics,
                                    MlflowClient, get_tracking_uri)
'''


class AutologCase(ServerCase):
    def setUp(self):
        super().setUp()
        # Runs other tests left open would be joined: each test starts with none.
        open_runs = mock.patch.object(pikneo, "_TRACK_OPEN", {})
        open_runs.start()
        self.addCleanup(open_runs.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        for path, text in (("wandb/__init__.py", FAKE_WANDB), ("mlflow/__init__.py", FAKE_MLFLOW),
                           ("mlflow/tracking/__init__.py", ""),
                           ("mlflow/tracking/fluent.py", FAKE_FLUENT),
                           ("mlflow/entities/__init__.py", "from mlflow.tracking.fluent import Metric\n")):
            (base / path).parent.mkdir(parents=True, exist_ok=True)
            (base / path).write_text(textwrap.dedent(text))
        sys.path.insert(0, str(base))
        importlib.invalidate_caches()
        self.addCleanup(self.forget, str(base))

    def forget(self, path):
        pikneo.autolog(disable=True)
        sys.path.remove(path)
        for name in [m for m in sys.modules if m.split(".")[0] in ("wandb", "mlflow")]:
            del sys.modules[name]
        self.assertEqual((pikneo._AUTO_RUNS, pikneo._AUTO_UNDO), ({}, []))

    def runs(self, label):
        return [dict(r) for r in self.monitor.store.query(
            "SELECT id, status, label, tags, link FROM runs WHERE label=? ORDER BY id", (label,))]

    def autolog(self, **kw):
        return pikneo.autolog(**kw)

    def fresh(self, key):
        """A new reading for the Pikneo run of a tracker run, as if time passed."""
        pikneo._AUTO_RUNS[key].tr.refresh()


class WandbTests(AutologCase):
    def test_autolog_before_import_names_tags_and_closes_the_run(self):
        self.autolog(tags="mine")
        import wandb
        self.assertTrue(hasattr(wandb.init, "_pikneo"))
        run = wandb.init(name="resnet", tags=["vision", "not a tag!"])
        self.assertIs(wandb.log.__func__, wandb.Run.log)    # the module's log is the run's
        st = pikneo._AUTO_RUNS[id(run)]
        for step in range(4):
            wandb.log({"loss": 1.0 / (step + 1)}, step=step)
        self.fresh(id(run))
        run.log({"loss": 0.1}, step=4)
        wandb.finish()
        rows = dict(run.rows())
        self.assertEqual(sorted(rows), [0, 1, 2, 3, 4])               # none dropped
        self.assertEqual([s for s, r in sorted(rows.items()) if "pikneo/energy_kwh" in r], [0, 4])
        self.assertEqual(rows[2], {"loss": 1.0 / 3})                   # sparse
        self.assertEqual((run.config["pikneo/run_id"], run.config.allow), (st.tr.id, True))
        self.assertIn("pikneo/host", run.config)
        self.assertEqual(run.summary["pikneo/final/run_id"], st.tr.id)
        (row,) = self.runs("resnet")
        self.assertEqual((row["status"], row["tags"], row["link"]), ("done", "mine,vision", None))
        self.assertEqual(pikneo._AUTO_RUNS, {})

    def test_autolog_after_import_the_with_form_and_exit_codes(self):
        import wandb
        self.autolog()
        with self.assertRaises(ValueError):
            with wandb.init(name="w-raise", mode="online"):
                raise ValueError("boom")
        wandb.init(name="w-code")
        wandb.finish(exit_code=1)
        with wandb.init(name="w-ok"):
            pass
        self.assertEqual([r["status"] for r in self.runs("w-raise") + self.runs("w-code")
                          + self.runs("w-ok")], ["failed", "failed", "done"])
        self.assertEqual(self.runs("w-raise")[0]["link"], "https://wandb.example/r/1")

    def test_user_keys_win_and_commit_false_gets_one_injection_per_row(self):
        self.autolog()
        import wandb
        run = wandb.init(name="w-partial")
        mine = {"loss": 1.0, "pikneo/power_w": -1.0}
        wandb.log(mine, commit=False)
        self.assertEqual(mine, {"loss": 1.0, "pikneo/power_w": -1.0})   # the caller's dict untouched
        wandb.log({"acc": 0.5}, commit=False)
        wandb.log({"lr": 0.1})
        wandb.log({"loss": 0.9})
        wandb.finish()
        rows = run.rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][1]["pikneo/power_w"], -1.0)
        self.assertIn("pikneo/energy_kwh", rows[0][1])
        self.assertEqual(sum("pikneo/energy_kwh" in data for data, _, _ in run.calls), 1)
        self.assertNotIn("pikneo/energy_kwh", rows[1][1])

    def test_reinit_returning_the_same_run_and_two_runs_at_once(self):
        self.autolog()
        import wandb
        a = wandb.init(name="w-a")
        self.assertIs(wandb.init(name="w-a"), a)
        b = wandb.init(name="w-b", reinit="create_new")
        a.log({"x": 1})
        b.log({"x": 2})
        self.assertNotEqual(pikneo._AUTO_RUNS[id(a)].tr.id, pikneo._AUTO_RUNS[id(b)].tr.id)
        a.finish()
        b.finish()
        self.assertEqual([len(self.runs("w-a")), len(self.runs("w-b"))], [1, 1])
        self.assertIn("pikneo/final/run_id", a.summary)
        self.assertEqual(b.summary["pikneo/final/run_id"], self.runs("w-b")[0]["id"])

    def test_disabled_mode_does_nothing_quietly(self):
        self.autolog()
        import wandb
        seen = self.warned(lambda: (wandb.init(name="w-off", mode="disabled"),
                                    wandb.log({"loss": 1}), wandb.finish()))
        self.assertEqual((seen, self.runs("w-off"), pikneo._AUTO_RUNS), ([], [], {}))

    def test_a_dead_daemon_changes_nothing_but_one_warning(self):
        self.autolog(url="http://127.0.0.1:9")
        import wandb
        holder = []

        def train():
            run = wandb.init(name="w-dead")
            for step in range(3):
                wandb.log({"loss": step}, step=step)
            wandb.finish()
            holder.append(run)
        seen = self.warned(train)
        self.assertEqual(len(seen), 1)
        run = holder[0]
        self.assertEqual(run.calls, [({"loss": s}, s, None) for s in range(3)])
        self.assertEqual((dict(run.config), run.summary), ({}, {}))

    def test_a_hook_that_raises_leaves_the_call_as_it_was(self):
        self.autolog()
        import wandb
        run = wandb.init(name="w-broken")
        st = pikneo._AUTO_RUNS[id(run)]
        with mock.patch.object(pikneo._Auto, "take", side_effect=ValueError("bug")):
            data = {"loss": 1}
            seen = self.warned(lambda: (wandb.log(data, step=3, commit=True),
                                        wandb.log(data, step=4)))
        self.assertEqual(run.calls, [({"loss": 1}, 3, True), ({"loss": 1}, 4, None)])
        self.assertIs(run.calls[0][0], data)
        self.assertEqual(len(seen), 1)
        self.assertIn("ValueError", st.tr.error)
        with mock.patch.object(pikneo, "_auto_begin", side_effect=ValueError("bug")):
            self.warned(lambda: self.assertEqual(wandb.init(name="w-x", reinit="create_new").name,
                                                 "w-x"))
        run.finish()
        with self.assertRaises(RuntimeError):           # the tracker's own error, unchanged
            run.log({"late": 1})

    def test_a_run_started_in_another_thread(self):
        self.autolog()
        import wandb
        holder = []

        def train():
            with wandb.init(name="w-thread") as run:
                run.log({"loss": 1})
            holder.append(run)
        t = threading.Thread(target=train)
        t.start()
        t.join()
        self.assertEqual(self.runs("w-thread")[0]["status"], "done")
        self.assertIn("pikneo/energy_kwh", holder[0].calls[0][0])


class MlflowTests(AutologCase):
    def metrics(self, run_id):
        from mlflow.tracking import fluent
        return [m for m in fluent.METRICS if m[0] == run_id]

    def test_log_metric_once_per_step_log_metrics_merged_nested_ignored(self):
        self.autolog()
        import mlflow
        from mlflow.tracking import fluent
        with mlflow.start_run(run_name="ml-a") as run:
            rid = run.info.run_id
            for step in range(3):
                mlflow.log_metric("loss", 1.0, step=step)
                mlflow.log_metric("acc", 0.5, step, None, 1234)     # positional, with timestamp
                if step == 1:
                    self.fresh(("mlflow", rid))
            mlflow.log_metrics({"lr": 0.1, "pikneo/power_w": -1.0}, step=7)
            self.fresh(("mlflow", rid))
            mlflow.log_metrics({"lr": 0.1}, step=8)
            with mlflow.start_run(run_name="child", nested=True) as child:
                mlflow.log_metric("c", 1.0, step=1)
        got = self.metrics(rid)
        user = [(k, s) for _, k, _, s, _ in got if not k.startswith("pikneo/")]
        self.assertEqual(user, [("loss", 0), ("acc", 0), ("loss", 1), ("acc", 1), ("loss", 2),
                                ("acc", 2), ("lr", 7), ("lr", 8)])
        live = sorted({s for _, k, _, s, _ in got if k == "pikneo/energy_kwh"})
        self.assertEqual(live, [0, 2, 8])           # the opening reading, then each fresh one
        self.assertIn((rid, "pikneo/power_w", -1.0, 7, None), got)    # the caller's value kept
        self.assertTrue(all(m[4] == 1234 for m in got if m[1] == "pikneo/energy_kwh" and m[3] == 1))
        self.assertEqual([m[1] for m in self.metrics(child.info.run_id)], ["c"])
        self.assertIn("pikneo/final/energy_kwh", {m[1] for m in got if m[3] == 0})
        (row,) = self.runs("ml-a")
        self.assertEqual(row["status"], "done")
        self.assertIn((rid, "pikneo.run_id", str(row["id"])), fluent.TAGS)
        self.assertIn("pikneo.host", {k for r, k, _ in fluent.TAGS if r == rid})
        self.assertEqual(self.runs("child"), [])

    def test_a_logger_holding_its_own_client_like_lightnings(self):
        """Lightning's MLFlowLogger: create_run, log_batch and set_terminated on
        a client with its own tracking URI, never mlflow.start_run."""
        self.autolog()
        import mlflow
        from mlflow.entities import Metric
        from mlflow.tracking import fluent
        client = mlflow.MlflowClient("http://user:pw@mlflow.example:5000")
        run = client.create_run("0", tags={"mlflow.runName": "pl-ml"}, run_name="pl-ml")
        rid = run.info.run_id
        client.log_batch(rid, metrics=[Metric("loss", 1.0, 5, 3)])
        client.log_batch(rid, params=["p"])                 # no metrics: left as it is
        client.set_terminated(rid, "FAILED")
        got = self.metrics(rid)
        self.assertIn((rid, "loss", 1.0, 3, 5), got)
        self.assertIn((rid, "pikneo/energy_kwh", 3, 5), [(r, k, s, t) for r, k, _, s, t in got])
        self.assertIn("pikneo/final/energy_kwh", {m[1] for m in got})
        (row,) = self.runs("pl-ml")
        self.assertEqual(row["status"], "failed")
        self.assertEqual(row["link"], f"http://mlflow.example:5000/#/experiments/0/runs/{rid}")
        self.assertIn((rid, "pikneo.run_id", str(row["id"])), fluent.TAGS)
        self.assertEqual(fluent.ENDED[-1], (rid, "FAILED"))

    def test_failed_killed_and_the_context_manager(self):
        import mlflow
        self.autolog()
        for status in ("FAILED", "KILLED", "FINISHED"):
            mlflow.start_run(run_name=f"ml-{status}")
            mlflow.end_run(status)
        with self.assertRaises(KeyError):
            with mlflow.start_run(run_name="ml-raise"):
                raise KeyError("x")
        self.assertEqual([self.runs(n)[0]["status"] for n in
                          ("ml-FAILED", "ml-KILLED", "ml-FINISHED", "ml-raise")],
                         ["failed", "failed", "done", "failed"])

    def test_active_run_is_per_thread(self):
        self.autolog()
        import mlflow
        ids = {}

        def train(name):
            with mlflow.start_run(run_name=name) as run:
                ids[name] = run.info.run_id
                mlflow.log_metric("loss", 1.0, step=0)
        threads = [threading.Thread(target=train, args=(n,)) for n in ("ml-t1", "ml-t2")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for name in ("ml-t1", "ml-t2"):
            self.assertEqual(self.runs(name)[0]["status"], "done")
            self.assertIn("pikneo/energy_kwh", {m[1] for m in self.metrics(ids[name])})

    def test_a_run_started_by_logging_alone_is_closed_by_end_run(self):
        self.autolog()
        import mlflow
        mlflow.log_metric("loss", 1.0, step=0)
        rid = mlflow.active_run().info.run_id
        mlflow.end_run()
        self.assertIn("pikneo/energy_kwh", {m[1] for m in self.metrics(rid)})


class CoexistenceTests(AutologCase):
    def test_track_around_a_wandb_run_is_the_one_run(self):
        self.autolog()
        import wandb
        with pikneo.track("explicit") as mine:
            run = wandb.init(name="w-inner")
            wandb.log({"loss": 1, **mine.metrics()})
            wandb.finish()
            self.assertFalse(mine._s.closed)            # the track() block decides its end
        self.assertEqual(self.runs("w-inner"), [])
        (row,) = self.runs("explicit")
        self.assertEqual((row["id"], row["status"]), (mine.id, "done"))
        self.assertEqual(run.config["pikneo/run_id"], mine.id)
        self.assertEqual(sum(k.startswith("pikneo/energy") for k in run.calls[0][0]), 1)

    def test_an_unnamed_track_takes_the_trackers_name(self):
        self.autolog()
        import wandb
        with pikneo.track() as mine:
            with wandb.init(name="w-names"):
                pass
        self.assertEqual(self.runs("w-names")[0]["id"], mine.id)

    def test_track_inside_a_wandb_run_takes_it_over(self):
        self.autolog()
        import wandb
        run = wandb.init(name="w-outer", tags=["a"])
        auto_id = pikneo._AUTO_RUNS[id(run)].tr.id
        with pikneo.track("explicit-inner", tags=["b"]) as mine:
            wandb.log({"loss": 1})
        wandb.finish()
        self.assertEqual(mine.id, auto_id)
        (row,) = self.runs("explicit-inner")
        self.assertEqual((row["status"], row["tags"]), ("done", "a,b"))
        self.assertEqual(self.runs("w-outer"), [])
        self.assertEqual(run.summary["pikneo/final/run_id"], auto_id)

    def test_a_taken_over_run_is_not_closed_when_the_tracker_object_goes(self):
        self.autolog()
        import gc
        import wandb
        wandb.init(name="w-gc")
        mine = pikneo.track("kept").start()
        wandb.finish()
        gc.collect()
        self.assertFalse(mine._s.closed)
        self.assertEqual(self.stored(mine.id)["status"], "running")
        mine.stop()

    def test_wandb_and_mlflow_together_are_one_run(self):
        self.autolog()
        import mlflow
        import wandb
        with wandb.init(name="w-both"):
            with mlflow.start_run(run_name="ml-both") as ml:
                mlflow.log_metric("loss", 1.0, step=0)
                wandb.log({"loss": 1.0})
        self.assertEqual(len(self.runs("w-both")), 1)
        self.assertEqual(self.runs("ml-both"), [])
        from mlflow.tracking import fluent
        self.assertIn("pikneo/energy_kwh", {m[1] for m in fluent.METRICS
                                            if m[0] == ml.info.run_id})

    def callbacks(self):
        from test_integrations import fake_package, modules
        with modules(transformers=fake_package("transformers", "TrainerCallback"),
                     lightning=type(sys)("lightning"), lightning__pytorch=fake_package("lp")):
            return pikneo.hf_callback(), pikneo.lightning_callback("pl-cb")

    def test_a_callback_run_is_one_run_and_autolog_adds_nothing(self):
        import types
        hf, pl = self.callbacks()
        self.autolog()
        import wandb
        args = types.SimpleNamespace(run_name="hf-cb", output_dir="/o", report_to=["wandb"])
        state = types.SimpleNamespace(is_world_process_zero=True, global_step=1)
        # The Trainer's W&B callback calls wandb.init before user callbacks run.
        run = wandb.init(name="hf-wandb-name")
        hf.on_train_begin(args, state, None)
        hf.on_step_end(args, state, types.SimpleNamespace(should_log=True))
        wandb.log({"loss": 1.0})                        # the Trainer's own row
        hf.on_train_end(args, state, None)
        wandb.finish()
        self.assertEqual(sum("pikneo/energy_kwh" in d for d, _, _ in run.calls), 1)
        self.assertEqual([r["status"] for r in self.runs("hf-cb")], ["done"])
        self.assertEqual(self.runs("hf-wandb-name"), [])
        # Lightning: its callback first, then the logger's wandb.init.
        trainer = types.SimpleNamespace(is_global_zero=True, global_step=3, loggers=[])
        module = mock.Mock(spec=["log_dict"])
        pl.on_fit_start(trainer, module)
        run = wandb.init(name="pl-wandb-name")
        pl.on_train_batch_end(trainer, module, None, None, 0)
        wandb.log({"loss": 1.0})
        pl.on_fit_end(trainer, module)
        wandb.finish()
        self.assertEqual(run.calls, [({"loss": 1.0}, None, None)])
        self.assertEqual([r["status"] for r in self.runs("pl-cb")], ["done"])
        self.assertEqual(self.runs("pl-wandb-name"), [])
        self.assertEqual(run.config["pikneo/run_id"], self.runs("pl-cb")[0]["id"])


class HookTests(AutologCase):
    def test_idempotent_and_disable_restores_identity(self):
        import mlflow
        from mlflow.tracking import fluent
        import wandb
        C = mlflow.MlflowClient
        names = ("create_run", "set_terminated", "log_batch", "log_metric")
        before = (wandb.init, wandb.Run.log, wandb.Run._finish, *(C.__dict__[n] for n in names),
                  mlflow.start_run, fluent.end_run)
        self.autolog()
        self.autolog()
        self.assertEqual(len(pikneo._AUTO_UNDO), 7)
        self.assertIs(fluent.MlflowClient, C)
        self.assertIs(C.create_run._pikneo, before[3])
        self.assertIs(mlflow.start_run, before[7])          # the fluent layer is left alone
        run = wandb.init(name="w-disable")
        self.autolog(disable=True)
        after = (wandb.init, wandb.Run.log, wandb.Run._finish, *(C.__dict__[n] for n in names),
                 mlflow.start_run, fluent.end_run)
        self.assertTrue(all(a is b for a, b in zip(before, after)))
        self.assertIs(wandb.log.__func__, before[1])
        self.assertNotIn(pikneo._AutoFinder, sys.meta_path)
        self.assertEqual(self.runs("w-disable")[0]["status"], "done")
        wandb.log({"loss": 1})
        self.assertEqual(run.calls, [({"loss": 1}, None, None)])
        self.autolog(disable=True)                      # twice is fine too

    def test_reload_and_submodule_imports_are_hooked(self):
        self.autolog()
        import mlflow.tracking.fluent  # noqa: F401  (a submodule first)
        import mlflow
        self.assertTrue(hasattr(mlflow.MlflowClient.create_run, "_pikneo"))
        import wandb
        self.assertTrue(hasattr(wandb.init, "_pikneo"))
        importlib.reload(wandb)
        self.assertEqual(wandb.LOADS, sys._fake_wandb_loads)
        self.assertTrue(hasattr(wandb.init, "_pikneo"))
        with wandb.init(name="w-reloaded"):
            pass
        self.assertEqual(len(self.runs("w-reloaded")), 1)

    def test_a_failure_while_hooking_never_breaks_the_import(self):
        self.autolog()
        with mock.patch.object(pikneo, "_auto_wandb", side_effect=RuntimeError("nope")):
            seen = self.warned(lambda: __import__("wandb"))
        import wandb
        self.assertFalse(hasattr(wandb.init, "_pikneo"))
        self.assertEqual(len(seen), 1)
        self.assertIn("cannot hook wandb", str(seen[0].message))

    def test_an_unknown_tracker_version_is_one_warning(self):
        import wandb
        del wandb.Run._finish
        pikneo._AUTO.pop("warned", None)
        seen = self.warned(self.autolog)
        self.assertEqual(len(seen), 1)
        self.assertFalse(hasattr(wandb.init, "_pikneo"))

    def test_unknown_argument(self):
        with self.assertRaises(TypeError):
            pikneo.autolog(lable="x")

    def test_a_forked_child_is_inert(self):
        if not hasattr(os, "fork"):
            self.skipTest("no fork")
        self.autolog()
        import wandb
        run = wandb.init(name="w-fork")
        pid = os.fork()
        if pid == 0:                                     # a DataLoader worker, say
            try:
                run.log({"loss": 1})
                run.finish()
                os._exit(0 if run.calls[-1][0] == {"loss": 1} else 3)
            except BaseException:
                os._exit(4)
        _, code = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(code), 0)
        self.assertEqual(self.stored(pikneo._AUTO_RUNS[id(run)].tr.id)["status"], "running")
        wandb.finish()


class ImportTests(unittest.TestCase):
    def test_autolog_alone_imports_nothing(self):
        script = ("import sys; sys.path.insert(0, sys.argv[1]); before = set(sys.modules); "
                  "import pikneo; pikneo.autolog(url='http://127.0.0.1:9'); "
                  "new = {m.split('.')[0] for m in set(sys.modules) - before}; "
                  "print(sorted(new - set(sys.stdlib_module_names) - {'pikneo'}))")
        out = subprocess.run([sys.executable, "-W", "ignore", "-c", script, str(ROOT)],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual((out.stdout.strip(), out.stderr), ("[]", ""))


if __name__ == "__main__":
    warnings.simplefilter("default")
    unittest.main()
