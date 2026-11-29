"""Security regression tests: one per finding of the pre-release review that
had no better home. Each fails without its fix.

Run from the repository root:  python3 -m unittest discover -s tests
"""
import base64
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import powermon  # noqa: E402
from powermon import (  # noqa: E402
    RUN_FIELDS, Handler, HttpMeter, PowermonServer, Store, Tariff, add_key, build_demo,
    fetch_peer_now, hash_token, now_payload, peer_summary, read_capped, redact_contract,
    runs_csv, wrap_tls)

_loader = importlib.machinery.SourceFileLoader("pwr", str(ROOT / "pwr"))
pwr = importlib.util.module_from_spec(importlib.util.spec_from_loader("pwr", _loader))
_loader.exec_module(pwr)

STATE = ("monitor", "store", "cfg", "cfg_path", "keys", "trusted_proxies", "throttle", "tls",
         "peers")


def request(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def raw(port, data: bytes, timeout=5.0) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
        s.sendall(data)
        out = b""
        while True:
            chunk = s.recv(65536)
            if not chunk:
                return out
            out += chunk


class Demo(unittest.TestCase):
    """The demo daemon behind the real server class, on loopback."""
    server_class = PowermonServer

    @classmethod
    def setUpClass(cls):
        cls.saved = {k: getattr(Handler, k, None) for k in STATE}
        cls.tmp = tempfile.TemporaryDirectory()
        cls.monitor = build_demo(Path(cls.tmp.name))
        Handler.throttle = None      # denials here would otherwise be delayed
        cls.httpd = cls.server_class(("127.0.0.1", 0), Handler)
        cls.port = cls.httpd.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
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
        self.monitor.sample_once()      # no sampler thread in the demo server
        keys, always = Handler.keys, Handler.cfg["server"].get("require_token_always")

        def restore():
            Handler.keys = keys
            Handler.cfg["server"]["require_token_always"] = always
        self.addCleanup(restore)


class DnsRebindingReadTests(Demo):
    """A page at evil.example re-pointed at 127.0.0.1 is same-origin and arrives
    from loopback: only its Host header gives it away."""

    def test_a_foreign_host_gets_nothing_through_the_loopback_exemption(self):
        for path in ("/api/now", "/api/runs?format=csv", "/metrics", "/api/peers", "/"):
            for host in ("evil.example", "evil.example:8787", "localhost.evil.example",
                         powermon.this_host_names().pop() + ".evil.example"):
                with self.subTest(path=path, host=host):
                    status, _, body = request(self.base + path, {"Host": host})
                    self.assertEqual(status, 403)
                    self.assertNotIn(b"python", body)

    def test_this_machine_s_names_still_need_no_key(self):
        for host in (f"127.0.0.1:{self.port}", "LOCALHOST:8787", "[::1]:8787", "localhost"):
            with self.subTest(host=host):
                self.assertEqual(request(self.base + "/api/now", {"Host": host})[0], 200)

    def test_a_request_without_host_is_not_a_browser(self):
        reply = raw(self.port, b"GET /api/now HTTP/1.0\r\n\r\n")
        self.assertTrue(reply.startswith(b"HTTP/1.0 200"), reply[:40])

    def test_a_key_still_opens_it_under_any_name(self):
        Handler.keys = [{"name": "k", "scope": "read", "hash": hash_token("secret")}]
        self.assertEqual(request(self.base + "/api/now", {"Host": "power.example.com",
                                                         "X-Powermon-Token": "secret"})[0], 200)
        self.assertEqual(request(self.base + "/api/now", {"Host": "power.example.com",
                                                         "X-Powermon-Token": "nope"})[0], 403)


class HeaderTests(Demo):
    def test_the_page_has_a_hash_based_csp_and_no_framing(self):
        status, headers, body = request(self.base + "/")
        self.assertEqual(status, 200)
        csp = headers["Content-Security-Policy"]
        script = re.search(rb"<script>(.*?)</script>", body, re.S).group(1)
        digest = base64.b64encode(hashlib.sha256(script).digest()).decode()
        self.assertIn(f"script-src 'sha256-{digest}';", csp)
        self.assertNotIn("unsafe-inline';", csp.split("script-src")[1].split(";")[0])
        for part in ("default-src 'none'", "frame-ancestors 'none'", "base-uri 'none'",
                     "connect-src 'self'"):
            self.assertIn(part, csp)
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    def test_every_response_says_nosniff_and_no_referrer(self):
        for path in ("/", "/api/now", "/icon.svg", "/api/nope"):
            with self.subTest(path=path):
                _, headers, _ = request(self.base + path)
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(headers["Referrer-Policy"], "no-referrer")

    def test_responses_with_data_are_not_cached(self):
        for path in ("/api/settings", "/api/pairing", "/"):
            self.assertEqual(request(self.base + path)[1]["Cache-Control"], "no-store", path)


class LoggingTests(Demo):
    def test_a_token_in_the_url_is_never_logged(self):
        Handler.keys = [{"name": "k", "scope": "read", "hash": hash_token("secret")}]
        Handler.cfg["server"]["require_token_always"] = True
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(request(self.base + "/api/now?token=near-miss-of-the-real-one")[0], 401)
            with mock.patch.object(powermon, "now_payload", side_effect=RuntimeError("x")):
                self.assertEqual(request(self.base + "/api/now?token=secret")[0], 500)
        self.assertNotIn("near-miss", err.getvalue())
        self.assertNotIn("token=secret", err.getvalue())
        self.assertIn("/api/now", err.getvalue())

    def test_a_500_does_not_hand_the_exception_to_the_client(self):
        with mock.patch.object(powermon, "now_payload",
                               side_effect=OSError("/home/someone/powermon/secret.db")), \
                contextlib.redirect_stderr(io.StringIO()):
            status, _, body = request(self.base + "/api/now")
        self.assertEqual(status, 500)
        self.assertNotIn(b"secret.db", body)


class SlowClientTests(unittest.TestCase):
    """A client that connects and says nothing must not hold the server."""

    def setUp(self):
        self.saved = {k: getattr(Handler, k, None) for k in STATE}
        self.tmp = tempfile.TemporaryDirectory()
        self.monitor = build_demo(Path(self.tmp.name))
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.monitor.store.db.close()
        self.tmp.cleanup()
        for k, v in self.saved.items():
            setattr(Handler, k, v)

    def serve(self, server):
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_connections_are_capped_and_idle_ones_time_out(self):
        class Quick(Handler):
            timeout = 2

        class Small(PowermonServer):
            MAX_CONNECTIONS = 2
        port = self.serve(Small(("127.0.0.1", 0), Quick))
        idle = [socket.create_connection(("127.0.0.1", port)) for _ in range(2)]
        self.addCleanup(lambda: [s.close() for s in idle])
        time.sleep(0.3)
        extra = socket.create_connection(("127.0.0.1", port), timeout=1)
        self.assertEqual(extra.recv(10), b"")           # refused at once (well before 2 s): no slot
        extra.close()
        for s in idle:                                   # the server hangs up on them
            s.settimeout(5)
            self.assertEqual(s.recv(10), b"")
        time.sleep(0.2)
        self.assertTrue(raw(port, b"GET /api/now HTTP/1.0\r\n\r\n").startswith(b"HTTP/1.0 200"))

    def test_handler_has_a_socket_timeout(self):
        self.assertTrue(0 < Handler.timeout <= 60)

    @unittest.skipUnless(shutil.which("openssl"), "openssl is not installed")
    def test_a_silent_client_cannot_stall_the_tls_accept_loop(self):
        cert, key = Path(self.tmp.name, "c.pem"), Path(self.tmp.name, "k.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-keyout", str(key), "-out", str(cert), "-subj", "/CN=localhost"],
                       check=True, capture_output=True)
        server = PowermonServer(("127.0.0.1", 0), Handler)
        wrap_tls(server, str(cert), str(key))
        port = self.serve(server)
        silent = socket.create_connection(("127.0.0.1", port))   # no handshake, ever
        self.addCleanup(silent.close)
        time.sleep(0.2)
        context = ssl._create_unverified_context()
        with urllib.request.urlopen(f"https://127.0.0.1:{port}/api/now", timeout=5,
                                    context=context) as r:
            self.assertEqual(r.status, 200)


class RedactorSpeedTests(unittest.TestCase):
    """Text from a crafted PDF: each case took minutes to days before."""

    def test_long_runs_are_linear(self):
        for text in ("1" * 300_000, "a" * 300_000, "1." * 150_000, "a@" + "b." * 100_000):
            start = time.monotonic()
            redact_contract(text)
            self.assertLess(time.monotonic() - start, 3.0, text[:10])

    def test_prices_are_still_kept_and_identifiers_still_go(self):
        out, counts = redact_contract("Preis 32,50 ct/kWh, Kunde max@example.de, Konto 12345678901")
        self.assertIn("32,50 ct/kWh", out)
        self.assertIn("[EMAIL]", out)
        self.assertIn("[NUMBER]", out)

    def test_pdftotext_reads_at_most_100_pages(self):
        seen = []

        def run(cmd, **kw):
            seen.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, b"Arbeitspreis 32,50 ct/kWh brutto", b"")
        powermon.extract_pdf_text(b"%PDF-1.4", which=lambda n: "/usr/bin/" + n, run=run)
        self.assertEqual(seen[0][seen[0].index("-l") + 1], "100")


def fake_opener(body: bytes):
    def opener(request, timeout=None):
        return _Resp(body)
    return opener


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class UntrustedEndpointTests(unittest.TestCase):
    """What a hostile meter, price source or peer can send."""

    def test_nan_and_infinity_are_not_readings(self):
        for body in (b'{"w": NaN}', b'{"w": Infinity}', b'{"w": "nan"}', b'{"w": "-inf"}'):
            with self.subTest(body=body):
                self.assertIsNone(HttpMeter("http://x", "w", opener=fake_opener(body)).read())
        self.assertEqual(HttpMeter("http://x", "w", opener=fake_opener(b'{"w": "12.5"}')).read(),
                         12.5)

    def test_a_huge_answer_is_refused_not_buffered(self):
        body = b'{"w": 1, "pad": "' + b"x" * 2_000_000 + b'"}'
        self.assertIsNone(HttpMeter("http://x", "w", opener=fake_opener(body)).read())
        with self.assertRaises(ValueError):
            read_capped(io.BytesIO(b"x" * 11), 10)

    def test_non_finite_prices_are_dropped(self):
        t = Tariff({"tariff": {"mode": "dynamic", "rate": 0.15, "dynamic_source": "pvpc"}},
                   fetch=lambda ts: {0.0: float("nan"), 3600.0: float("inf"), 7200.0: 0.2})
        t.load(0.0)
        self.assertEqual([p[:2] for p in t._points], [(7200.0, 0.2)])
        self.assertIsNone(t.known_rate(100.0))

    def test_a_peer_symbol_is_short_text_or_nothing(self):
        self.assertIsNone(peer_summary({"power": {}, "meta": {"symbol": {"a": 1}}})["symbol"])
        self.assertEqual(peer_summary({"power": {}, "meta": {"symbol": "€" * 50}})["symbol"], "€" * 8)
        self.assertIsNone(peer_summary({"power": {}, "meta": {"symbol": "\x1b[2J"}})["symbol"])


class RedirectTests(unittest.TestCase):
    """A redirect must not carry a peer's token (or a meter's bearer header) to
    another host."""

    def server(self, handler):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd.server_address[1]

    def setUp(self):
        seen = self.seen = []

        class Target(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get("X-Powermon-Token"))
                body = json.dumps({"power": {"total_w": 100}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.target = self.server(Target)

    def redirector(self, to):
        class Redirect(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", to)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass
        return self.server(Redirect)

    def test_a_redirect_to_another_host_is_not_followed(self):
        port = self.redirector(f"http://localhost:{self.target}/api/now")
        with self.assertRaises(urllib.error.HTTPError):
            fetch_peer_now(f"http://127.0.0.1:{port}", "peer-token", 3)
        self.assertEqual(self.seen, [])

    def test_a_redirect_on_the_same_host_still_works(self):
        port = self.redirector(f"http://127.0.0.1:{self.target}/api/now")
        self.assertEqual(fetch_peer_now(f"http://127.0.0.1:{port}", "t", 3)["power"]["total_w"], 100)
        self.assertEqual(self.seen, ["t"])


class CsvTests(unittest.TestCase):
    def test_formula_cells_are_defused(self):
        run = {k: None for k in RUN_FIELDS}
        run.update(id=1, label="=HYPERLINK(\"http://x\")", name="+cmd", cmd="@SUM(A1)",
                   user="-1+1", tags=["a"], cost=-0.5, kwh=1.0)
        row = runs_csv([run]).splitlines()[1]
        for cell in ("'=HYPERLINK", "'+cmd", "'@SUM(A1)", "'-1+1"):
            self.assertIn(cell, row)
        self.assertIn(",-0.5,", row)       # a number is not text: untouched


class FileModeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)

    def mode(self, path):
        return stat.S_IMODE(path.stat().st_mode)

    def test_a_new_database_is_owner_only(self):
        Store(self.tmp / "p.db").close()
        self.assertEqual(self.mode(self.tmp / "p.db"), 0o600)

    def test_an_older_world_readable_database_is_tightened(self):
        import sqlite3
        db = self.tmp / "old.db"
        sqlite3.connect(db).close()
        db.chmod(0o644)
        Store(db).close()
        self.assertEqual(self.mode(db), 0o600)

    def test_the_keys_file_is_never_readable_by_others(self):
        cfg = {"server": {"keys_file": str(self.tmp / "keys.json")}}
        with mock.patch.object(Path, "chmod", lambda *a, **k: None), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(add_key(cfg, self.tmp / "config.toml", "laptop", "read"), 0)
        self.assertEqual(self.mode(self.tmp / "keys.json"), 0o600)

    def test_shell_and_unit_files_create_owner_only_files(self):
        install = (ROOT / "install.sh").read_text()
        self.assertIn("(umask 077 && cp config.example.toml config.toml)", install)
        self.assertLess(install.index("os.umask(0o077)"), install.index("src.backup(dst)"))
        entry = (ROOT / "docker-entrypoint.sh").read_text()
        self.assertLess(entry.index("umask 077"), entry.index('> "$CONFIG.tmp"'))
        self.assertIn("UMask=0077", (ROOT / "systemd" / "powermon.service").read_text())


@unittest.skipUnless(shutil.which("bash"), "bash is not installed")
class UninstallPurgeTests(unittest.TestCase):
    def test_purge_removes_every_copy_of_the_database(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        app, home, stub = tmp / "app", tmp / "home", tmp / "bin"
        for d in (app, home, stub):
            d.mkdir()
        for name in ("uninstall.sh", "powermon.py"):
            shutil.copy(ROOT / name, app / name)
        # A systemctl that does nothing, so no real user service is touched.
        (stub / "systemctl").write_text("#!/bin/sh\nexit 1\n")
        (stub / "systemctl").chmod(0o755)
        data = ["powermon.db", "powermon.db-wal", "powermon.db.bak-20260101-000000",
                "powermon.db.corrupt-20260101-000000", "powermon.db.corrupt-20260101-000000-wal",
                "powermon.db.before-restore-20260101-000000", "settings.json"]
        for name in data:
            (app / name).write_text("x")
        env = {"HOME": str(home), "USER": "nobody",
               "PATH": f"{stub}:{Path(sys.executable).parent}:/usr/bin:/bin"}
        subprocess.run(["bash", str(app / "uninstall.sh"), "--purge"], env=env, check=True,
                       capture_output=True, timeout=60)
        self.assertEqual([n for n in data if (app / n).exists()], [])
        self.assertTrue((app / "powermon.py").exists())


class TariffValidityTests(unittest.TestCase):
    """Billing: each fetched price holds for its own step, not one step for all."""
    DAY = 1_800_000_000.0 - 1_800_000_000.0 % 86400

    def tariff(self, **extra):
        cfg = {"mode": "dynamic", "rate": 0.15, "dynamic_source": "pvpc", **extra}
        days = {self.DAY: {self.DAY + 3600 * i: 0.20 + i / 1000 for i in range(24)},
                self.DAY + 86400: {self.DAY + 86400 + 900 * i: 0.10 + i / 10000
                                   for i in range(96)}}
        t = Tariff({"tariff": cfg}, fetch=lambda ts: days[ts])
        t.load(self.DAY)
        t.load(self.DAY + 86400)
        return t

    def test_an_hourly_day_then_a_quarter_hour_day_leaves_no_gap(self):
        t = self.tariff()
        self.assertAlmostEqual(t.known_rate(self.DAY + 23 * 3600 + 1800), 0.223)   # was the fallback
        self.assertAlmostEqual(t.known_rate(self.DAY + 86400 + 95 * 900 + 899), 0.1095)
        self.assertIsNone(t.known_rate(self.DAY + 2 * 86400))

    def test_outlook_and_known_rate_agree_everywhere(self):
        t = self.tariff()
        segs = t.outlook(self.DAY, self.DAY + 3 * 86400)
        self.assertEqual(segs[0][0], self.DAY)
        self.assertEqual(segs[-1][1], self.DAY + 2 * 86400)                  # where publication ends
        self.assertEqual(t.known_end(), self.DAY + 2 * 86400)
        for (a, b, price), nxt in zip(segs, segs[1:] + [None]):
            if nxt:
                self.assertEqual(b, nxt[0])                                  # contiguous
            for x in (a, (a + b) / 2, b - 1):
                self.assertAlmostEqual(t.known_rate(x), price)

    def test_a_hole_in_a_series_stays_unknown(self):
        t = Tariff({"tariff": {"mode": "dynamic", "rate": 0.15, "dynamic_source": "pvpc"}},
                   fetch=lambda ts: {0.0: 0.1, 3600.0: 0.2, 10800.0: 0.3, 14400.0: 0.4})
        t.load(0.0)
        self.assertAlmostEqual(t.known_rate(3700.0), 0.2)
        self.assertIsNone(t.known_rate(7300.0))                              # the missing hour
        self.assertEqual(t.validities([0, 900, 1800, 2700, 3600, 7200, 10800]),   # 15 min, then hours
                         [900, 900, 900, 900, 3600, 3600, 3600])
        self.assertEqual(t.validities([0, 3600, 7200, 8100, 9000, 9900]),         # hours, then 15 min
                         [3600, 3600, 900, 900, 900, 900])

    def test_a_now_only_price_holds_two_polls_not_an_hour(self):
        t = Tariff({"tariff": {"mode": "dynamic", "rate": 0.15, "dynamic_source": "http",
                               "dynamic_url": "http://127.0.0.1/p"}}, fetch=lambda ts: {ts: 0.3})
        t.load(1000.0)
        self.assertAlmostEqual(t.known_rate(1000.0 + 599), 0.3)
        self.assertIsNone(t.known_rate(1000.0 + 601))

    def test_tomorrow_not_yet_published_is_quiet(self):
        def unpublished(ts):
            raise urllib.error.HTTPError("http://x", 404, "Not Found", {}, None)
        t = Tariff({"tariff": {"mode": "dynamic", "rate": 0.15, "dynamic_source": "pvpc"}},
                   fetch=unpublished)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            t.load(self.DAY, ahead=True)
        self.assertEqual(err.getvalue(), "")
        with contextlib.redirect_stderr(err):
            t.load(self.DAY)                         # today's price missing is worth a line
        self.assertIn("tariff fetch failed", err.getvalue())

        def offline(ts):
            raise urllib.error.URLError(OSError("no route"))
        t._fetch, err = offline, io.StringIO()
        with contextlib.redirect_stderr(err):
            t.load(self.DAY, ahead=True)             # an outage is still reported
        self.assertIn("tariff fetch failed", err.getvalue())


class TerminalTests(unittest.TestCase):
    """Server text printed by pwr must not drive the terminal."""

    def test_escape_sequences_from_the_server_are_stripped(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        saved = {k: getattr(Handler, k, None) for k in STATE}
        self.addCleanup(lambda: [setattr(Handler, k, v) for k, v in saved.items()])
        monitor = build_demo(Path(tmp.name))
        self.addCleanup(monitor.store.db.close)
        d = now_payload(monitor, monitor.store, monitor.cfg)
        d["meta"]["host"] = "box\x1b]0;owned\x07\x1b[2J\x9b31m"
        d["meta"]["symbol"] = "\x1b[5m€"
        text = pwr.render(d, None, 64, d["ts"])
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)
        self.assertNotIn("\x9b", text)
        self.assertIn("box]0;owned", text)
        self.assertEqual(pwr.paint([("plain", "a\x1bb\tc")], None), "ab\tc")

    def test_a_quarter_hour_market_prints_hourly_rows_unless_full(self):
        now = 1_800_000_000.0 - 1_800_000_000.0 % 3600
        segs = [{"start": now + 900 * i, "end": now + 900 * (i + 1), "rate": 0.1 + (i % 7) / 100}
                for i in range(96)]
        d = {"mode": "dynamic", "varies": True, "currency": "EUR", "symbol": "€", "now": now,
             "known_until": now + 86400, "current_rate": 0.1, "fallback": False, "segments": segs,
             "min": {"rate": 0.1, "start": now}, "max": {"rate": 0.16, "start": now + 5400}}
        rows = lambda text: [line for line in text.splitlines() if "–" in line]  # noqa: E731
        hourly = rows(pwr.render_prices(d, None, 64))
        self.assertEqual(len(hourly), 24)
        self.assertIn(f"€{(0.10 + 0.11 + 0.12 + 0.13) / 4:.3f}", hourly[0])   # the hour's mean
        self.assertEqual(len(rows(pwr.render_prices(d, None, 64, full=True))), 96)
        d["segments"] = segs[:20]
        self.assertEqual(len(rows(pwr.render_prices(d, None, 64))), 20)      # few: as they are


if __name__ == "__main__":
    unittest.main()
