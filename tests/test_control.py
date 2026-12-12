"""Emergency controls: stopping a process, powering off, and the guard.

Run from the repository root:  python3 -m unittest discover -s tests

Nothing here can power anything off: every power-off runner is a fake, and
every configured command names a file that does not exist. The stop tests
signal only child processes this test starts (sleep, a process that ignores
SIGTERM, a busy loop); they need Linux /proc and are skipped elsewhere.
"""
import contextlib
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pikneo  # noqa: E402
from pikneo import (DEMO_START, Control, Guard, Handler, build_demo, build_policies,  # noqa: E402
                    can_power_off, hash_token, health, parse_settings_body,
                    parse_trusted_proxies, proc_start, totals)

LINUX = Path("/proc/self/stat").exists()
NO_POWER = "/nonexistent/pikneo-test/systemctl poweroff"   # cannot power anything off
linux_only = unittest.skipUnless(LINUX, "needs Linux /proc")


class FakeNotifier:
    host, ntfy, webhook = "box", "", ""

    def __init__(self):
        self.sent = []

    def push(self, kind, title, body, priority, tags):
        self.sent.append((kind, body, priority))


def fake_monitor(stop=True, command="", demo=False, procs=()):
    notifier = FakeNotifier()
    return types.SimpleNamespace(
        cfg={"control": {"stop_processes": stop, "poweroff_command": command},
             "activity": {"record_commands": True}},
        latest={"gpu": {"procs": list(procs)}}, demo=demo, system={"host": "box"},
        guard=types.SimpleNamespace(notifier=notifier), notifier=notifier)


def child(*argv):
    return subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def ignoring_term():
    p = child(sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, "
              "signal.SIG_IGN); print('ready', flush=True); time.sleep(60)")
    p.stdout.readline()            # the handler is in place
    return p


def wait_gone(p, seconds=5.0):
    try:
        return p.wait(seconds)
    except subprocess.TimeoutExpired:
        return None


class Quiet:
    """Collects what the daemon writes to the journal (stderr)."""

    def __enter__(self):
        self.buf = io.StringIO()
        self._cm = contextlib.redirect_stderr(self.buf)
        self._cm.__enter__()
        return self

    def __exit__(self, *exc):
        self._cm.__exit__(*exc)

    @property
    def text(self):
        return self.buf.getvalue()


@linux_only
class StopTests(unittest.TestCase):
    def setUp(self):
        self.procs = []
        self.addCleanup(self.reap)

    def reap(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
            if p.stdout:
                p.stdout.close()

    def spawn(self, p):
        self.procs.append(p)
        deadline = time.time() + 5
        while proc_start(p.pid) is None and time.time() < deadline:
            time.sleep(0.01)
        return p, proc_start(p.pid)

    def test_disabled_refuses_and_leaves_it_running(self):
        p, start = self.spawn(child("sleep", "60"))
        code, body = Control(fake_monitor(stop=False)).stop(p.pid, start, False, "k")
        self.assertEqual(code, 409)
        self.assertIn("control.stop_processes", body["error"])
        self.assertIsNone(p.poll())

    def test_wrong_or_missing_token_is_refused(self):
        p, start = self.spawn(child("sleep", "60"))
        c = Control(fake_monitor())
        for token in (start + 1, None, "x", True):      # +1 stands for a reused pid
            code, body = c.stop(p.pid, token, False, "k")
            self.assertEqual(code, 409, token)
            self.assertEqual(body["error"], "that process has ended or its number was reused")
        self.assertIsNone(p.poll())
        self.assertEqual(c.stop(999_999_999, start, False, "k")[0], 409)

    def test_term_stops_it_with_a_journal_line_and_a_push(self):
        p, start = self.spawn(child("sleep", "60"))
        m = fake_monitor()
        with Quiet() as q:
            code, body = Control(m).stop(p.pid, start, False, "phone", "100.64.0.2")
        self.assertEqual((code, body), (200, {"pid": p.pid, "signal": "TERM", "gone": True}))
        self.assertEqual(wait_gone(p), -15)
        self.assertIn(f"pikneo: stopped sleep (pid {p.pid}, SIGTERM) at the request of phone "
                      "from 100.64.0.2", q.text)
        self.assertEqual(m.notifier.sent[0][:2],
                         ("control", f"Stopped sleep (pid {p.pid}) at the request of phone."))

    def test_a_process_ignoring_term_is_killed_after_the_grace(self):
        p, start = self.spawn(ignoring_term())
        with mock.patch.object(pikneo, "GRACE_S", 0.3), mock.patch.object(pikneo, "STOP_WAIT_S", 0.1), \
                Quiet() as q:
            code, body = Control(fake_monitor()).stop(p.pid, start, False, "k")
            self.assertEqual((code, body["signal"], body["gone"]), (200, "TERM", False))
            self.assertEqual(wait_gone(p), -9)
            time.sleep(0.05)
        self.assertIn("sent SIGKILL", q.text)

    def test_force_kills_at_once(self):
        p, start = self.spawn(ignoring_term())
        with Quiet():
            code, body = Control(fake_monitor()).stop(p.pid, start, True, "k")
        self.assertEqual((code, body["signal"], body["gone"]), (200, "KILL", True))
        self.assertEqual(wait_gone(p), -9)

    def test_ownership_and_lineage_are_refused(self):
        c = Control(fake_monitor())
        for pid, why in ((1, "itself or a process it runs under"),
                         (os.getpid(), "itself or a process it runs under"),
                         (os.getppid(), "itself or a process it runs under")):
            code, body = c.stop(pid, proc_start(pid), False, "k")
            self.assertEqual((code, body["error"].split("Pikneo ")[-1]), (403, why), pid)
        if proc_start(2) is not None and os.geteuid() != 0:     # kthreadd: root's
            self.assertEqual(c.stop(2, proc_start(2), False, "k"),
                             (403, {"error": "it belongs to another user"}))

    def test_a_root_daemon_stops_nothing(self):
        p, start = self.spawn(child("sleep", "60"))
        with mock.patch.object(pikneo.os, "geteuid", return_value=0):
            code, body = Control(fake_monitor()).stop(p.pid, start, False, "k")
        self.assertEqual(code, 403)
        self.assertIn("root", body["error"])
        self.assertIsNone(p.poll())

    def test_the_list_has_gpu_processes_and_the_busiest(self):
        gpu, gstart = self.spawn(child("sleep", "60"))
        busy, bstart = self.spawn(child(sys.executable, "-c", "while True: pass"))
        m = fake_monitor(procs=[{"pid": str(gpu.pid), "name": "train", "mem_mib": 900.0,
                                 "user": "u", "cmd": "sleep 60"}])
        rows = {r["pid"]: r for r in Control(m).processes(0.3)}
        g, b = rows[gpu.pid], rows[busy.pid]
        self.assertEqual((g["on_gpu"], g["gpu_mem_mib"], g["start"], g["stoppable"], g["why_not"]),
                         (True, 900.0, gstart, True, None))
        self.assertEqual((b["on_gpu"], b["start"], b["stoppable"]), (False, bstart, True))
        self.assertGreater(b["cpu_pct"], 30)
        self.assertEqual(set(g), {"pid", "start", "user", "name", "cmd", "on_gpu", "gpu_mem_mib",
                                  "cpu_pct", "stoppable", "why_not"})
        off = {r["pid"]: r for r in Control(fake_monitor(stop=False, procs=m.latest["gpu"]["procs"]))
               .processes(0.05)}
        self.assertEqual((off[gpu.pid]["stoppable"], off[gpu.pid]["why_not"]),
                         (False, "stopping processes is turned off (control.stop_processes)"))


class PowerOffTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(pikneo, "POWEROFF_DELAY_S", 0.0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def control(self, command=NO_POWER, demo=False, fail=False, gate=None):
        m = fake_monitor(command=command, demo=demo)
        ran = []

        def runner(cmd):
            if gate is not None:
                gate.wait(5)
            ran.append(cmd)
            if fail:
                raise RuntimeError("Access denied")
        return Control(m, runner=runner), m, ran

    def settle(self, c):
        deadline = time.time() + 5
        while c.pending and time.time() < deadline:
            time.sleep(0.01)

    def test_not_configured(self):
        c, _, ran = self.control(command="")
        self.assertEqual(c.power_off("k")[0], 409)
        self.assertEqual(ran, [])

    def test_runs_the_command_once_even_when_asked_again(self):
        gate = threading.Event()
        c, m, ran = self.control(gate=gate)
        with Quiet() as q:
            first = c.power_off("phone", "100.64.0.2")
            again = c.power_off("laptop")
            gate.set()
            self.settle(c)
        self.assertEqual(first, (202, {"powering_off": True, "in_s": 0.0}))
        self.assertEqual(again, first)
        self.assertEqual(ran, [NO_POWER])
        self.assertIn("box powering off at the request of phone from 100.64.0.2", q.text)
        self.assertEqual([s[1] for s in m.notifier.sent],
                         ["box powering off at the request of phone."])

    def test_failure_is_pushed_and_a_retry_runs_again(self):
        c, m, ran = self.control(fail=True)
        with Quiet() as q:
            c.power_off("k")
            self.settle(c)
        self.assertIn("power off failed", q.text)
        self.assertEqual(m.notifier.sent[-1][1], "power off failed: Access denied")
        with Quiet():
            c.power_off("k")
            self.settle(c)
        self.assertEqual(len(ran), 2)

    def test_demo_runs_nothing(self):
        c, m, ran = self.control(demo=True)
        self.assertEqual(c.power_off("k"), (202, {"powering_off": True, "in_s": 0.0, "demo": True}))
        time.sleep(0.05)
        self.assertEqual((ran, m.notifier.sent), ([], []))


class ReadyTests(unittest.TestCase):
    def test_parsing(self):
        def run_with(out=None, exc=None):
            def run(argv, **kw):
                self.assertEqual(argv[-1], "CanPowerOff")     # the query, never PowerOff
                if exc:
                    raise exc
                return types.SimpleNamespace(stdout=out)
            return run
        for out, want in (('s "yes"\n', "yes"), ('s "challenge"\n', "challenge"),
                          ('s "no"\n', "no"), ('s "na"\n', "no"), ("garbage", "unknown"),
                          ("", "unknown")):
            self.assertEqual(can_power_off(run_with(out)), want, out)
        for exc in (subprocess.TimeoutExpired("busctl", 3), FileNotFoundError("busctl")):
            self.assertEqual(can_power_off(run_with(exc=exc)), "unknown")

    def test_asked_only_for_a_logind_command_and_cached(self):
        asked = []
        c = Control(fake_monitor(command=NO_POWER), ask=lambda: asked.append(1) or "challenge")
        self.assertEqual((c.poweroff_ready(), c.poweroff_ready()), ("challenge", "challenge"))
        self.assertEqual(len(asked), 1)
        for command in ("", "/nonexistent/halt -p", "/nonexistent/systemctl suspend"):
            c = Control(fake_monitor(command=command), ask=lambda: asked.append(1) or "yes")
            self.assertEqual(c.poweroff_ready(), "unknown")
        demo = Control(fake_monitor(command=NO_POWER, demo=True), ask=lambda: asked.append(1))
        self.assertEqual(demo.poweroff_ready(), "unknown")
        self.assertEqual(len(asked), 1)


# ---- the guard, with a fake clock and a fake Control ------------------------

class FakeControl:
    def __init__(self, procs=(), demo=False):
        self.monitor = types.SimpleNamespace(demo=demo)
        self.procs = list(procs)
        self.stopped, self.powered = [], []

    def processes(self, window=0.5):
        return self.procs

    def stop(self, pid, start, force, who, where=None, name=None):
        self.stopped.append((pid, start, force, who))
        return 200, {"pid": pid, "signal": "TERM", "gone": True}

    def power_off(self, who, where=None):
        self.powered.append(who)
        return 202, {"powering_off": True, "in_s": 4.0}


def proc(pid, mem=None, cpu=1.0, start=100, stoppable=True):
    return {"pid": pid, "start": start, "name": f"p{pid}", "on_gpu": mem is not None,
            "gpu_mem_mib": mem, "cpu_pct": cpu, "stoppable": stoppable,
            "why_not": None if stoppable else "no"}


def guard(action="notify", after=0.5, stop=True, command=NO_POWER, **limits):
    cfg = {"guard": {"gpu_temp_c": 0, "cpu_temp_c": 0, "power_w": 0, "after_min": after,
                     "action": action, **limits},
           "control": {"stop_processes": stop, "poweroff_command": command}}
    return Guard(cfg, FakeNotifier())


def feed(g, control, start, seconds, step=2.0, **readings):
    t = start
    while t < start + seconds:
        g.observe(t, {"gpu_temp_c": None, "cpu_temp_c": None, "power_w": None, **readings}, control)
        t += step
    return t


class GuardTests(unittest.TestCase):
    def test_validation(self):
        for kw, msg in (({"after": 0.4}, "guard.after_min must be at least 0.5"),
                        ({"after": math.nan}, "guard.after_min must be at least 0.5"),
                        ({"action": "reboot"}, "guard.action must be one of"),
                        ({"action": "stop", "stop": False}, "needs control.stop_processes"),
                        ({"action": "poweroff", "command": ""}, "needs control.poweroff_command"),
                        ({"command": "'unclosed"}, "control.poweroff_command"),
                        ({"gpu_temp_c": -1}, "guard limits must be 0 (off) or more"),
                        ({"stop": "yes"}, "control.stop_processes must be true or false")):
            with self.subTest(kw=kw), self.assertRaises(ValueError) as cm:
                guard(**kw)
            self.assertIn(msg, str(cm.exception))
        guard(action="poweroff", stop=False)      # power off alone does not need stopping

    def test_notify_warns_once_then_hourly(self):
        g, c = guard(gpu_temp_c=88), FakeControl([proc(11, mem=900)])
        t = feed(g, c, 0, 28, gpu_temp_c=95)
        self.assertEqual(g.notifier.sent, [])
        self.assertEqual(g.state(t)["state"], "ok")
        self.assertAlmostEqual(g.state(t)["next_step_in_s"], 2.0)
        t = feed(g, c, t, 4, gpu_temp_c=95)
        self.assertEqual(len(g.notifier.sent), 1)
        kind, body, prio = g.notifier.sent[0]
        self.assertEqual((kind, prio), ("guard", "urgent"))
        self.assertEqual(body, "Guard: GPU at 95 °C for 30 s (limit 88 °C).")
        s = g.state(t)
        self.assertEqual((s["state"], s["since"], s["next_step_in_s"], s["action"]),
                         ("warned", 0, None, "notify"))
        self.assertEqual(s["limits"], {"gpu_temp_c": 88.0, "cpu_temp_c": None, "power_w": None})
        feed(g, c, t, 3600, gpu_temp_c=95)
        self.assertEqual(len(g.notifier.sent), 2)
        self.assertIn("still", g.notifier.sent[1][1])
        self.assertEqual((c.stopped, c.powered), ([], []))

    def test_stop_ladder_picks_the_largest_gpu_memory(self):
        g = guard("stop", gpu_temp_c=88)
        c = FakeControl([proc(10, mem=100), proc(11, mem=900), proc(12, cpu=300.0),
                         proc(13, mem=5000, stoppable=False)])
        t = feed(g, c, 0, 32, gpu_temp_c=95)
        self.assertIn("Next: stop p11 (pid 11) in 0.5 min.", g.notifier.sent[0][1])
        t = feed(g, c, t, 28, gpu_temp_c=95)
        self.assertEqual(c.stopped, [])
        t = feed(g, c, t, 4, gpu_temp_c=95)
        self.assertEqual([s[:3] for s in c.stopped], [(11, 100, False)])
        self.assertIn("the guard (GPU at 95 °C", c.stopped[0][3])
        self.assertEqual(g.state(t)["state"], "stopped")
        feed(g, c, t, 600, gpu_temp_c=95)
        self.assertEqual((len(c.stopped), c.powered), (1, []))    # one stop, nothing more

    def test_poweroff_ladder(self):
        g, c = guard("poweroff", power_w=500), FakeControl([proc(11, mem=900)])
        t = feed(g, c, 0, 32, power_w=700.0)
        self.assertEqual(g.state(t)["state"], "warned")
        t = feed(g, c, t, 30, power_w=700.0)
        self.assertEqual((len(c.stopped), c.powered), (1, []))
        self.assertIn("Next: power off in 0.5 min.", g.notifier.sent[-1][1])
        t = feed(g, c, t, 30, power_w=700.0)
        self.assertEqual(len(c.powered), 1)
        self.assertEqual(g.state(t)["state"], "powering_off")
        feed(g, c, t, 600, power_w=700.0)
        self.assertEqual(len(c.powered), 1)

    def test_unknown_readings_never_trip(self):
        g, c = guard("poweroff", gpu_temp_c=88, power_w=500), FakeControl([proc(11, mem=900)])
        feed(g, c, 0, 3600)
        feed(g, c, 3600, 3600, gpu_temp_c=math.nan)
        self.assertEqual((g.notifier.sent, c.stopped, c.powered), ([], [], []))
        # A hot stretch broken by unknowns never adds up to a hold.
        t = 7200
        for _ in range(60):
            t = feed(g, c, t, 20, gpu_temp_c=95)
            t = feed(g, c, t, 2)
        self.assertEqual(g.notifier.sent, [])

    def test_a_gap_or_a_dip_restarts_the_clock(self):
        g, c = guard(gpu_temp_c=88), FakeControl()
        t = feed(g, c, 0, 20, gpu_temp_c=95)
        t = feed(g, c, t + 120, 20, gpu_temp_c=95)      # 2 min without a sample
        t = feed(g, c, t, 2, gpu_temp_c=80)
        feed(g, c, t, 20, gpu_temp_c=95)
        self.assertEqual(g.notifier.sent, [])

    def test_clears_only_below_the_margin_for_after_min(self):
        g, c = guard(gpu_temp_c=88), FakeControl()
        t = feed(g, c, 0, 32, gpu_temp_c=95)
        t = feed(g, c, t, 600, gpu_temp_c=85)           # under the limit, inside the margin
        self.assertEqual(g.state(t)["state"], "warned")
        t = feed(g, c, t, 28, gpu_temp_c=82)
        self.assertEqual(g.state(t)["state"], "warned")
        t = feed(g, c, t, 4, gpu_temp_c=82)
        self.assertEqual(g.state(t), {"limits": {"gpu_temp_c": 88.0, "cpu_temp_c": None,
                                                 "power_w": None}, "action": "notify",
                                      "state": "ok", "since": None, "next_step_in_s": None,
                                      "reason": None})
        self.assertIn("back to normal", g.notifier.sent[-1][1])
        power = guard(power_w=500)
        t = feed(power, c, 0, 32, power_w=600.0)
        t = feed(power, c, t, 60, power_w=460.0)        # 8 % under: not clear
        self.assertEqual(power.state(t)["state"], "warned")
        t = feed(power, c, t, 32, power_w=440.0)
        self.assertEqual(power.state(t)["state"], "ok")

    def test_nothing_stoppable_goes_on_to_power_off(self):
        g, c = guard("poweroff", gpu_temp_c=88), FakeControl([proc(12, cpu=300.0)])
        t = feed(g, c, 0, 32, gpu_temp_c=95)
        self.assertIn("Nothing can be stopped. Next: power off in 1 min.", g.notifier.sent[0][1])
        t = feed(g, c, t, 30, gpu_temp_c=95)
        self.assertIn("nothing can be stopped", g.notifier.sent[-1][1])
        self.assertEqual(c.stopped, [])
        feed(g, c, t, 30, gpu_temp_c=95)
        self.assertEqual(len(c.powered), 1)

    def test_culprits_by_limit(self):
        procs = [proc(10, mem=100, cpu=5.0), proc(12, cpu=300.0, start=1), proc(13, cpu=300.0, start=2)]
        g, c = guard("stop", cpu_temp_c=90), FakeControl(procs)
        feed(g, c, 0, 64, cpu_temp_c=99)
        self.assertEqual(c.stopped[0][0], 13)            # the busiest; a tie goes to the newest
        g, c = guard("stop", power_w=500), FakeControl([procs[1]])
        feed(g, c, 0, 64, power_w=900.0)
        self.assertEqual(c.stopped[0][0], 12)            # power with nothing on the GPU: busiest

    def test_demo_never_acts(self):
        g, c = guard("poweroff", gpu_temp_c=88), FakeControl([proc(11, mem=900)], demo=True)
        feed(g, c, 0, 100, gpu_temp_c=95)
        self.assertEqual((c.stopped, c.powered), ([], []))
        bodies = " ".join(s[1] for s in g.notifier.sent)
        self.assertIn("demo: would stop p11 (pid 11)", bodies)
        self.assertIn("demo: would power off", bodies)


# ---- over the demo server ------------------------------------------------------

class RouteTests(unittest.TestCase):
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
        for section in ("server", "control"):
            self.addCleanup(Handler.cfg[section].update, dict(Handler.cfg[section]))
        self.addCleanup(setattr, self.monitor, "demo", True)
        self.monitor.control.runner = self.fail_runner
        self.monitor.sample_once()

    def fail_runner(self, command):
        raise AssertionError(f"a test tried to run {command!r}")

    def call(self, method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers=self.GOOD if headers is None else headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def demo_pid(self):
        return self.call("GET", "/api/processes", headers={})[1]["processes"][-1]["pid"]

    def test_list_and_now_blocks(self):
        code, out = self.call("GET", "/api/processes", headers={})
        self.assertEqual((code, set(out)), (200, {"processes", "window_s", "control"}))
        self.assertEqual(out["control"], {"stop": True, "poweroff": True, "poweroff_ready": "unknown"})
        self.assertTrue(all(p["start"] == DEMO_START for p in out["processes"]))
        now = self.call("GET", "/api/now", headers={})[1]
        self.assertEqual(now["control"], out["control"])
        self.assertEqual(set(now["guard"]), {"limits", "action", "state", "since",
                                             "next_step_in_s", "reason"})

    def test_demo_stop_and_power_off(self):
        pid = self.demo_pid()
        self.assertEqual(self.call("POST", f"/api/processes/{pid}/stop", {"start": DEMO_START}),
                         (200, {"pid": pid, "signal": "TERM", "gone": True, "demo": True}))
        self.assertEqual(self.call("POST", f"/api/processes/{pid}/stop", {"start": 5})[0], 409)
        for bad in ({}, {"start": DEMO_START, "force": "yes"}, {"start": DEMO_START, "x": 1}):
            self.assertEqual(self.call("POST", f"/api/processes/{pid}/stop", bad)[0], 400, bad)
        self.assertEqual(self.call("POST", "/api/power/off", {"confirm": "demo-serve"}),
                         (400, {"error": "type the machine's name to confirm"}))
        self.assertEqual(self.call("POST", "/api/power/off", {})[0], 400)
        code, out = self.call("POST", "/api/power/off", {"confirm": "demo-server"})
        self.assertEqual((code, out["demo"], out["powering_off"]), (202, True, True))
        Handler.cfg["control"].update(stop_processes=False, poweroff_command="")
        self.assertEqual(self.call("POST", f"/api/processes/{pid}/stop", {"start": DEMO_START})[0], 409)
        self.assertEqual(self.call("POST", "/api/power/off", {"confirm": "demo-server"})[0], 409)

    def test_guards(self):
        Handler.keys = [{"name": "r", "scope": "read", "hash": hash_token("rt")},
                        {"name": "a", "scope": "admin", "hash": hash_token("at")}]
        pid = self.demo_pid()
        stop, off = f"/api/processes/{pid}/stop", "/api/power/off"
        bodies = {stop: {"start": DEMO_START}, off: {"confirm": "demo-server"}}
        Handler.trusted_proxies = parse_trusted_proxies("127.0.0.1")
        remote = {"X-Forwarded-For": "203.0.113.9"}
        for path, body in bodies.items():
            with self.subTest(path=path):
                read = dict(self.GOOD, **remote, **{"X-Pikneo-Token": "rt"})
                self.assertEqual(self.call("POST", path, body, headers=read)[0], 403)
                self.assertEqual(self.call("POST", path, body, headers=dict(self.GOOD, **remote))[0], 401)
                self.assertEqual(self.call("POST", path, body, headers={"X-Pikneo-Token": "at",
                                                                        **remote})[0], 403)
                self.assertEqual(self.call("POST", path, body,
                                           headers=dict(self.GOOD, Host="evil.example"))[0], 403)
                admin = dict(self.GOOD, **remote, **{"X-Pikneo-Token": "at"})
                self.assertIn(self.call("POST", path, body, headers=admin)[0], (200, 202))
        # settings_writable is about configuration: the controls keep working.
        Handler.cfg["server"]["settings_writable"] = False
        self.assertEqual(self.call("POST", stop, bodies[stop])[0], 200)

    @linux_only
    def test_a_real_stop_names_the_key(self):
        self.monitor.demo = False
        Handler.keys = [{"name": "phone", "scope": "admin", "hash": hash_token("at")}]
        p = subprocess.Popen(["sleep", "60"])
        self.addCleanup(p.wait)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        while proc_start(p.pid) is None:
            time.sleep(0.01)
        with Quiet() as q:
            code, out = self.call("POST", f"/api/processes/{p.pid}/stop", {"start": proc_start(p.pid)},
                                  headers=dict(self.GOOD, **{"X-Pikneo-Token": "at"}))
        self.assertEqual((code, out["gone"]), (200, True), out)
        self.assertIn("at the request of phone from 127.0.0.1", q.text)

    def test_settings(self):
        code, out = self.call("POST", "/api/settings", {"control": {"poweroff_command": "x"}})
        self.assertEqual(code, 400)
        self.assertIn("cannot be changed from the web", out["error"])
        code, out = self.call("POST", "/api/settings",
                              {"guard": {"gpu_temp_c": 200, "action": "stop", "after_min": 1}})
        self.assertEqual(code, 200, out)
        self.assertEqual(self.monitor.guard.action, "stop")
        code, out = self.call("POST", "/api/settings", {"control": {"stop_processes": False}})
        self.assertEqual(code, 400)
        self.assertIn("needs control.stop_processes", out["error"])
        self.assertEqual(self.call("POST", "/api/settings", {"guard": {"after_min": 0.2}})[0], 400)
        for key in ("guard.gpu_temp_c", "guard.action", "guard.after_min"):
            self.assertEqual(self.call("DELETE", f"/api/settings?key={key}")[0], 200)
        with self.assertRaises(ValueError):
            parse_settings_body(b'{"control": {"poweroff_command": "systemctl poweroff"}}')

    def test_unrelated_edits_keep_the_guard_clock(self):
        m = self.monitor
        m.guard.step, m.guard._mark = 1, 123.0
        cfg = {s: dict(v) for s, v in m.cfg.items()}
        m.apply_settings(cfg, build_policies(cfg, m.store))
        self.assertEqual((m.guard.step, m.guard._mark), (1, 123.0))
        cfg["guard"]["after_min"] = 5.0
        m.apply_settings(cfg, build_policies(cfg, m.store))
        self.assertEqual((m.guard.step, m.guard._mark), (0, None))
        cfg["guard"]["after_min"] = 3.0
        m.apply_settings(cfg, build_policies(cfg, m.store))

    def test_health_issues(self):
        m, cfg = self.monitor, self.monitor.cfg
        saved = m.guard
        self.addCleanup(setattr, m, "guard", saved)
        cfg["control"]["poweroff_command"] = NO_POWER
        g = dict(cfg, guard={**cfg["guard"], "gpu_temp_c": 500.0, "action": "poweroff"})
        m.guard = Guard(g, saved.notifier)
        m.demo = False
        for ready, present in (("challenge", True), ("yes", False)):
            m.control.ask, m.control._ready = (lambda r=ready: r), None
            codes = {i["code"] for i in health(m, totals(m.store, cfg), cfg)["issues"]}
            self.assertEqual("guard_poweroff_unready" in codes, present, ready)
        with mock.patch.object(pikneo.os, "geteuid", return_value=0):
            codes = {i["code"] for i in health(m, totals(m.store, cfg), cfg)["issues"]}
        self.assertIn("stop_as_root", codes)


class ConfigTests(unittest.TestCase):
    def test_check_refuses_each_bad_guard(self):
        for toml, msg in (('[guard]\naction = "stop"\n', "needs control.stop_processes"),
                          ('[guard]\naction = "poweroff"\n', "needs control.poweroff_command"),
                          ("[guard]\nafter_min = 0.1\n", "at least 0.5")):
            with tempfile.TemporaryDirectory() as tmp, self.subTest(toml=toml):
                path = Path(tmp) / "config.toml"
                path.write_text(toml)
                out = subprocess.run([sys.executable, str(Path(pikneo.__file__)), str(path), "--check"],
                                     capture_output=True, text=True)
                self.assertNotEqual(out.returncode, 0)
                self.assertIn(msg, out.stdout + out.stderr)

    def test_defaults_are_off(self):
        self.assertEqual(pikneo.DEFAULTS["control"], {"stop_processes": False, "poweroff_command": ""})
        self.assertFalse(any(pikneo.DEFAULTS["guard"][k] for k in Guard.LIMITS))
        self.assertNotIn("poweroff_command", pikneo.EDITABLE["control"])


if __name__ == "__main__":
    unittest.main()
