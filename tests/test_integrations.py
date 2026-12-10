"""Experiment trackers and framework callbacks around pikneo.track().

Run from the repository root:  python3 -m unittest discover -s tests

No third-party package is needed or imported: W&B, MLflow and the framework
base classes are small fakes put into sys.modules, and the runs go to the demo
server in this process, as in test_track.ApiTests.
"""
import math
import os
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import warnings
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pikneo  # noqa: E402
from pikneo import Handler, build_demo  # noqa: E402
from test_track import setUpModule, tearDownModule  # noqa: E402,F401  (the daemon's log lines)


class Summary(dict):
    def __init__(self, fail=False):
        super().__init__()
        self.fail = fail

    def update(self, data):
        if self.fail:
            raise ValueError("tracker broke")
        super().update(data)


class FakeWandbRun:
    def __init__(self, url="https://wandb.example/team/proj/runs/abc", offline=False,
                 disabled=False, finished=False, fail=False):
        self._url, self.offline, self.disabled, self._is_finished = url, offline, disabled, finished
        self.summary, self.logged, self.url_reads = Summary(fail), [], 0

    @property
    def url(self):
        self.url_reads += 1         # the real one prints a warning when offline
        return self._url

    def log(self, data, step=None, commit=None):
        self.logged.append((dict(data), step, commit))


class FakeActive:
    def __init__(self, run_id="r1", experiment_id="7"):
        self.info = types.SimpleNamespace(run_id=run_id, experiment_id=experiment_id)


def fake_mlflow(uri="file:/tmp/mlruns", active=None):
    ml = types.ModuleType("mlflow")
    ml.active = active
    ml.metrics, ml.tags = [], []
    ml.active_run = lambda: ml.active
    ml.get_tracking_uri = lambda: uri

    def log_metrics(metrics, step=None, run_id=None):
        ml.metrics.append((dict(metrics), step, run_id))
    ml.log_metrics = log_metrics
    ml.MlflowClient = lambda: types.SimpleNamespace(
        set_tag=lambda rid, key, value: ml.tags.append((rid, key, value)))
    return ml


def modules(**mods):
    """Put fakes into sys.modules for one test (None makes an import fail)."""
    return mock.patch.dict(sys.modules, {k.replace("__", "."): v for k, v in mods.items()})


class ServerCase(unittest.TestCase):
    STATE = ("monitor", "store", "cfg", "cfg_path", "keys", "trusted_proxies", "throttle", "tls",
             "peers")

    @classmethod
    def setUpClass(cls):
        cls.saved = {k: getattr(Handler, k, None) for k in cls.STATE}
        cls.tmp = tempfile.TemporaryDirectory()
        cls.monitor = build_demo(Path(cls.tmp.name))
        Handler.throttle = None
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
        Handler.keys, Handler.trusted_proxies = [], []
        self.monitor.sample_once()
        env = mock.patch.dict(os.environ, {"PIKNEO_URL": self.base})
        env.start()
        self.addCleanup(env.stop)

    def stored(self, rid):
        return self.monitor.store.query("SELECT * FROM runs WHERE id=?", (rid,))[0]

    def warned(self, fn):
        """Run fn, returning the pikneo warnings it raised."""
        with warnings.catch_warnings(record=True) as seen:
            warnings.simplefilter("always")
            fn()
        return [w for w in seen if "pikneo" in str(w.message)]


class TrackerTests(ServerCase):
    def test_a_wandb_run_already_going_gives_the_link_and_gets_the_summary(self):
        wb = FakeWandbRun()
        with modules(wandb=types.SimpleNamespace(run=wb)):
            with pikneo.track("x") as run:
                self.monitor.sample_once()
        self.assertEqual(self.stored(run.id)["link"], wb._url)
        self.assertEqual(wb.summary["pikneo/final/run_id"], run.id)
        self.assertAlmostEqual(wb.summary["pikneo/final/energy_kwh"], run.kwh)
        self.assertEqual(wb.logged, [])                 # nothing in the history: no step taken
        self.assertIsNone(run.error)

    def test_a_tracker_run_begun_later_is_linked_on_a_refresh_once(self):
        fake = types.SimpleNamespace(run=None)
        with modules(wandb=fake):
            run = pikneo.TrackedRun("late", min_interval=0).start()
            self.assertIsNone(self.stored(run.id)["link"])
            fake.run = FakeWandbRun(url="https://wandb.example/r/1")
            run.metrics()                               # the refresh that notices it
            fake.run._url = "https://wandb.example/r/2"
            run.metrics()
            run.stop()                                  # sends what is pending before stopping
        self.assertEqual(self.stored(run.id)["link"], "https://wandb.example/r/1")
        self.assertEqual(self.stored(run.id)["status"], "done")

    def test_an_update_just_before_stop_is_sent(self):
        for _ in range(5):              # the background thread may or may not get there first
            run = pikneo.track("before").start()
            run.update(label="after", link="https://example.com/x")
            run.stop()
            self.assertEqual((self.stored(run.id)["label"], self.stored(run.id)["link"]),
                             ("after", "https://example.com/x"))

    def test_a_link_given_is_kept(self):
        with modules(wandb=types.SimpleNamespace(run=FakeWandbRun())):
            with pikneo.track("x", link="https://example.com/mine") as run:
                pass
        self.assertEqual(self.stored(run.id)["link"], "https://example.com/mine")

    def test_offline_disabled_and_finished_runs_are_quiet(self):
        offline = FakeWandbRun(offline=True)
        with modules(wandb=types.SimpleNamespace(run=offline)):
            seen = self.warned(lambda: pikneo.track("x").start().stop())
        self.assertEqual((seen, offline.url_reads), ([], 0))
        self.assertIn("pikneo/final/run_id", offline.summary)     # offline still has a summary
        for state in ({"disabled": True}, {"finished": True}):
            wb = FakeWandbRun(**state)
            with self.subTest(**state), modules(wandb=types.SimpleNamespace(run=wb)):
                holder = []
                seen = self.warned(lambda: holder.append(pikneo.track("x").start().stop()))
                self.assertEqual((seen, dict(wb.summary), wb.url_reads), ([], {}, 0))
                self.assertIsNone(holder[0].error)
                self.assertIsNone(self.stored(holder[0].id)["link"])

    def test_mlflow_link_only_for_an_http_server_and_never_its_credentials(self):
        ml = fake_mlflow("https://user:secret@mlflow.example:5000/base/", FakeActive("abc", "3"))
        with modules(mlflow=ml):
            with pikneo.track("x") as run:
                ml.active = None            # the training code ended its run before this one
        self.assertEqual(self.stored(run.id)["link"],
                         "https://mlflow.example:5000/base/#/experiments/3/runs/abc")
        (metrics, step, rid), = ml.metrics
        self.assertEqual((step, rid), (None, "abc"))
        self.assertIn("pikneo/final/energy_kwh", metrics)
        self.assertNotIn("pikneo/final/run_id", metrics)
        self.assertEqual(ml.tags, [("abc", "pikneo.run_id", str(run.id))])
        file_store = fake_mlflow("file:///tmp/mlruns", FakeActive())
        with modules(mlflow=file_store):
            with pikneo.track("y") as run:
                pass
        self.assertIsNone(self.stored(run.id)["link"])
        self.assertEqual(len(file_store.metrics), 1)

    def test_report_false_leaves_trackers_alone(self):
        wb, ml = FakeWandbRun(), fake_mlflow("http://m.example", FakeActive())
        with modules(wandb=types.SimpleNamespace(run=wb), mlflow=ml):
            with pikneo.track("x", report=False) as run:
                pass
        self.assertIsNone(self.stored(run.id)["link"])
        self.assertEqual((dict(wb.summary), ml.metrics, ml.tags, wb.url_reads), ({}, [], [], 0))

    def test_a_tracker_that_raises_is_kept_and_warned_once(self):
        wb = FakeWandbRun(fail=True)
        ml = fake_mlflow("file:/x", FakeActive())
        ml.log_metrics = mock.Mock(side_effect=RuntimeError("down"))
        holder = []
        with modules(wandb=types.SimpleNamespace(run=wb), mlflow=ml):
            seen = self.warned(lambda: holder.append(pikneo.track("x").start().stop()))
        self.assertEqual(len(seen), 1)
        self.assertIn("W&B", str(seen[0].message))
        self.assertEqual(holder[0].error, "MLflow: RuntimeError")
        self.assertEqual(self.stored(holder[0].id)["status"], "done")

    def test_a_tracker_lookup_that_raises_is_swallowed(self):
        broken = types.SimpleNamespace(run=types.SimpleNamespace())   # no .offline: AttributeError
        holder = []
        with modules(wandb=broken):
            seen = self.warned(lambda: holder.append(pikneo.track("x").start().stop()))
        self.assertEqual(len(seen), 1)
        self.assertEqual(self.stored(holder[0].id)["status"], "done")

    def test_nothing_reported_when_the_daemon_is_unreachable(self):
        wb, ml = FakeWandbRun(), fake_mlflow("file:/x", FakeActive())
        with modules(wandb=types.SimpleNamespace(run=wb), mlflow=ml):
            pikneo.track("x", url="http://127.0.0.1:9").start().stop()
        self.assertEqual((dict(wb.summary), ml.metrics), ({}, []))


class LogToTests(ServerCase):
    def test_a_writer_and_a_callable(self):
        writer = mock.Mock(spec=["add_scalar"])
        calls = []
        with pikneo.track("x") as run:
            logged = run.log_to(writer, 5)
            self.assertTrue(logged)
            self.assertEqual(sorted(c.args for c in writer.add_scalar.call_args_list),
                             sorted((k, v, 5) for k, v in logged.items()))
            self.assertEqual(run.log_to(lambda m, step: calls.append((m, step)), 6).keys(),
                             logged.keys())
        self.assertEqual(calls[0][1], 6)

    def test_a_writer_that_raises_is_swallowed(self):
        writer = mock.Mock(spec=["add_scalar"])
        writer.add_scalar.side_effect = OSError("disk full")
        with pikneo.track("x") as run:
            seen = self.warned(lambda: run.log_to(writer, 1))
            self.assertEqual(len(seen), 1)
            self.assertIn("OSError", run.error)

    def test_an_unmeasured_run_logs_nothing(self):
        writer = mock.Mock(spec=["add_scalar"])
        run = pikneo.track("x", url="http://127.0.0.1:9").start()
        self.assertEqual(run.log_to(writer, 1), {})
        writer.add_scalar.assert_not_called()
        run.stop()


class Base:
    """A framework's callback base class: does nothing."""


def fake_package(name, attr="Callback"):
    return types.SimpleNamespace(**{attr: type(attr, (Base,), {})})


class CallbackTests(ServerCase):
    def runs(self, label):
        return [dict(r) for r in self.monitor.store.query(
            "SELECT id, status FROM runs WHERE label=? ORDER BY id", (label,))]

    # -- Hugging Face ---------------------------------------------------------
    def hf(self, **kw):
        with modules(transformers=fake_package("transformers", "TrainerCallback")):
            return pikneo.hf_callback(**kw)

    def hf_args(self, report_to=(), run_name=None):
        return types.SimpleNamespace(run_name=run_name, output_dir="/out/bert-small",
                                     report_to=list(report_to))

    def test_hf_lifecycle_and_live_figures_to_its_trackers(self):
        cb = self.hf()
        state = types.SimpleNamespace(is_world_process_zero=True, global_step=40)
        args = self.hf_args(["wandb", "mlflow", "tensorboard"])
        wb, ml = FakeWandbRun(), fake_mlflow("file:/x", FakeActive("m1"))
        with modules(wandb=types.SimpleNamespace(run=wb), mlflow=ml):
            cb.on_train_begin(args, state, None)
            run = cb.run
            cb.on_step_end(args, state, types.SimpleNamespace(should_log=False))
            self.assertEqual((wb.logged, ml.metrics), ([], []))
            cb.on_step_end(args, state, types.SimpleNamespace(should_log=True))
            (data, step, commit), = wb.logged
            self.assertEqual((step, commit), (None, False))   # joins the Trainer's own row
            self.assertIn("pikneo/energy_kwh", data)
            self.assertEqual(ml.metrics[0][1:], (40, None))
            cb.on_train_end(args, state, None)
        self.assertIsNone(cb.run)
        self.assertEqual(self.runs("bert-small"), [{"id": run.id, "status": "done"}])
        self.assertIn("pikneo/final/energy_kwh", wb.summary)

    def test_hf_targets_not_in_report_to_are_left_alone(self):
        cb = self.hf(label="hf-solo")
        state = types.SimpleNamespace(is_world_process_zero=True, global_step=1)
        wb = FakeWandbRun()
        with modules(wandb=types.SimpleNamespace(run=wb)):
            cb.on_train_begin(self.hf_args(), state, None)
            cb.on_step_end(self.hf_args(), state, types.SimpleNamespace(should_log=True))
            cb.on_train_end(self.hf_args(), state, None)
        self.assertEqual(wb.logged, [])

    def test_hf_label_twice_used_unfinished_and_other_ranks(self):
        cb = self.hf()
        main = types.SimpleNamespace(is_world_process_zero=True, global_step=0)
        cb.on_train_begin(self.hf_args(run_name="named"), main, None)
        cb.on_train_begin(self.hf_args(run_name="named"), main, None)   # the first never ended
        cb.on_train_end(self.hf_args(), main, None)
        self.assertEqual([r["status"] for r in self.runs("named")], ["failed", "done"])
        other = self.hf()
        rank1 = types.SimpleNamespace(is_world_process_zero=False, global_step=0)
        other.on_train_begin(self.hf_args(run_name="rank1"), rank1, None)
        other.on_step_end(self.hf_args(["wandb"]), rank1, types.SimpleNamespace(should_log=True))
        other.on_train_end(self.hf_args(), rank1, None)
        self.assertEqual(self.runs("rank1"), [])

    # -- Lightning ------------------------------------------------------------
    def lightning(self, **kw):
        with modules(lightning=types.SimpleNamespace(), lightning__pytorch=fake_package("lp")):
            return pikneo.lightning_callback(**kw)

    def trainer(self, zero=True):
        logger = mock.Mock(spec=["log_metrics"])
        return types.SimpleNamespace(is_global_zero=zero, global_step=120, loggers=[logger])

    def test_lightning_lifecycle(self):
        cb = self.lightning(label="pl")
        trainer, module = self.trainer(), mock.Mock(spec=["log_dict"])
        cb.on_fit_start(trainer, module)
        cb.on_train_batch_end(trainer, module, None, None, 0)
        (data,), kwargs = module.log_dict.call_args
        self.assertIn("pikneo/energy_kwh", data)
        self.assertEqual(kwargs, {"on_step": True, "on_epoch": False, "rank_zero_only": True})
        cb.on_fit_end(trainer, module)
        (summary,), kwargs = trainer.loggers[0].log_metrics.call_args
        self.assertEqual((kwargs, summary["pikneo/run_id"]), ({"step": 120}, self.runs("pl")[0]["id"]))
        cb.on_fit_start(trainer, module)                # the same callback, a second fit
        cb.on_exception(trainer, module, KeyboardInterrupt())
        self.assertEqual([r["status"] for r in self.runs("pl")], ["done", "failed"])

    def test_lightning_other_ranks_are_inert_and_a_failing_logger_is_swallowed(self):
        cb = self.lightning(label="pl-rank1")
        trainer, module = self.trainer(zero=False), mock.Mock(spec=["log_dict"])
        cb.on_fit_start(trainer, module)
        cb.on_train_batch_end(trainer, module, None, None, 0)
        cb.on_fit_end(trainer, module)
        module.log_dict.assert_not_called()
        trainer.loggers[0].log_metrics.assert_not_called()
        self.assertEqual(self.runs("pl-rank1"), [])
        cb = self.lightning(label="pl-bad")
        trainer = self.trainer()
        trainer.loggers[0].log_metrics.side_effect = ValueError("nope")
        module.log_dict.side_effect = ValueError("nope")
        cb.on_fit_start(trainer, module)
        seen = self.warned(lambda: (cb.on_train_batch_end(trainer, module, None, None, 0),
                                    cb.on_fit_end(trainer, module)))
        self.assertEqual(len(seen), 1)
        self.assertEqual([r["status"] for r in self.runs("pl-bad")], ["done"])

    def test_lightning_uses_the_package_already_imported(self):
        old = fake_package("pytorch_lightning")
        with modules(pytorch_lightning=old, lightning=None, lightning__pytorch=None):
            self.assertIsInstance(pikneo.lightning_callback(), old.Callback)

    # -- Keras ----------------------------------------------------------------
    def test_keras_lifecycle_and_a_full_first_epoch_without_nan(self):
        keras = types.SimpleNamespace(callbacks=fake_package("keras.callbacks"))
        with modules(keras=keras, keras__callbacks=keras.callbacks):
            cb = pikneo.keras_callback("keras-x")
        cb.on_train_begin()
        logs = {"loss": 0.5}
        cb.on_epoch_end(0, logs)        # at once: the reading fetched at the start is there
        self.assertIn("pikneo/power_w", logs)       # which the opening answer alone lacks
        self.assertNotIn("pikneo/co2_kg", logs)     # the demo has no CO2 figure: left out
        self.assertFalse([k for k, v in logs.items() if math.isnan(v)])
        cb.on_train_end()
        cb.on_train_begin()
        cb.on_train_end()
        self.assertEqual([r["status"] for r in self.runs("keras-x")], ["done", "done"])
        with modules(keras=keras, keras__callbacks=keras.callbacks), \
                mock.patch.dict(os.environ, {"PIKNEO_URL": "http://127.0.0.1:9"}):
            cb = pikneo.keras_callback("keras-down")
            cb.on_train_begin()
        logs = {"loss": 0.5}
        cb.on_epoch_end(0, logs)
        cb.on_train_end()
        self.assertEqual(logs, {"loss": 0.5})           # unmeasured: no names at all

    def test_hf_tensorboard_writes_beside_the_trainers_directory(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        runs = Path(tmp.name, "runs")
        for name, pid in (("Dec10_10-00-00_h", 1), ("Dec11_10-00-00_h", os.getpid())):
            (runs / name).mkdir(parents=True)          # another process's run, then ours
            (runs / name / f"events.out.tfevents.1.h.{pid}.0").touch()
        writers = []

        class Writer:
            def __init__(self, log_dir):
                self.dir, self.scalars, self.closed = log_dir, [], False
                writers.append(self)

            def add_scalar(self, key, value, step):
                self.scalars.append((key, value, step))

            def flush(self):
                pass

            def close(self):
                self.closed = True
        tb = types.SimpleNamespace(SummaryWriter=Writer)
        env = {k: v for k, v in os.environ.items() if k != "TENSORBOARD_LOGGING_DIR"}
        with modules(torch=types.SimpleNamespace(), torch__utils=types.SimpleNamespace(),
                     torch__utils__tensorboard=tb), mock.patch.dict(os.environ, env, clear=True):
            cb = self.hf(label="hf-tb")
            args = types.SimpleNamespace(run_name=None, output_dir=tmp.name,
                                         report_to="tensorboard")      # the string form too
            state = types.SimpleNamespace(is_world_process_zero=True, global_step=40)
            cb.on_train_begin(args, state, None)
            cb.on_step_end(args, state, types.SimpleNamespace(should_log=True))
            state.global_step = 50
            cb.on_train_end(args, state, None)
        (w,) = writers
        self.assertEqual(w.dir, str(runs / "Dec11_10-00-00_h" / "pikneo"))
        live = {k: step for k, _, step in w.scalars if not k.startswith("pikneo/final/")}
        final = {k: step for k, _, step in w.scalars if k.startswith("pikneo/final/")}
        self.assertEqual((live["pikneo/energy_kwh"], final["pikneo/final/energy_kwh"]), (40, 50))
        self.assertTrue(w.closed)
        with modules(torch=types.SimpleNamespace(), torch__utils=types.SimpleNamespace(),
                     torch__utils__tensorboard=tb), \
                mock.patch.dict(os.environ, {"TENSORBOARD_LOGGING_DIR": "/tb/fixed"}):
            self.assertEqual(pikneo._hf_tensorboard_dir(args), "/tb/fixed")

    # -- missing frameworks ----------------------------------------------------
    def test_a_missing_framework_is_a_clear_import_error(self):
        for factory, mods, package in (
                (pikneo.hf_callback, {"transformers": None}, "transformers"),
                (pikneo.lightning_callback, {"lightning": None, "lightning__pytorch": None,
                                             "pytorch_lightning": None}, "lightning"),
                (pikneo.keras_callback, {"keras": None, "keras__callbacks": None}, "keras")):
            with self.subTest(package=package), modules(**mods):
                with self.assertRaisesRegex(ImportError, f"needs the {package} package"):
                    factory()


class ExitTests(ServerCase):
    """How a run still open at the end of the program is closed."""

    def ends(self, body):
        script = ("import sys; sys.path.insert(0, sys.argv[1]); import pikneo\n"
                  "run = pikneo.track('exit', url=sys.argv[2])\n" + body)
        out = subprocess.run([sys.executable, "-W", "ignore", "-c", script, str(ROOT), self.base],
                             capture_output=True, text=True, timeout=30)
        rid = self.monitor.store.query("SELECT MAX(id) id FROM runs WHERE label='exit'")[0]["id"]
        return self.stored(rid)["status"], out.returncode

    def test_a_crash_is_failed_and_a_normal_end_done(self):
        for body, want in (("run.start()\nraise RuntimeError('boom')", ("failed", 1)),
                           ("run.start()\nraise KeyboardInterrupt", ("failed", -2)),   # dies of SIGINT
                           ("run.start()", ("done", 0)),
                           ("run.start()\nsys.exit(3)", ("done", 3)),   # no trace of the code
                           ("with run:\n    sys.exit(0)", ("done", 0)),
                           ("with run:\n    sys.exit(2)", ("failed", 2)),
                           ("with run:\n    raise SystemExit('bad')", ("failed", 1))):
            with self.subTest(body=body):
                self.assertEqual(self.ends(body), want)


class SummaryLineTests(unittest.TestCase):
    def line(self, symbol, **run):
        r = pikneo.TrackedRun("x")
        s = r._s = pikneo._TrackSession("x", "http://h", None, 1.0, {}, 10.0)
        s.apply({"run": {"seconds": 8.0, **run}, "symbol": symbol})
        return str(r)

    def test_no_exponents_and_the_symbol_as_written_elsewhere(self):
        self.assertEqual(self.line("EUR", kwh=0.0000176, cost=0.0000641),
                         "x: 8 s, 0.000018 kWh, EUR 0.000064")
        self.assertEqual(self.line("€", kwh=0.41, cost=0.12, co2_kg=0.0),
                         "x: 8 s, 0.410 kWh, €0.120, 0.000 kg CO2")
        for v, text in ((0.000288, "0.00029"), (0.0000288, "0.000029"), (0.0, "0.000"),
                        (0.41, "0.410"), (12.3456, "12.346")):    # as pik.small, test_pik
            self.assertEqual(pikneo._track_small(v), text)


class ImportTests(unittest.TestCase):
    def test_no_third_party_module_is_imported(self):
        script = ("import sys; sys.path.insert(0, sys.argv[1]); before = set(sys.modules); "
                  "import pikneo; r = pikneo.track('x', url='http://127.0.0.1:9').start(); "
                  "r.metrics(); r.log_to(lambda m, s: None, 0); r.stop(); "
                  "new = {m.split('.')[0] for m in set(sys.modules) - before}; "
                  "print(sorted(new - set(sys.stdlib_module_names) - {'pikneo'}))")
        out = subprocess.run([sys.executable, "-W", "ignore", "-c", script, str(ROOT)],
                             capture_output=True, text=True, timeout=30)
        self.assertEqual((out.stdout.strip(), out.stderr), ("[]", ""))


if __name__ == "__main__":
    unittest.main()
