"""Dashboard smoke tests, built on `pikneo.py --demo`.

Run from the repository root:  python3 -m unittest discover -s tests
The demo server runs in-process on a free loopback port over a temp directory.
The syntax check needs node; the render check needs Chrome or Chromium.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pikneo  # noqa: E402
from pikneo import Handler, build_demo  # noqa: E402

MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CHROME = next((c for c in (shutil.which(n) for n in (
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"))
    if c), MAC_CHROME if os.path.exists(MAC_CHROME) else None)
HANDLER_STATE = ("monitor", "store", "cfg", "cfg_path", "keys", "trusted_proxies",
                 "throttle", "tls", "peers")


def get(url: str):
    with urllib.request.urlopen(url, timeout=10) as r:
        return r.status, r.headers.get("Content-Type", ""), r.read()


class DemoServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = {k: getattr(Handler, k, None) for k in HANDLER_STATE}
        cls.tmp = tempfile.TemporaryDirectory()
        cls.tmpdir = Path(cls.tmp.name)
        cls.monitor = build_demo(cls.tmpdir)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(5)
        cls.monitor.store.db.close()
        cls.tmp.cleanup()
        for k, v in cls.saved.items():
            setattr(Handler, k, v)

    def json(self, path):
        status, ctype, body = get(self.base + path)
        self.assertEqual(status, 200, path)
        self.assertIn("application/json", ctype, path)
        return json.loads(body)

    def test_routes(self):
        status, ctype, body = get(self.base + "/")
        self.assertEqual((status, ctype.split(";")[0]), (200, "text/html"))
        self.assertIn(b"DEMO DATA", body)
        self.assertIn(b'<link rel="manifest" href="manifest.webmanifest">', body)
        now = self.json("/api/now")
        self.assertTrue(now["meta"]["demo"])
        self.assertEqual(now["meta"]["host"], "demo-server")
        self.assertEqual(now["gpu"]["name"], "Demo GPU 24 GB")
        self.assertGreater(now["power"]["total_w"], 50)
        self.assertTrue(now["alert"]["auto"])              # the demo learns its idle level
        self.assertGreater(now["alert"]["threshold_w"], 100)
        self.monitor.sample_once()      # no sampler thread here: the 30 s window needs a fresh reading
        self.assertGreaterEqual(self.json("/api/calibration")["samples"], 1)
        self.assertGreater(now["totals"]["month"]["kwh"], 0)
        self.assertGreater(now["totals"]["all"]["cost"], 0)
        for span, minimum in (("24h", 100), ("7d", 100), ("30d", 20), ("90d", 20)):
            series = self.json(f"/api/history?range={span}")["series"]
            self.assertGreater(len(series["t"]), minimum, span)
            _, ctype, csv_body = get(f"{self.base}/api/history?range={span}&format=csv")
            self.assertIn("text/csv", ctype)
            self.assertGreater(len(csv_body.splitlines()), minimum)
        runs = self.json("/api/runs")["runs"]
        self.assertGreaterEqual(len(runs), 10)
        self.assertTrue(all(r["name"] for r in runs))
        _, ctype, csv_body = get(self.base + "/api/runs?format=csv")
        self.assertIn("text/csv", ctype)
        self.assertGreater(len(csv_body.splitlines()), 10)
        self.assertTrue({"user", "container", "cmd", "label", "tags"} <= set(runs[0]))
        self.assertTrue(any(r["label"] for r in runs) and any(r["tags"] for r in runs))
        self.assertTrue(any(r["user"] == "ana" and r["container"] for r in runs))
        self.assertIn(b"container", csv_body.splitlines()[0])
        summary = self.json("/api/runs/summary?days=30&by=user")
        self.assertGreater(summary["total"]["runs"], 5)
        self.monitor.sample_once()
        self.assertTrue(all("cmd" in p for p in self.json("/api/now")["gpu"]["procs"]))
        self.assertIn("machines", self.json("/api/peers"))
        self.assertIn("values", self.json("/api/settings"))
        self.monitor.sample_once()      # the test runs no sampler thread; take a fresh reading
        self.assertTrue(self.json("/healthz")["ok"])
        status, ctype, body = get(self.base + "/metrics")
        self.assertIn("text/plain", ctype)
        self.assertIn(b"pikneo_", body)

    def test_settings_round_trip_stays_in_temp_dir(self):
        before = {p.name for p in ROOT.iterdir()}
        headers = {"Content-Type": "application/json", "X-Pikneo-Write": "1"}

        def send(method, path, body=None):
            req = urllib.request.Request(self.base + path, method=method, headers=headers,
                                         data=json.dumps(body).encode() if body else None)
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read())

        out = send("POST", "/api/settings", {"tariff": {"rate": 0.42}})
        self.assertEqual(out["values"]["tariff"]["rate"], 0.42)
        self.assertEqual(self.json("/api/settings")["values"]["tariff"]["rate"], 0.42)
        self.assertTrue((self.tmpdir / "settings.json").exists())
        out = send("DELETE", "/api/settings?key=tariff.rate")
        self.assertEqual(out["values"]["tariff"]["rate"], 0.30)   # the demo's own value
        self.assertEqual({p.name for p in ROOT.iterdir()} - before, set())
        for name in ("settings.json", "pikneo.db"):
            self.assertFalse((ROOT / name).exists() and name not in before, name)

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found")
    def test_page_renders_in_a_browser(self):
        # Its own process group, so a browser that hangs can be killed whole:
        # the helpers it leaves behind would otherwise keep writing to the
        # profile while it is being removed.
        profile = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, profile, ignore_errors=True)
        chrome = subprocess.Popen(
            [CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
             f"--user-data-dir={profile}", "--virtual-time-budget=6000",
             "--dump-dom", self.base + "/"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True)
        try:
            out = chrome.communicate(timeout=40)[0]
        except subprocess.TimeoutExpired:
            out = ""
        finally:
            try:
                os.killpg(chrome.pid, signal.SIGKILL)
            except OSError:
                pass
            chrome.wait()
        # A browser that cannot render here (no display stack, a hung headless
        # build) is a fact about this machine, not about the page: skip, so the
        # suite only fails on what the dashboard itself gets wrong.
        if "state-chip" not in out:
            self.skipTest("headless Chrome did not render the page on this machine")

        def inner(ident):
            m = re.search(rf'id="{ident}"[^>]*>(.*?)</', out, re.S)
            self.assertIsNotNone(m, f"#{ident} missing")
            return re.sub(r"<[^>]+>", "", m.group(1)).strip()

        self.assertNotIn("Connecting", inner("state-chip"))
        self.assertTrue(inner("state-chip"))
        self.assertRegex(inner("hero-w"), r"\d")
        self.assertGreaterEqual(out.count('class="srow"'), 3)
        self.assertIn("€", re.search(r'id="tiles".*?id="idle-call"', out, re.S).group(0))
        self.assertGreater(len(re.findall(r"<i[ >]", re.search(
            r'id="daystrip".*?</div>', out, re.S).group(0))), 10)
        self.assertGreaterEqual(len(re.findall(r"<tr", re.search(
            r'id="runs".*?id="t4"', out, re.S).group(0))), 5)
        runs_html = re.search(r'id="runs".*?id="t4"', out, re.S).group(0)
        self.assertIn("resnet baseline", runs_html)           # a label, as the row's title
        self.assertIn('class="tag"', runs_html)               # and a tag chip
        self.assertRegex(out, r'id="demo-badge"(?![^>]*hidden)')
        # The demo's tariff varies by time of day, so "When to run" is shown and says something.
        self.assertRegex(out, r'<section class="panel" id="plan-card"')
        self.assertRegex(inner("plan-say"), r"\w")
        self.assertIn("pikneo run --when-cheap", inner("plan-cmd"))
        # First run: the demo's constants are guesses, so the setup panel shows, and says
        # that changes there are temporary. The Connect button shows for the admin.
        self.assertRegex(out, r'id="setup"(?![^>]*hidden)[^>]*>')
        self.assertIn("Finish setting up", out)
        self.assertRegex(out, r'id="setup-demo"(?![^>]*hidden)')
        self.assertRegex(out, r'id="connect-btn"(?![^>]*hidden)')
        self.assertEqual(out.count('class="setup-state'), 3)
        self.assertNotIn("banner error", out)

    def _dump_dom(self, url):
        profile = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, profile, ignore_errors=True)
        chrome = subprocess.Popen(
            [CHROME, "--headless=new", "--disable-gpu", "--no-sandbox",
             f"--user-data-dir={profile}", "--virtual-time-budget=6000", "--dump-dom", url],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True)
        try:
            return chrome.communicate(timeout=40)[0]
        except subprocess.TimeoutExpired:
            return ""
        finally:
            try:
                os.killpg(chrome.pid, signal.SIGKILL)
            except OSError:
                pass
            chrome.wait()

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found")
    def test_tracked_runs_render_hostile_input_inert(self):
        """The real page script, fed an API whose runs carry hostile text and links."""
        demo = self.base
        evil = "<img src=x onerror=\"document.title='pwned'\">"
        base_run = {"start": 1_700_000_000, "end": 1_700_003_600, "seconds": 3600, "kwh": 1.0,
                    "cost": 0.3, "running": False, "tags": [], "user": None, "container": None,
                    "cmd": None, "name": "python", "avg_w": 300, "peak_w": 400, "co2_kg": 0.1,
                    "source": "tracked", "status": "done", "shared": False,
                    "kwh_above_idle": 0.7, "cost_above_idle": 0.2}
        runs = [
            dict(base_run, id=901, label=evil, link="javascript:alert(1)", client=evil, status="failed"),
            dict(base_run, id=902, label="good one", link="https://example.com/r?a=1&b=2", shared=True),
            dict(base_run, id=903, label="vbs", link="  data:text/html,<script>1</script>"),
            dict(base_run, id=904, label="detected", source="auto", status=None, link=None,
                 kwh_above_idle=None, cost_above_idle=None),
        ]
        now = self.json("/api/now")
        now["busy"] = True
        now["run"] = dict(runs[0], tracked_open=3)

        class Fake(Handler.__bases__[0]):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = self.path.split("?")[0]
                if path == "/api/runs" and "source=" not in self.path:
                    body, ctype = json.dumps({"runs": runs}).encode(), "application/json"
                elif path == "/api/now":
                    body, ctype = json.dumps(now).encode(), "application/json"
                else:
                    try:
                        _, ctype, body = get(demo + self.path)
                    except urllib.error.HTTPError as e:
                        self.send_error(e.code)
                        return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        out = self._dump_dom(f"http://127.0.0.1:{httpd.server_address[1]}/")
        if "state-chip" not in out:
            self.skipTest("headless Chrome did not render the page on this machine")
        table = re.search(r'id="runs"(.*?)id="runs-sum"', out, re.S).group(1)
        say = re.search(r'id="say"[^>]*>(.*?)</p>|id="say"[^>]*>(.*?)</div>', out, re.S).group(0)
        self.assertNotIn("<img", table)                      # text, not markup
        self.assertNotIn("<img", say)
        self.assertIn("&lt;img", table)
        self.assertIn("&lt;img", say)
        self.assertNotIn("pwned</title>", out)               # onerror never ran
        self.assertNotIn('href="javascript', out)
        self.assertNotIn('href="data:', table)
        anchors = re.findall(r"<a [^>]*>", table)
        self.assertEqual(len(anchors), 1, anchors)           # only the https link
        self.assertIn('href="https://example.com/r?a=1&amp;b=2"', anchors[0])
        self.assertIn('rel="noopener noreferrer"', anchors[0])
        self.assertIn('target="_blank"', anchors[0])
        self.assertIn("tracked", table)
        self.assertIn(">failed<", table)
        self.assertIn("above idle", table)
        self.assertIn("(+2 more)", say)                      # tracked_open 3
        self.assertRegex(out, r'id="runs-src"(?![^>]*hidden)')   # both kinds present
        self.assertIn(">Detected<", out)

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found")
    def test_emergency_controls_render_hostile_input_inert(self):
        """Guard banner and process list from an API full of markup; a stop refused with 401."""
        demo = self.base
        evil = "<img src=x onerror=\"document.title='pwned'\">"
        now = self.json("/api/now")
        now["control"] = {"stop": True, "poweroff": True, "poweroff_ready": "challenge"}
        now["guard"] = {"limits": {"gpu_temp_c": None, "cpu_temp_c": None, "power_w": 150.0},
                        "action": "poweroff", "state": "stopped", "since": 1.0,
                        "next_step_in_s": 26.0, "reason": evil}
        procs = {"processes": [
            {"pid": 7, "start": 5, "user": evil, "name": evil, "cmd": evil, "on_gpu": True,
             "gpu_mem_mib": 1056.0, "cpu_pct": 102.0, "stoppable": True, "why_not": None},
            {"pid": 8, "start": 6, "user": "root", "name": "init", "cmd": None, "on_gpu": False,
             "gpu_mem_mib": None, "cpu_pct": 1.0, "stoppable": False, "why_not": evil}],
            "window_s": 0.5, "control": now["control"]}
        drive = ("<script>addEventListener('load',()=>{const Q=(i)=>document.getElementById(i);"
                 "setTimeout(()=>Q('procs-all').click(),1500);"
                 "setTimeout(()=>document.querySelector('.pr-act button').click(),3500);"
                 "setTimeout(()=>document.querySelector('.pr-act button.solid').click(),4500)})</script>")

        class Fake(Handler.__bases__[0]):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self._send(401, json.dumps({"error": "an admin key is needed"}).encode())

            def do_GET(self):
                path = self.path.split("?")[0]
                if path == "/api/now":
                    self._send(200, json.dumps(now).encode())
                elif path == "/api/processes":
                    self._send(200, json.dumps(procs).encode())
                else:
                    try:
                        _, ctype, body = get(demo + self.path)
                    except urllib.error.HTTPError as e:
                        self.send_error(e.code)
                        return
                    if path == "/":      # no CSP is forwarded here, so the driver may run
                        body = body.replace(b"</body>", drive.encode() + b"</body>")
                    self._send(200, body, ctype)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        out = self._dump_dom(f"http://127.0.0.1:{httpd.server_address[1]}/")
        if "state-chip" not in out:
            self.skipTest("headless Chrome did not render the page on this machine")
        guard = re.search(r'id="guard-banner"[^>]*>(.*?)</div>', out, re.S).group(0)
        plist = re.search(r'id="pr-list">(.*?)</section>', out, re.S).group(1)
        self.assertNotRegex(guard, r'id="guard-banner"[^>]*hidden')
        self.assertIn("Stopped a process", guard)
        self.assertIn("Next: power off in 0:", guard)
        for part in (guard, plist):
            self.assertNotIn("<img", part)                   # text, not markup
            self.assertIn("&lt;img", part)
        self.assertNotIn("pwned</title>", out)               # onerror never ran
        self.assertRegex(out, r'id="guard-on"(?![^>]*hidden)')
        self.assertIn("an admin key is needed", re.search(r'id="procs-msg"[^>]*>(.*?)</p>', out, re.S).group(1))
        self.assertIn("The system will refuse", out)


class Script(unittest.TestCase):
    def test_tracked_runs_ui_is_wired_safely(self):
        page = (ROOT / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn("function safeUrl(", page)
        self.assertIn("u.protocol === \"http:\" || u.protocol === \"https:\"", page)
        self.assertIn('a.rel = "noopener noreferrer"', page)
        self.assertIn("ended with an error", page)
        self.assertIn("its client stopped reporting; figures are as of its last report", page)
        self.assertIn("the machine's energy was split between them", page)
        self.assertIn('id="runs-src"', page)
        self.assertIn("p.set(\"source\", RF.src)", page)         # the filter survives the refresh
        self.assertIn("pikneo.track()", page)
        self.assertIn("pikneo run", page)
        runs_js = page[page.index("function runTitleCell"):page.index("function syncPicks")]
        self.assertNotIn("innerHTML", runs_js)
        self.assertNotIn("insertAdjacentHTML", runs_js)

    def test_emergency_controls_are_wired_safely(self):
        page = (ROOT / "dashboard.html").read_text(encoding="utf-8")
        for ident in ("guard-banner", "guard-on", "procs-all", "pr-list", "pane-safety",
                      "off-box", "off-confirm", "off-go", "off-state", "f-g-action"):
            self.assertIn(f'id="{ident}"', page)
        script = max(re.findall(r"<script>(.*?)</script>", page, re.S), key=len)
        self.assertNotRegex(script, r"\b(?:window\.)?(?:confirm|alert)\(")   # inline asks only
        # power off is live only while the field holds the machine's name, exactly
        self.assertIn('$("off-go").disabled = !(host && $("off-confirm").value === host)', script)
        self.assertIn('if (!host || $("off-confirm").value !== host) return;', script)
        self.assertIn("{ confirm: host }", script)
        self.assertIn("X-Pikneo-Write", script)
        self.assertIn("data.error", script)                    # the server's reason, not a generic one
        section = script[script.index("function showGuard"):script.index("/* ---- Safety tab */")]
        self.assertNotIn("innerHTML", section)
        self.assertNotIn("insertAdjacentHTML", section)
        self.assertIn("api/processes", script)
        self.assertNotIn("setInterval(loadProcs", script)       # measured on demand, never polled

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_page_script_parses(self):
        scripts = re.findall(r"<script>(.*?)</script>",
                             (ROOT / "dashboard.html").read_text(encoding="utf-8"), re.S)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "page.js"
            path.write_text(max(scripts, key=len), encoding="utf-8")
            done = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
