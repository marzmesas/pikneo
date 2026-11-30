"""The rename from powermon to Pikneo: everything that worked under the old
name keeps working.

Run from the repository root:  python3 -m unittest discover -s tests

Two kinds of old name are covered. The HTTP and environment names (the
COMPATIBILITY block in pikneo.py and its twins in pik, the dashboard and the
Mac app) are accepted for one release and can go later, together with their
tests here. The data-file names (powermon.db, powermon-keys.json) are
permanent: an existing install keeps its files where and as they are.
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pikneo  # noqa: E402
from pikneo import Handler, Store, build_demo, hash_token, write_refusal  # noqa: E402

_loader = importlib.machinery.SourceFileLoader("pik", str(ROOT / "pik"))
pik = importlib.util.module_from_spec(importlib.util.spec_from_loader("pik", _loader))
_loader.exec_module(pik)

STATE = ("monitor", "store", "cfg", "cfg_path", "keys", "trusted_proxies", "throttle", "tls",
         "peers")


def request(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


class OldHttpNamesTests(unittest.TestCase):
    """A client that is not trusted by address: it must bring the key."""

    @classmethod
    def setUpClass(cls):
        cls.saved = {k: getattr(Handler, k, None) for k in STATE}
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
        self.monitor.sample_once()      # no sampler thread in the demo server
        Handler.throttle = None         # repeated denials would otherwise be delayed
        Handler.keys = [{"name": "k", "scope": "read", "hash": hash_token("secret")}]
        Handler.cfg["server"]["require_token_always"] = True    # loopback is exempt otherwise
        self.addCleanup(Handler.cfg["server"].pop, "require_token_always", None)

    def test_token_header_old_and_new(self):
        for name in ("X-Pikneo-Token", "X-Powermon-Token"):
            with self.subTest(name=name):
                self.assertEqual(request(self.base + "/api/now", {name: "secret"})[0], 200)
                self.assertEqual(request(self.base + "/api/now", {name: "wrong"})[0], 401)
        self.assertEqual(request(self.base + "/api/now")[0], 401)

    def test_api_header_is_sent_under_both_names(self):
        _, headers, _ = request(self.base + "/api/now", {"X-Pikneo-Token": "secret"})
        self.assertEqual(headers["X-Pikneo-Api"], "1")
        self.assertEqual(headers["X-Powermon-Api"], "1")

    def test_new_cookie_is_accepted_and_not_reissued(self):
        status, headers, _ = request(self.base + "/api/now", {"Cookie": "pikneo_token=secret"})
        self.assertEqual(status, 200)
        self.assertIsNone(headers["Set-Cookie"])

    def test_old_cookie_is_accepted_and_upgraded(self):
        for path in ("/api/now", "/"):
            with self.subTest(path=path):
                status, headers, _ = request(self.base + path, {"Cookie": "powermon_token=secret"})
                self.assertEqual(status, 200)
                cookie = headers["Set-Cookie"]
                self.assertTrue(cookie.startswith("pikneo_token=secret;"), cookie)
                self.assertIn("HttpOnly", cookie)
                self.assertIn("SameSite=Lax", cookie)

    def test_a_wrong_old_cookie_is_denied_and_not_copied(self):
        status, headers, _ = request(self.base + "/api/now", {"Cookie": "powermon_token=wrong"})
        self.assertEqual(status, 401)
        self.assertIsNone(headers["Set-Cookie"])

    def test_the_new_cookie_wins_over_the_old(self):
        both = {"Cookie": "powermon_token=wrong; pikneo_token=secret"}
        status, headers, _ = request(self.base + "/api/now", both)
        self.assertEqual(status, 200)
        self.assertIsNone(headers["Set-Cookie"])

    def test_query_token_sets_the_new_cookie(self):
        status, headers, _ = request(self.base + "/?token=secret")
        self.assertEqual(status, 200)
        self.assertTrue(headers["Set-Cookie"].startswith("pikneo_token=secret;"))


class OldWriteHeaderTests(unittest.TestCase):
    GOOD = {"Content-Type": "application/json", "Host": "127.0.0.1:8787", "Content-Length": "2"}

    def test_either_name_passes_the_write_guard(self):
        for name in ("X-Pikneo-Write", "X-Powermon-Write"):
            with self.subTest(name=name):
                self.assertIsNone(write_refusal("POST", {**self.GOOD, name: "1"}, True, {"box"}))

    def test_neither_is_refused(self):
        self.assertEqual(write_refusal("POST", self.GOOD, True, {"box"})[0], 403)
        self.assertEqual(write_refusal("POST", {**self.GOOD, "X-Powermon-Write": "0"},
                                       True, {"box"})[0], 403)


class AccessLogEnvTests(unittest.TestCase):
    def logged(self, env):
        seen = []
        handler = Handler.__new__(Handler)
        with mock.patch.dict(os.environ, env, clear=False), \
                mock.patch.object(BaseHTTPRequestHandler, "log_message",
                                  lambda self, fmt, *a: seen.append(a)):
            for name in ("PIKNEO_ACCESS_LOG", "POWERMON_ACCESS_LOG"):
                if name not in env:
                    os.environ.pop(name, None)
            handler.log_message("%s", "GET /?token=abc")
        return seen

    def test_either_variable_turns_it_on(self):
        self.assertEqual(self.logged({"PIKNEO_ACCESS_LOG": "1"}), [("GET /?token=***",)])
        self.assertEqual(self.logged({"POWERMON_ACCESS_LOG": "1"}), [("GET /?token=***",)])
        self.assertEqual(self.logged({}), [])


class PeerHeaderTests(unittest.TestCase):
    def test_a_peer_is_sent_both_token_headers(self):
        sent = {}

        @contextlib.contextmanager
        def fake_open(req, timeout):
            sent.update({k.lower(): v for k, v in req.header_items()})
            yield io.BytesIO(b'{"power": {}}')

        with mock.patch.object(pikneo, "_open", fake_open), \
                mock.patch.object(pikneo, "read_capped", lambda r: r.read()):
            pikneo.fetch_peer_now("http://peer:8787", "tok", 2)
        self.assertEqual(sent["x-pikneo-token"], "tok")
        self.assertEqual(sent["x-powermon-token"], "tok")


class OldDataFileTests(unittest.TestCase):
    """powermon.db and powermon-keys.json, used where they are."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        patcher = mock.patch.object(pikneo, "HERE", self.dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg_path = self.dir / "config.toml"     # absent: the defaults
        self.cfg = pikneo.load_config(self.cfg_path)

    def make_db(self, name):
        store = Store(self.dir / name)
        store.db.execute("INSERT INTO days (day, standing) VALUES (1767225600, 0.5)")
        store.db.commit()
        store.db.close()

    def quiet(self, func, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = func(*args)
        return code, out.getvalue() + err.getvalue()

    def test_new_install_gets_the_new_name(self):
        self.assertEqual(pikneo.database_path(self.cfg), self.dir / "pikneo.db")

    def test_old_database_is_used_in_place(self):
        self.make_db("powermon.db")
        self.assertEqual(pikneo.database_path(self.cfg), self.dir / "powermon.db")
        self.assertFalse((self.dir / "pikneo.db").exists())

    def test_new_database_wins_when_both_exist(self):
        self.make_db("powermon.db")
        self.make_db("pikneo.db")
        self.assertEqual(pikneo.database_path(self.cfg), self.dir / "pikneo.db")

    def test_a_configured_path_is_never_second_guessed(self):
        self.make_db("powermon.db")
        self.cfg["sampling"]["db"] = str(self.dir / "elsewhere.db")
        self.assertEqual(pikneo.database_path(self.cfg), self.dir / "elsewhere.db")

    def test_check_backup_and_restore_with_the_old_name(self):
        self.make_db("powermon.db")
        code, text = self.quiet(pikneo.check_command, self.cfg, self.cfg_path)
        self.assertEqual(code, 0, text)
        self.assertIn("powermon.db", text)

        copy = self.dir / "copy.db"
        code, text = self.quiet(pikneo.backup_command, self.cfg, copy)
        self.assertEqual(code, 0, text)
        self.assertIn(str(self.dir / "powermon.db"), text)
        days = sqlite3.connect(copy).execute("SELECT COUNT(*) FROM days").fetchone()[0]
        self.assertEqual(days, 1)

        code, text = self.quiet(pikneo.restore_command, self.cfg, copy)
        self.assertEqual(code, 0, text)
        self.assertTrue((self.dir / "powermon.db").exists())
        self.assertFalse((self.dir / "pikneo.db").exists(), "restore must not move the data")
        self.assertTrue(list(self.dir.glob("powermon.db.before-restore-*")))

    def test_keys_file_old_name_used_in_place(self):
        old = self.dir / "powermon-keys.json"
        old.write_text("[]")
        code, _ = self.quiet(pikneo.add_key, self.cfg, self.cfg_path, "laptop")
        self.assertEqual(code, 0)
        self.assertEqual([e["name"] for e in json.loads(old.read_text())], ["laptop"])
        self.assertFalse((self.dir / "pikneo-keys.json").exists())
        code, _ = self.quiet(pikneo.revoke_key, self.cfg, self.cfg_path, "laptop")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(old.read_text()), [])

    def test_keys_file_new_name_wins_when_both_exist(self):
        (self.dir / "powermon-keys.json").write_text("[]")
        (self.dir / "pikneo-keys.json").write_text("[]")
        self.quiet(pikneo.add_key, self.cfg, self.cfg_path, "laptop")
        self.assertEqual(json.loads((self.dir / "powermon-keys.json").read_text()), [])
        self.assertEqual(len(json.loads((self.dir / "pikneo-keys.json").read_text())), 1)

    def test_fresh_keys_file_gets_the_new_name(self):
        self.quiet(pikneo.add_key, self.cfg, self.cfg_path, "laptop")
        self.assertTrue((self.dir / "pikneo-keys.json").exists())


class ClientTests(unittest.TestCase):
    def test_both_command_names_say_pikneo(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("pikneo", "pik"):
                link = Path(tmp) / name
                link.symlink_to(ROOT / "pik")
                out = subprocess.run([sys.executable, str(link), "--help"],
                                     capture_output=True, text=True, check=True).stdout
                self.assertTrue(out.startswith("usage: pikneo "), (name, out[:40]))

    def token_from(self, env):
        seen = []
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(sys, "argv", ["pik", "--json"]), \
                mock.patch.object(pik, "read", lambda a, path="/api/now": seen.append(a.token) or {}), \
                contextlib.redirect_stdout(io.StringIO()):
            for name in ("PIKNEO_TOKEN", "POWERMON_TOKEN"):
                if name not in env:
                    os.environ.pop(name, None)
            pik.main()
        return seen[0]

    def test_token_variable_precedence(self):
        self.assertEqual(self.token_from({"PIKNEO_TOKEN": "new"}), "new")
        self.assertEqual(self.token_from({"POWERMON_TOKEN": "old"}), "old")
        self.assertEqual(self.token_from({"PIKNEO_TOKEN": "new", "POWERMON_TOKEN": "old"}), "new")
        self.assertIsNone(self.token_from({}))

    def test_client_sends_both_header_names(self):
        seen = []

        class Capture(BaseHTTPRequestHandler):
            def reply(self):
                seen.append({k.lower(): v for k, v in self.headers.items()})
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")
            do_GET = do_POST = reply

            def log_message(self, *a):
                pass

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Capture)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        url = f"http://127.0.0.1:{httpd.server_address[1]}"
        pik.fetch(url, "tok")
        pik.post(url, "tok", "/api/runs/1", {"label": "x"})
        for headers in seen:
            self.assertEqual(headers["x-pikneo-token"], "tok")
            self.assertEqual(headers["x-powermon-token"], "tok")
        self.assertEqual(seen[1]["x-pikneo-write"], "1")
        self.assertEqual(seen[1]["x-powermon-write"], "1")

    def test_ssh_write_sends_both_write_headers(self):
        cmd = pik.ssh_command("box", "/api/runs/1", write=True)[-1]
        self.assertIn("'X-Pikneo-Write':'1'", cmd.replace("'\"'\"'", "'"))
        self.assertIn("'X-Powermon-Write':'1'", cmd.replace("'\"'\"'", "'"))


class DashboardStorageTests(unittest.TestCase):
    """The page moves powermon-theme and powermon-plan over once."""

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_old_keys_move_once(self):
        page = (ROOT / "dashboard.html").read_text(encoding="utf-8")
        block = re.search(r"/\* COMPATIBILITY: storage keys.*?catch \(e\) \{ /\* no storage \*/ \}",
                          page, re.S).group(0)
        script = ("const store = {'powermon-theme': 'dark', 'powermon-plan': '{\"h\":2}',"
                  " 'pikneo-plan': '{\"h\":5}'};"
                  "const localStorage = {getItem: k => k in store ? store[k] : null,"
                  " setItem: (k, v) => { store[k] = String(v); }, removeItem: k => { delete store[k]; }};"
                  + block + "; console.log(JSON.stringify(store));")
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
        self.assertEqual(json.loads(out), {"pikneo-theme": "dark", "pikneo-plan": '{"h":5}'})


if __name__ == "__main__":
    unittest.main()
