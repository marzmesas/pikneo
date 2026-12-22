"""The dashboard's machine switcher, peer view and All machines view, in a real browser.

A demo daemon supplies the data; a thin proxy in front of it answers /api/peers and
/api/peers/<name>/<endpoint> from fixtures and records every path the page reads.
Needs Chrome or Chromium (skipped without).

Run from the repository root:  python3 -m unittest discover -s tests
"""
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

from test_dashboard import CHROME, HANDLER_STATE, ROOT, get  # noqa: F401

from pikneo import Handler, build_demo  # noqa: E402

EVIL = "<img src=x onerror=\"document.title='pwned'\">"


def machine(name, **kw):
    base = {"name": name, "self": False, "ok": True, "error": None, "age_s": 1, "url": None,
            "total_w": 100.0, "cost_per_h": 0.03, "busy": False, "today_cost": 0.5,
            "month_cost": 9.0, "month_kwh": 30.0, "symbol": "€"}
    base.update(kw)
    return base


def peers_payload(mixed=False):
    ms = [machine("gpu-server", self=True, total_w=500.0),
          machine("nas", url="http://nas.example:8787/", total_w=277.0),
          machine(EVIL, ok=False, error=EVIL, total_w=None, cost_per_h=None, today_cost=None,
                  month_cost=None, month_kwh=None)]
    return {"machines": ms,
            "total": {"total_w": 777.0, "cost_per_h": 0.12, "today_cost": 2.5, "month_cost": 40.0,
                      "month_kwh": 123.0, "machines_ok": 2, "machines": 3, "mixed_currency": mixed}}


class PeerDashboard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = {k: getattr(Handler, k, None) for k in HANDLER_STATE}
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

    def fetch_demo(self, path):
        return json.loads(get(self.base + path)[2])

    def run_page(self, hash_="", *, peers=None, drive="", control=False):
        """Serve the page through the fixture proxy, dump the DOM; returns (dom, paths read)."""
        demo, hits, me = self.base, [], self
        peers = peers if peers is not None else peers_payload()

        class Fake(Handler.__bases__[0]):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="application/json"):
                body = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                hits.append(self.path)
                path, _, query = self.path.partition("?")
                m = re.match(r"/api/peers/([^/]+)/(.+)$", path)
                if "delay=1" in query:
                    time.sleep(0.6)
                if path == "/api/peers":
                    return self._send(200, peers)
                if m:
                    from urllib.parse import unquote
                    name, ep = unquote(m.group(1)), m.group(2)
                    if name == EVIL:
                        return self._send(502, {"error": "peer " + EVIL + " unreachable (timeout)"})
                    body = json.loads(get(demo + "/api/" + ep + ("?" + query if query else ""))[2])
                    if ep == "now":
                        body["meta"]["host"] = "nas-box"
                        body["control"] = {"stop": control}
                    if ep == "processes":
                        body = {"processes": [{"pid": 7, "start": 5, "user": "ana", "name": "train", "cmd": None,
                                               "on_gpu": True, "gpu_mem_mib": 100.0, "cpu_pct": 9.0,
                                               "stoppable": True, "why_not": None}], "control": {"stop": control}}
                    if ep == "settings":
                        body["editable"] = False
                    return self._send(200, body)
                try:
                    _, ctype, body = get(demo + self.path)
                except urllib.error.HTTPError as e:
                    self.send_error(e.code)
                    return
                if path == "/api/now" and control:
                    body = json.dumps(dict(json.loads(body), control={"stop": True})).encode()
                if path == "/":
                    body = body.replace(b"</body>", f"<script>{drive}</script></body>".encode())
                self._send(200, body, ctype)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        out = self.dump(f"http://127.0.0.1:{httpd.server_address[1]}/{hash_}")
        if "state-chip" not in out:
            self.skipTest("headless Chrome did not render the page on this machine")
        return out, hits

    def dump(self, url):
        profile = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, profile, ignore_errors=True)
        chrome = subprocess.Popen(
            [CHROME, "--headless=new", "--disable-gpu", "--no-sandbox", f"--user-data-dir={profile}",
             "--virtual-time-budget=6000", "--dump-dom", url],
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

    @staticmethod
    def tag(out, ident):
        return re.search(rf'<[a-z]+ [^>]*id="{ident}"[^>]*>', out).group(0)

    @staticmethod
    def block(out, ident, end):
        return re.search(rf'id="{ident}"(.*?)(?:{end})', out, re.S).group(1)

    def options(self, out):
        sel = self.block(out, "mach", "</select>")
        return re.findall(r"<option[^>]*>(.*?)</option>", sel, re.S)

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found")
    def test_no_switcher_with_fewer_than_two_machines(self):
        out = self.dump(self.base + "/#machine=all")      # the real demo: no peers configured
        if "state-chip" not in out:
            self.skipTest("headless Chrome did not render the page on this machine")
        self.assertNotRegex(out, r"<body[^>]*has-switch")
        self.assertEqual(self.options(out), [])
        self.assertRegex(self.tag(out, "all-card"), r"hidden")       # the hash is ignored
        self.assertIn("demo-server", self.block(out, "host", "</span>"))

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found")
    def test_switcher_lists_all_this_machine_then_peers(self):
        out, hits = self.run_page()
        self.assertRegex(out, r"<body[^>]*has-switch")
        opts = self.options(out)
        self.assertEqual(opts[:3], ["All machines", "gpu-server", "nas"])
        self.assertEqual(len(opts), 4)
        self.assertIn("&lt;img", opts[3])                            # hostile name: text, not markup
        self.assertNotIn("<img", self.block(out, "mach", "</select>"))
        self.assertNotRegex(self.tag(out, "settings-btn"), r"hidden")
        self.assertIn("/api/now", hits)
        self.assertFalse([h for h in hits if h.startswith("/api/peers/")])
        self.assertRegex(self.tag(out, "view-note"), r"hidden")

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found")
    def test_peer_view_reads_through_the_relay_and_is_read_only(self):
        drive = "addEventListener('load',()=>setTimeout(()=>document.getElementById('procs-all').click(),2500))"
        out, hits = self.run_page("#machine=nas", drive=drive, control=True)
        for ep in ("now", "history?range=24h", "runs?limit=50", "settings"):
            self.assertIn("/api/peers/nas/" + ep, hits)
        self.assertIn("/api/peers/nas/processes", hits)
        self.assertNotIn("/api/now", hits)                          # nothing read from this machine
        self.assertFalse([h for h in hits if re.match(r"/api/(history|runs|prices|processes|settings)", h)], hits)
        self.assertIn("nas-box", self.block(out, "host", "</span>"))
        note = re.search(r'<div id="view-note"[^>]*>(.*?)</div>', out, re.S).group(1)
        self.assertNotRegex(self.tag(out, "view-note"), r"hidden")
        self.assertIn("Viewing nas through gpu-server — read-only.", note)
        self.assertIn('href="http://nas.example:8787/"', note)
        self.assertIn("Open nas's own page", note)
        for ident in ("settings-btn", "connect-btn", "setup"):
            self.assertRegex(self.tag(out, ident), r"hidden", ident)
        for ident in ("hist-csv", "runs-csv"):
            self.assertRegex(self.tag(out, ident), r'class="[^"]*hidden', ident)
        plist = self.block(out, "pr-list", "</section>")
        self.assertIn("Read-only view", plist)
        self.assertNotIn("<button", plist)                          # no Stop, no Force kill
        self.assertNotRegex(out, r'class="[^"]*\bedit')             # no rename pencil on runs

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found")
    def test_hash_changes_switch_machine_and_late_answers_are_dropped(self):
        drive = ("addEventListener('load',()=>{setTimeout(()=>{"
                 "rd('history?range=24h&delay=1').then(()=>{document.body.dataset.late='delivered'},"
                 "(e)=>{document.body.dataset.late=e===STALE?'dropped':'error'});"
                 "location.hash='#machine=nas';applyHash()},2000);"
                 "setTimeout(()=>{document.body.dataset.sel=document.getElementById('mach').value},4000)})")
        out, hits = self.run_page("", drive=drive)
        self.assertIn('data-late="dropped"', out)
        self.assertIn("/api/peers/nas/now", hits)
        self.assertIn("nas-box", self.block(out, "host", "</span>"))
        self.assertIn('data-sel="peer:nas"', out)                   # the menu follows the hash

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found")
    def test_unknown_machine_falls_back_to_this_one(self):
        out, hits = self.run_page("#machine=nope")
        self.assertIn("/api/now", hits)
        self.assertFalse([h for h in hits if h.startswith("/api/peers/")])
        self.assertRegex(self.tag(out, "view-note"), r"hidden")

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found")
    def test_all_machines_view_totals_and_stacked_chart(self):
        out, hits = self.run_page("#machine=all")
        self.assertNotRegex(self.tag(out, "all-card"), r"hidden")
        self.assertRegex(self.tag(out, "solo-a"), r'class="[^"]*hidden')
        self.assertRegex(self.tag(out, "solo-b"), r'class="[^"]*hidden')
        self.assertIn("2 of 3 reachable", self.block(out, "all-reach", "</span>"))
        tiles = re.sub(r"<[^>]+>", " ", self.block(out, "all-tiles", r'</div>\s*</div>\s*<div class="chart-head"'))
        self.assertIn("777", tiles)
        self.assertIn("0.12", tiles)
        self.assertIn("40", tiles)
        self.assertIn("123", tiles)
        plot = self.block(out, "plot-all", "</svg>")
        self.assertIn('class="band-m0"', plot)
        self.assertIn('class="band-m1"', plot)
        self.assertNotIn('class="band-m2"', plot)                   # the unreachable one is left out
        leg = re.sub(r"<[^>]+>", " ", self.block(out, "all-leg", "</div>"))
        self.assertIn("gpu-server", leg)
        self.assertIn("nas", leg)
        note = self.block(out, "all-note", "</p>")
        self.assertIn("No history for", note)
        self.assertIn("&lt;img", note)
        self.assertNotIn("<img", note)
        self.assertIn("/api/peers/nas/history?range=24h", hits)
        self.assertIn("/api/history?range=24h", hits)
        self.assertNotIn("/api/now", hits)
        self.assertIn('href="#machine=nas"', out)                   # the table rows switch machine

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found")
    def test_all_machines_view_sums_no_money_across_currencies(self):
        out, _ = self.run_page("#machine=all", peers=peers_payload(mixed=True))
        tiles = re.sub(r"<[^>]+>", " ", self.block(out, "all-tiles", r'</div>\s*</div>\s*<div class="chart-head"'))
        self.assertIn("777", tiles)                                 # watts add up in any currency
        self.assertIn("mixed currencies", tiles)
        self.assertNotIn("0.12", tiles)
        self.assertNotIn("40", tiles.replace("123", ""))

    @unittest.skipUnless(CHROME, "no Chrome or Chromium found")
    def test_unreachable_peer_with_a_hostile_name_renders_inert(self):
        out, _ = self.run_page("#machine=" + quote(EVIL, safe=""))
        banners = self.block(out, "banners", r'<div id="solo-a"|<section')
        note = re.search(r'<div id="view-note"[^>]*>(.*?)</div>', out, re.S).group(1)
        for part in (banners, note, self.block(out, "mach", "</select>")):
            self.assertNotIn("<img", part)
            self.assertIn("&lt;img", part)
        self.assertNotIn("pwned</title>", out)
        self.assertIn("unreachable (timeout)", banners)             # a clear message, not a broken page
        self.assertRegex(self.tag(out, "solo-a"), r'class="[^"]*hidden')   # nothing of another machine shown
        self.assertEqual(re.search(r'id="state-chip"[^>]*>(.*?)<', out).group(1), "No data")
