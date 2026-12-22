"""GET /api/peers/<name>/<endpoint>: a peer's read-only API through this machine.

A demo daemon relays to a stub peer on loopback that records what it is sent.

Run from the repository root:  python3 -m unittest discover -s tests
"""
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pikneo import Handler, PeerPoller, build_demo, hash_token, parse_trusted_proxies  # noqa: E402

PEER_TOKEN = "peer-s3cr3t-token"
MY_TOKEN = "this-machine-key"
STATE = ("monitor", "store", "cfg", "cfg_path", "keys", "trusted_proxies", "throttle", "tls",
         "peers")


class Stub(BaseHTTPRequestHandler):
    seen: list = []
    port = 0

    def log_message(self, *args):
        pass

    def do_GET(self):
        Stub.seen.append({"path": self.path, "headers": dict(self.headers)})
        path, _, query = self.path.partition("?")
        if path == "/api/now":
            return self.reply(200, {"power": {"total_w": 123.0}, "query": query})
        if path == "/api/runs":
            return self.reply(200, {"runs": [], "query": query})
        if path == "/api/prices":
            return self.reply(404, {"error": "no such thing"})
        if path == "/api/prices/plan":
            return self.reply(401, {"error": "unauthorised: token required"})
        if path == "/api/runs/summary":
            return self.reply(500, {"error": "boom"})
        if path == "/api/history":
            ctype = "text/csv" if "format=csv" in query else "text/html"
            return self.reply(200, b"a,b\n1,2\n", ctype)
        if path == "/api/processes":
            # Same port, another host name: _open must not follow it.
            self.send_response(302)
            self.send_header("Location", f"http://localhost:{Stub.port}/api/now")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/api/settings":
            return self.reply(200, {"values": {"alerts": {"ntfy_url": "https://ntfy.example/x",
                                                          "webhook_url": "https://hook/y"},
                                               "tariff": {"rate": 0.3}},
                                    "editable": True, "redacted": [], "contract": {"k": 1},
                                    "setup": {"s": 1}})
        self.reply(404, {"error": "not found"})

    def reply(self, code, payload, ctype="application/json; charset=utf-8"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


class RelayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = {k: getattr(Handler, k, None) for k in STATE}
        cls.stub = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        Stub.port = cls.stub.server_address[1]
        threading.Thread(target=cls.stub.serve_forever, daemon=True).start()
        # A peer that accepts the connection (backlog) and never answers.
        cls.dead = socket.socket()
        cls.dead.bind(("127.0.0.1", 0))
        cls.dead.listen(8)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.monitor = build_demo(Path(cls.tmp.name))
        Handler.throttle = None
        Handler.peers = PeerPoller(
            [{"name": "gpu-server", "url": f"http://127.0.0.1:{Stub.port}", "token": PEER_TOKEN},
             {"name": "nas", "url": f"http://127.0.0.1:{cls.dead.getsockname()[1]}", "token": ""}],
            15.0, 1.0)      # never started: the relay does not need the poller running
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        for server in (cls.httpd, cls.stub):
            server.shutdown()
            server.server_close()
        cls.dead.close()
        cls.monitor.store.db.close()
        cls.tmp.cleanup()
        for k, v in cls.saved.items():
            setattr(Handler, k, v)

    def setUp(self):
        Handler.keys, Handler.trusted_proxies = [], []
        Stub.seen = []

    def relay(self, rest, headers=None):
        status, headers, body = get(f"{self.base}/api/peers/{rest}", headers)
        return status, headers, json.loads(body)

    def test_an_allowlisted_endpoint_is_relayed_with_its_query(self):
        status, headers, body = self.relay("gpu-server/runs?limit=5&q=a%20b")
        self.assertEqual(status, 200)
        self.assertEqual(body["query"], "limit=5&q=a+b")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["X-Pikneo-Api"], "1")
        self.assertEqual(self.relay("gpu-server/now")[2]["power"]["total_w"], 123.0)

    def test_the_peer_s_4xx_passes_through(self):
        status, _, body = self.relay("gpu-server/prices")
        self.assertEqual((status, body), (404, {"error": "no such thing"}))

    def test_the_peer_refusing_its_key_is_502_not_a_401_for_this_machine(self):
        status, _, body = self.relay("gpu-server/prices/plan")
        self.assertEqual(status, 502)
        self.assertIn("gpu-server", body["error"])

    def test_paths_outside_the_allowlist_are_404_and_never_reach_the_peer(self):
        for rest in ("gpu-server/calibration", "gpu-server/pairing", "gpu-server/runs/1",
                     "gpu-server/now/x", "gpu-server/../now", "gpu-server/%2E%2E/pairing",
                     "gpu-server/runs%2Fsummary", "gpu-server//now", "gpu-server/now/../pairing",
                     "gpu-server/./now", "gpu-server/NOW", "gpu-server/"):
            with self.subTest(rest=rest):
                status, _, body = get(f"{self.base}/api/peers/{rest}")
                self.assertEqual(status, 404)
                self.assertIn("error", json.loads(body))
        self.assertEqual(Stub.seen, [])
        self.assertEqual(self.relay("gpu-server/now")[0], 200)    # the route itself is there

    def test_an_unknown_peer_is_404(self):
        for name in ("nope", "127.0.0.1", "gpu-server%2Fx", ".."):
            with self.subTest(name=name):
                status, _, body = get(f"{self.base}/api/peers/{name}/now")
                self.assertEqual(status, 404)
        self.assertEqual(self.relay("nope/now")[2], {"error": "no such peer"})
        self.assertEqual(Stub.seen, [])

    def test_a_dead_peer_is_502_within_its_timeout(self):
        start = time.monotonic()
        status, _, body = self.relay("nas/now")
        self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(status, 502)
        self.assertEqual(body["error"], "peer nas unreachable (timeout)")

    def test_a_5xx_csv_or_html_answer_is_502(self):
        for rest in ("gpu-server/runs/summary", "gpu-server/history?format=csv",
                     "gpu-server/history"):
            with self.subTest(rest=rest):
                status, headers, body = self.relay(rest)
                self.assertEqual(status, 502)
                self.assertIn("application/json", headers["Content-Type"])
                self.assertIn("gpu-server unreachable", body["error"])

    def test_a_redirect_to_another_host_is_not_followed(self):
        status, _, body = self.relay("gpu-server/processes")
        self.assertEqual(status, 502)
        self.assertEqual(body["error"], "peer gpu-server unreachable (HTTP 302)")
        self.assertEqual([urlparse(s["path"]).path for s in Stub.seen], ["/api/processes"])

    def test_the_peer_token_goes_in_headers_only_and_never_comes_back(self):
        for rest in ("gpu-server/now", "gpu-server/runs/summary", "gpu-server/processes"):
            _, _, raw = get(f"{self.base}/api/peers/{rest}")
            self.assertNotIn(PEER_TOKEN.encode(), raw)
        for seen in Stub.seen:
            self.assertNotIn(PEER_TOKEN, seen["path"])
            self.assertEqual(seen["headers"]["X-Pikneo-Token"], PEER_TOKEN)

    def test_nothing_from_the_browser_is_forwarded(self):
        Handler.keys = [{"name": "k", "scope": "read", "hash": hash_token(MY_TOKEN)}]
        status, _, _ = self.relay(f"gpu-server/now?token={MY_TOKEN}&x=1&%74oken={MY_TOKEN}", {
            "Cookie": f"pikneo_token={MY_TOKEN}; other=1", "Authorization": "Bearer abc",
            "Origin": "https://evil.example", "X-Pikneo-Write": "1", "X-Custom": "y"})
        self.assertEqual(status, 200)
        sent = Stub.seen[0]
        self.assertEqual(sent["path"], "/api/now?x=1")
        names = {k.lower() for k in sent["headers"]}
        for name in ("cookie", "authorization", "origin", "x-pikneo-write", "x-custom"):
            self.assertNotIn(name, names)
        self.assertNotIn(MY_TOKEN, json.dumps(sent))

    def test_a_long_query_is_refused(self):
        status, _, _ = self.relay("gpu-server/now?q=" + "a" * 600)
        self.assertEqual(status, 414)
        self.assertEqual(Stub.seen, [])

    def test_relayed_settings_never_carry_secrets_or_editing(self):
        status, _, body = self.relay("gpu-server/settings")
        self.assertEqual(status, 200)
        self.assertEqual(body["values"]["alerts"], {"ntfy_url": "", "webhook_url": ""})
        self.assertEqual(body["values"]["tariff"], {"rate": 0.3})
        self.assertFalse(body["editable"])
        self.assertIsNone(body["contract"])
        self.assertIsNone(body["setup"])

    def test_read_scope_is_required_from_off_the_machine(self):
        # Loopback looks like a remote client once 127.0.0.1 is a trusted proxy.
        Handler.trusted_proxies = parse_trusted_proxies("127.0.0.1")
        Handler.keys = [{"name": "k", "scope": "read", "hash": hash_token(MY_TOKEN)}]
        remote = {"X-Forwarded-For": "203.0.113.9"}
        status, _, body = self.relay("gpu-server/now", remote)
        self.assertEqual(status, 401)
        self.assertEqual(Stub.seen, [])
        status, _, _ = self.relay("gpu-server/now", {**remote, "X-Pikneo-Token": MY_TOKEN})
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
