"""The first-run setup flow: what counts as "set up", the pairing endpoint and
the test notification.

Run from the repository root:  python3 -m unittest discover -s tests
"""
import json
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import powermon  # noqa: E402
from powermon import (  # noqa: E402
    ALERT_TEST, Handler, Notifier, Store, build_demo, change_settings, hash_token, load_config,
    parse_trusted_proxies, read_overrides, settings_payload, setup_status)

WRITE = {"Content-Type": "application/json", "X-Powermon-Write": "1"}
STATE = ("monitor", "store", "cfg", "cfg_path", "keys", "trusted_proxies", "throttle", "tls",
         "peers")


def call(url, method="GET", headers=None, body=None):
    req = urllib.request.Request(url, method=method, headers=headers or {}, data=body)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


class Config(unittest.TestCase):
    """A temp directory holding config.toml, from which configs are loaded."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "config.toml"

    def load(self, toml=""):
        self.path.write_text(toml, encoding="utf-8")
        return load_config(self.path)

    def status(self, toml="", cpu_source=None):
        cfg = self.load(toml)
        return setup_status(cfg, read_overrides(powermon.settings_path(cfg, self.path)),
                            cpu_source)

    def overridden(self, changes, cpu_source=None):
        """The setup block after saving `changes` from the dashboard."""
        (self.dir / "settings.json").unlink(missing_ok=True)    # each case starts clean
        cfg = self.load()
        store = Store(self.dir / "p.db")
        self.addCleanup(store.db.close)
        new, _, _ = change_settings(cfg, self.path, store, changes)
        return settings_payload(new, self.path, True)["setup"]


class StatusTests(Config):
    def test_an_untouched_config_has_nothing_done(self):
        s = self.status()
        self.assertEqual(s, {"done": False, "steps": {"price": False, "alerts": False,
                                                       "accuracy": False}})

    def test_each_step_done_by_the_config_file(self):
        cases = {
            "price": ["[tariff]\nrate = 0.31\n", "[tariff]\nmode = \"tou\"\n",
                      "[tariff]\nstanding_charge_per_day = 0.4\n"],
            "alerts": ["[alerts]\nntfy_url = \"https://ntfy.sh/x\"\n",
                       "[alerts]\nwebhook_url = \"https://example.test/h\"\n",
                       "[alerts]\nidle_w = 90\n", "[alerts]\nidle_auto = true\n",
                       "[alerts]\ndisk_pct = 90\n"],
            "accuracy": ["[meter]\ntype = \"http\"\nhttp_url = \"http://plug.lan/p\"\n",
                         "[power]\ncalibrated = \"2026-11-01\"\n"]}
        for step, tomls in cases.items():
            for toml in tomls:
                with self.subTest(toml=toml):
                    steps = self.status(toml)["steps"]
                    self.assertEqual([k for k, v in steps.items() if v], [step])

    def test_measured_cpu_power_only_counts_with_changed_constants(self):
        self.assertFalse(self.status(cpu_source="rapl")["steps"]["accuracy"])
        self.assertTrue(self.status("[power]\nbaseline_w = 48\n",
                                    cpu_source="rapl")["steps"]["accuracy"])
        self.assertFalse(self.status("[power]\nbaseline_w = 48\n",
                                     cpu_source="estimated")["steps"]["accuracy"])

    def test_each_step_done_by_a_settings_override(self):
        # Even a value equal to the default counts: the operator chose it.
        for changes, step in (({"tariff": {"rate": 0.15}}, "price"),
                              ({"alerts": {"ntfy_url": "https://ntfy.sh/x"}}, "alerts"),
                              ({"alerts": {"idle_auto": True}}, "alerts"),
                              ({"power": {"calibrated": "2026-11-01"}}, "accuracy")):
            with self.subTest(changes=changes):
                s = self.overridden(changes)
                self.assertEqual([k for k, v in s["steps"].items() if v], [step])
                self.assertFalse(s["done"])

    def test_the_explicit_flag_and_the_all_done_rule(self):
        s = self.status("[ui]\nsetup_done = true\n")
        self.assertTrue(s["done"])
        self.assertFalse(any(s["steps"].values()))     # dismissed, not configured
        everything = ("[tariff]\nrate = 0.3\n[alerts]\nidle_auto = true\n"
                      "[power]\ncalibrated = \"2026-11-01\"\n")
        s = self.status(everything)
        self.assertTrue(all(s["steps"].values()))
        self.assertTrue(s["done"])
        self.assertTrue(self.overridden({"ui": {"setup_done": True}})["done"])

    def test_a_read_scope_caller_gets_no_setup(self):
        cfg = self.load()
        self.assertIsNone(settings_payload(cfg, self.path, False)["setup"])
        self.assertIsNotNone(settings_payload(cfg, self.path, True)["setup"])


class Served(Config):
    """The real Handler over a minimal monitor, with keys; no demo needed."""

    def serve(self, keys, proxies="", toml=""):
        cfg = self.load(toml)
        monitor = types.SimpleNamespace(demo=False, cfg=cfg)
        H = type("H", (Handler,), {"cfg": cfg, "cfg_path": self.path, "monitor": monitor,
                                   "store": None, "keys": keys, "throttle": None,
                                   "trusted_proxies": parse_trusted_proxies(proxies)})
        server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"


KEYS = [{"name": "config-token", "scope": "admin", "hash": hash_token("cfg-tok")},
        {"name": "alice", "scope": "admin", "hash": hash_token("alice-tok")},
        {"name": "bob", "scope": "admin", "hash": hash_token("bob-tok")},
        {"name": "viewer", "scope": "read", "hash": hash_token("read-tok")}]
REMOTE = {"X-Forwarded-For": "203.0.113.7"}      # through a trusted proxy: not loopback


class PairingTests(Served):
    def test_it_echoes_the_presented_token_and_nothing_else(self):
        base = self.serve(KEYS, proxies="127.0.0.1") + "/api/pairing"
        for token in ("cfg-tok", "alice-tok", "bob-tok"):
            for extra in ({}, REMOTE):
                with self.subTest(token=token, remote=bool(extra)):
                    status, body = call(base, headers={"X-Powermon-Token": token, **extra})
                    self.assertEqual(status, 200)
                    self.assertEqual(body, {"url_hint": None, "token": token, "scope": "admin"})
        # The cookie is how the dashboard presents it.
        status, body = call(base, headers={"Cookie": "powermon_token=bob-tok", **REMOTE})
        self.assertEqual(body["token"], "bob-tok")

    def test_two_admin_keys_never_see_each_others_token(self):
        base = self.serve(KEYS, proxies="127.0.0.1") + "/api/pairing"
        seen = {}
        for token in ("alice-tok", "bob-tok"):
            seen[token] = call(base, headers={"X-Powermon-Token": token, **REMOTE})[1]
        self.assertEqual(seen["alice-tok"]["token"], "alice-tok")
        self.assertEqual(seen["bob-tok"]["token"], "bob-tok")
        for raw in map(json.dumps, seen.values()):
            for other in ("cfg-tok", "read-tok"):
                self.assertNotIn(other, raw)

    def test_a_credential_less_loopback_request_gets_null(self):
        base = self.serve(KEYS) + "/api/pairing"
        status, body = call(base)
        self.assertEqual((status, body), (200, {"url_hint": None, "token": None, "scope": "admin"}))

    def test_a_read_key_is_refused_even_from_loopback(self):
        base = self.serve(KEYS, proxies="127.0.0.1") + "/api/pairing"
        for extra in ({}, REMOTE):
            status, body = call(base, headers={"X-Powermon-Token": "read-tok", **extra})
            self.assertEqual(status, 403)
            self.assertNotIn("token", body)

    def test_no_or_wrong_credential_from_afar_is_refused(self):
        base = self.serve(KEYS, proxies="127.0.0.1") + "/api/pairing"
        self.assertEqual(call(base, headers=REMOTE)[0], 401)
        self.assertEqual(call(base, headers={"X-Powermon-Token": "nope", **REMOTE})[0], 401)

    def test_a_rebinding_host_gets_no_answer_from_the_exemption(self):
        base = self.serve(KEYS) + "/api/pairing"
        status, _ = call(base, headers={"Host": "evil.example"})
        self.assertEqual(status, 403)


class AlertTestRoute(Served):
    def setUp(self):
        super().setUp()
        ALERT_TEST["last"] = None
        self.addCleanup(ALERT_TEST.update, last=None)
        self.sent = []

    def serve_alerts(self, demo=False, channel=True):
        cfg = self.load('[alerts]\nwebhook_url = "https://example.test/h"\n' if channel else "")
        notifier = Notifier(cfg, post=lambda url, payload: self.sent.append(payload))
        monitor = types.SimpleNamespace(demo=demo, alert=types.SimpleNamespace(_notifier=notifier))
        H = type("H", (Handler,), {"cfg": cfg, "cfg_path": self.path, "monitor": monitor,
                                   "store": None, "keys": [], "throttle": None,
                                   "trusted_proxies": []})
        server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}/api/alerts/test"

    def test_sends_a_test_push_once_a_minute(self):
        url = self.serve_alerts()
        status, body = call(url, "POST", WRITE, b"{}")
        self.assertEqual((status, body), (200, {"sent": True}))
        self.assertEqual([p["kind"] for p in self.sent], ["test"])
        self.assertEqual(call(url, "POST", WRITE, b"{}")[0], 429)
        self.assertEqual(len(self.sent), 1)

    def test_needs_the_write_guards(self):
        url = self.serve_alerts()
        self.assertEqual(call(url, "POST", {"Content-Type": "application/json"}, b"{}")[0], 403)
        self.assertEqual(call(url, "POST", {"X-Powermon-Write": "1"}, b"{}")[0], 403)
        self.assertEqual(call(url, "GET")[0], 404)
        self.assertEqual(self.sent, [])

    def test_without_a_channel_it_says_so(self):
        status, body = call(self.serve_alerts(channel=False), "POST", WRITE, b"{}")
        self.assertEqual(status, 409)
        self.assertIn("error", body)

    def test_demo_never_sends(self):
        self.assertEqual(call(self.serve_alerts(demo=True), "POST", WRITE, b"{}")[0], 409)
        self.assertEqual(self.sent, [])


class DemoSettings(unittest.TestCase):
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

    def test_setup_done_is_settable_and_persists(self):
        before = call(self.base + "/api/settings")[1]
        # The demo's tariff and alerts are set; its constants are guesses.
        self.assertEqual(before["setup"], {"done": False, "steps": {
            "price": True, "alerts": True, "accuracy": False}})
        self.assertIs(before["values"]["ui"]["setup_done"], False)
        status, after = call(self.base + "/api/settings", "POST", WRITE,
                             json.dumps({"ui": {"setup_done": True}}).encode())
        self.assertEqual(status, 200, after)
        self.assertTrue(after["setup"]["done"])
        self.assertIn("ui.setup_done", after["overridden"])
        path = Path(self.tmp.name) / "settings.json"
        self.assertTrue(json.loads(path.read_text())["ui"]["setup_done"])
        self.assertTrue(call(self.base + "/api/settings")[1]["setup"]["done"])
        self.assertTrue(load_config(Path(self.tmp.name) / "config.toml")["ui"]["setup_done"])
        # A string is not a boolean.
        self.assertEqual(call(self.base + "/api/settings", "POST", WRITE,
                              b'{"ui": {"setup_done": "yes"}}')[0], 400)
        status, back = call(self.base + "/api/settings?key=ui.setup_done", "DELETE", WRITE)
        self.assertFalse(back["setup"]["done"])

    def test_the_demo_pairing_answer_is_the_loopback_one(self):
        self.assertEqual(call(self.base + "/api/pairing")[1],
                         {"url_hint": None, "token": None, "scope": "admin"})


if __name__ == "__main__":
    unittest.main()
