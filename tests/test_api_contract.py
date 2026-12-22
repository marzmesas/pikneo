"""The HTTP contract: the route table against the handler, the version header,
the generated docs, the public web-app routes and the files they serve.

Run from the repository root:  python3 -m unittest discover -s tests

How the table is kept honest. ROUTES is the one description of the API. The
handler dispatches in two places, and each is checked in both directions:
  - GET: do_GET is an if/elif chain on `path`. The test parses its source with
    `ast` and collects every string `path` is compared with, plus
    PUBLIC_ROUTES (which do_GET serves from a table). That set must equal the
    table's GET paths. It also refuses a dispatch style it cannot see
    (path.startswith / endswith other than the "/api" prefix test).
  - Writes: do_POST rejects any path not in Handler.WRITE_ROUTES, so that
    dict is the served set; it must equal the table's POST and DELETE paths.
  - And every listed route is actually requested from a demo server and must
    not answer 404, which catches a table row the code stopped serving.
A route served in some style the AST pass cannot see would still be missed
for the "served but not listed" direction; the style check is there to turn
that into a failure rather than a silent gap.
"""
import ast
import inspect
import json
import re
import struct
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pikneo  # noqa: E402
from pikneo import (  # noqa: E402
    API_VERSION, PUBLIC_ROUTES, ROUTES, Handler, api_docs_markdown, build_demo, hash_token)

STATE = ("monitor", "store", "cfg", "cfg_path", "keys", "trusted_proxies", "throttle", "tls",
         "peers")
WRITE = {"Content-Type": "application/json", "X-Pikneo-Write": "1"}


def request(url, method="GET", headers=None, body=None):
    req = urllib.request.Request(url, method=method, headers=headers or {}, data=body)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def compared_paths(func) -> set:
    """Every "/..." string literal that `path` is compared with in `func`."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) \
                and node.left.id == "path":
            for comp in node.comparators:
                items = comp.elts if isinstance(comp, (ast.Tuple, ast.List, ast.Set)) else [comp]
                found |= {i.value for i in items
                          if isinstance(i, ast.Constant) and isinstance(i.value, str)}
    return {p for p in found if p.startswith("/")}


class Served(unittest.TestCase):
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


class RouteTableTests(Served):
    def test_get_routes_match_the_dispatch_both_ways(self):
        self.assertIn("PUBLIC_ROUTES", inspect.getsource(Handler.do_GET))
        served = compared_paths(Handler.do_GET) | set(PUBLIC_ROUTES)
        listed = {r["path"] for r in ROUTES if r["method"] == "GET"}
        self.assertEqual(served - listed, set(), "served by do_GET but missing from ROUTES")
        self.assertEqual(listed - served, set(), "listed in ROUTES but not served by do_GET")

    def test_do_get_uses_only_dispatch_the_test_can_read(self):
        tree = ast.parse(textwrap.dedent(inspect.getsource(Handler.do_GET)))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "path" \
                    and node.func.attr in ("startswith", "endswith", "partition", "split"):
                arg = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
                self.assertEqual(arg, "/api", "a route matched by prefix is invisible to this test: "
                                 "dispatch on an exact path, or extend the test")

    def test_write_routes_match_the_dispatch_both_ways(self):
        served = set(Handler.WRITE_ROUTES)
        listed = {r["path"] for r in ROUTES if r["method"] != "GET"}
        self.assertEqual(served - listed, set())
        self.assertEqual(listed - served, set())
        self.assertTrue(all(r["write"] for r in ROUTES if r["method"] != "GET"))
        self.assertFalse(any(r["write"] for r in ROUTES if r["method"] == "GET"))

    def test_every_listed_route_is_served(self):
        for r in ROUTES:
            path = r["path"].replace("<id>", "1").replace("<pid>", "1")
            path = path.replace("<name>/<endpoint>", "nas/now")
            with self.subTest(route=f"{r['method']} {r['path']}"):
                if r["method"] == "GET":
                    status, _, body = request(self.base + path)
                    if "<name>" in r["path"]:
                        # The demo has no peers: the route answers, about the peer.
                        self.assertEqual(json.loads(body), {"error": "no such peer"})
                        continue
                else:
                    # No write headers: refused (403), which is not "no such route" (404).
                    status, _, _ = request(self.base + path, r["method"], body=b"{}")
                self.assertNotEqual(status, 404)

    def test_table_entries_are_well_formed_and_unique(self):
        seen = set()
        for r in ROUTES:
            self.assertEqual(set(r), {"method", "path", "scope", "write", "params", "summary"})
            self.assertIn(r["method"], ("GET", "POST", "DELETE"))
            self.assertIn(r["scope"], ("read", "admin", "public"))
            self.assertTrue(r["summary"])
            for p in r["params"]:
                self.assertEqual(set(p), {"name", "type", "required", "description"})
                self.assertIsInstance(p["required"], bool)
            self.assertNotIn((r["method"], r["path"]), seen)
            seen.add((r["method"], r["path"]))
        self.assertEqual({r["path"] for r in ROUTES if r["scope"] == "public"}, set(PUBLIC_ROUTES))
        self.assertTrue(all(r["scope"] == "admin" for r in ROUTES if r["write"]))

    def test_index_route(self):
        status, headers, body = request(self.base + "/api")
        self.assertEqual(status, 200)
        index = json.loads(body)
        self.assertEqual(set(index), {"api", "version", "routes"})
        self.assertEqual(index["api"], API_VERSION)
        self.assertEqual(index["version"], pikneo.__version__)
        self.assertEqual(index["routes"], ROUTES)
        self.assertEqual(request(self.base + "/api/")[0], 200)


class VersionHeaderTests(Served):
    def test_every_api_response_carries_the_header(self):
        urls = [r["path"] for r in ROUTES if r["method"] == "GET" and (
            r["path"].startswith("/api") or r["path"] in ("/healthz", "/metrics"))]
        urls += ["/api/history?format=csv", "/api/runs?format=csv", "/api/prices/plan",
                 "/api/digest?period=nope", "/api/nope", "/api/nope/deeper"]
        for url in urls:
            with self.subTest(url=url):
                status, headers, _ = request(self.base + url)
                self.assertEqual(headers["X-Pikneo-Api"], "1", status)
        for method, url in (("POST", "/api/settings"), ("DELETE", "/api/settings"),
                            ("POST", "/api/nope"), ("POST", "/api/runs/1")):
            with self.subTest(method=method, url=url):
                got = request(self.base + url, method, body=b"{}")[1]
                self.assertEqual(got["X-Pikneo-Api"], "1")

    def test_now_says_which_api_in_meta_and_the_body_is_otherwise_unchanged(self):
        now = json.loads(request(self.base + "/api/now")[2])
        self.assertEqual(now["meta"]["api"], 1)
        self.assertEqual(set(now), {"ts", "power", "cpu", "gpu", "mem", "disk", "net", "busy",
                                    "alert", "alerts", "run", "suspend", "control", "guard", "totals", "health",
                                    "session", "spark", "meta"})
        for url in ("/healthz", "/api/runs"):
            self.assertNotIn("api", json.loads(request(self.base + url)[2]))

    def test_unknown_api_paths_are_json_404s(self):
        for method in ("GET", "POST", "DELETE"):
            for url in ("/api/nope", "/api/runs/summary/x", "/apix", "/api/settings/x"):
                with self.subTest(method=method, url=url):
                    body = b"{}" if method != "GET" else None
                    status, headers, raw = request(self.base + url, method,
                                                   WRITE if body else None, body)
                    self.assertEqual(status, 404)
                    self.assertIn("application/json", headers["Content-Type"])
                    self.assertIn("error", json.loads(raw))
                    if url.startswith("/api/"):
                        self.assertEqual(headers["X-Pikneo-Api"], "1")


class DocsTests(unittest.TestCase):
    def test_docs_are_up_to_date(self):
        committed = (ROOT / "docs" / "api.md").read_text(encoding="utf-8")
        self.assertEqual(api_docs_markdown(), committed,
                         "docs/api.md is stale: python3 pikneo.py --api-docs > docs/api.md")

    def test_docs_cover_every_route_and_state_the_rule(self):
        text = (ROOT / "docs" / "api.md").read_text(encoding="utf-8")
        for r in ROUTES:
            self.assertIn(f"## `{r['method']} {r['path']}`", text)
        self.assertIn("fields are only added, never removed or retyped", " ".join(text.split()))
        self.assertIn("X-Pikneo-Api: 1", text)
        self.assertIn("no service worker", " ".join(text.lower().split()))

    def test_the_command_prints_the_same_markdown(self):
        out = subprocess.run([sys.executable, str(ROOT / "pikneo.py"), "--api-docs"],
                             capture_output=True, check=True).stdout.decode("utf-8")
        self.assertEqual(out, (ROOT / "docs" / "api.md").read_text(encoding="utf-8"))


class PublicRouteTests(Served):
    """A client that is not on loopback and has no token."""

    def setUp(self):
        super().setUp()
        self.keys, self.throttle = Handler.keys, Handler.throttle
        Handler.throttle = None     # dozens of denials from one address would otherwise be delayed
        self.always = Handler.cfg["server"].get("require_token_always")
        Handler.keys = [{"name": "k", "scope": "read", "hash": hash_token("secret")},
                        {"name": "a", "scope": "admin", "hash": hash_token("root")}]
        Handler.cfg["server"]["require_token_always"] = True    # loopback is exempt otherwise
        self.addCleanup(self.restore)

    def restore(self):
        Handler.keys, Handler.throttle = self.keys, self.throttle
        if self.always is None:
            Handler.cfg["server"].pop("require_token_always", None)
        else:
            Handler.cfg["server"]["require_token_always"] = self.always

    def test_the_public_routes_need_no_token(self):
        for path in PUBLIC_ROUTES:
            with self.subTest(path=path):
                status, _, body = request(self.base + path)
                self.assertEqual(status, 200)
                self.assertTrue(body)

    def test_nothing_else_became_public(self):
        denied = [r["path"] for r in ROUTES
                  if r["method"] == "GET" and r["path"] not in PUBLIC_ROUTES]
        denied += ["/api/nope", "/api/", "/index.html", "/manifest.webmanifest.bak", "/icon.svg/x",
                   "/icon-256.png", "/favicon.ico"]
        for path in denied:
            with self.subTest(path=path):
                self.assertEqual(request(self.base + path)[0], 401)
        for r in ROUTES:
            if r["method"] != "GET":
                with self.subTest(route=f"{r['method']} {r['path']}"):
                    self.assertEqual(request(self.base + r["path"].replace("<id>", "1"),
                                             r["method"], WRITE, b"{}")[0], 401)
        for path in ("/api/now", "/", "/api"):
            self.assertEqual(request(self.base + path)[0], 401, path)
            self.assertEqual(request(self.base + path,
                                     headers={"X-Pikneo-Token": "wrong"})[0], 401)
            self.assertEqual(request(self.base + path,
                                     headers={"X-Pikneo-Token": "secret"})[0], 200)

    def test_a_denied_api_request_still_carries_the_version_header(self):
        status, headers, body = request(self.base + "/api/now")
        self.assertEqual(status, 401)
        self.assertEqual(headers["X-Pikneo-Api"], "1")
        self.assertIn("error", json.loads(body))


class WebAppTests(Served):
    def test_manifest(self):
        status, headers, body = request(self.base + "/manifest.webmanifest")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"].split(";")[0], "application/manifest+json")
        m = json.loads(body)
        self.assertEqual((m["name"], m["short_name"], m["display"]),
                         ("Pikneo", "Pikneo", "standalone"))
        self.assertEqual((m["start_url"], m["scope"]), ("./", "./"))
        # The dashboard's dark ground, read from the page rather than copied here.
        page = (ROOT / "dashboard.html").read_text(encoding="utf-8")
        dark = re.search(r':root\[data-theme="dark"\] \{[^}]*--ground: (#[0-9a-f]{6})',
                         page).group(1)
        self.assertEqual(m["theme_color"], dark)
        self.assertEqual(m["background_color"], dark)
        sizes = {i["sizes"] for i in m["icons"]}
        self.assertTrue({"192x192", "512x512", "any"} <= sizes)
        for icon in m["icons"]:
            self.assertFalse(icon["src"].startswith(("/", "http")), "icons must be relative")
            got, h, _ = request(self.base + "/" + icon["src"])
            self.assertEqual(got, 200)
            self.assertEqual(h["Content-Type"], icon["type"])
            self.assertIn(icon["purpose"], ("any", "any maskable"))

    def test_png_routes_are_real_pngs_of_the_right_size(self):
        for path, size in (("/icon-192.png", 192), ("/icon-512.png", 512),
                           ("/apple-touch-icon.png", 180)):
            with self.subTest(path=path):
                status, headers, body = request(self.base + path)
                self.assertEqual((status, headers["Content-Type"]), (200, "image/png"))
                self.assertEqual(body[:8], b"\x89PNG\r\n\x1a\n")
                length, kind = struct.unpack(">I4s", body[8:16])
                self.assertEqual((length, kind), (13, b"IHDR"))
                self.assertEqual(struct.unpack(">II", body[16:24]), (size, size))
                self.assertEqual(body[-12:-8], b"\x00\x00\x00\x00")
                self.assertEqual(body[-8:-4], b"IEND")

    def test_embedded_pngs_stay_small(self):
        total = sum(len("".join(v)) for v in pikneo._ICON_PNG_B64.values())
        self.assertLess(total, 120_000)

    def test_svg_is_well_formed_and_uses_the_dashboards_mascot(self):
        status, headers, body = request(self.base + "/icon.svg")
        self.assertEqual((status, headers["Content-Type"]), (200, "image/svg+xml"))
        root = ET.fromstring(body)
        self.assertTrue(root.tag.endswith("svg"))
        self.assertEqual(root.get("viewBox"), "0 0 100 100")
        # The same shapes as the tab icon: if the page's mascot changes, so must this.
        self.assertIn(pikneo._MASCOT_SHAPES,
                      (ROOT / "dashboard.html").read_text(encoding="utf-8"))

    def test_page_head_links_the_app(self):
        page = (ROOT / "dashboard.html").read_text(encoding="utf-8")
        head = page[:page.index("</head>")]
        for needle in ('<link rel="manifest" href="manifest.webmanifest">',
                       '<link rel="apple-touch-icon" href="apple-touch-icon.png">',
                       'name="apple-mobile-web-app-capable" content="yes"',
                       'media="(prefers-color-scheme: dark)"', "viewport-fit=cover"):
            self.assertIn(needle, head)
        self.assertIn("env(safe-area-inset-bottom)", page)
        self.assertNotIn("serviceWorker", page)


if __name__ == "__main__":
    unittest.main()


class DocsClockTests(unittest.TestCase):
    def test_the_examples_do_not_depend_on_todays_date(self):
        """The generator pins time.time(); anything reading the real date
        instead made the committed file go stale when the month changed."""
        from unittest import mock
        import pikneo as module
        first = module.api_docs_markdown()
        real = module.datetime

        class Later(real):
            @classmethod
            def now(cls, tz=None):
                return real(2031, 3, 9, 4, 5, 6) if tz is None else real(2031, 3, 9, 4, 5, 6, tzinfo=tz)

        with mock.patch.object(module, "datetime", Later):
            self.assertEqual(module.api_docs_markdown(), first)
        # Equal is not enough: two dates outside the seeded month agree on
        # zeros. The pinned month must be the one the demo history covers.
        month = json.loads(module._doc_examples()["GET /api/now"])["totals"]["month"]
        self.assertGreater(month["kwh"], 1.0)
