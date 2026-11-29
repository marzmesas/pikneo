"""When to run: the price outlook, the cheapest window, the routes and the client.

Run from the repository root:  python3 -m unittest discover -s tests
No network: every dynamic price here comes from an injected fetcher.
"""
import argparse
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import random
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import powermon  # noqa: E402
from powermon import (Handler, Store, Tariff, build_demo, plan_window,  # noqa: E402
                      price_outlook, prices_payload, typical_job)

_loader = importlib.machinery.SourceFileLoader("pwr", str(ROOT / "pwr"))
pwr = importlib.util.module_from_spec(importlib.util.spec_from_loader("pwr", _loader))
_loader.exec_module(pwr)

ANSI = re.compile(r"\x1b\[[0-9;]*m")
DAY = "0-8=0.09, 8-10=0.14, 10-14=0.20, 14-18=0.14, 18-22=0.20, 22-24=0.14"
CFG = {"tariff": {"currency": "EUR", "symbol": "€"}}
HANDLER_STATE = ("monitor", "store", "cfg", "cfg_path", "keys", "trusted_proxies",
                 "throttle", "tls", "peers")


def tariff(fetch=None, **overrides):
    return Tariff({"tariff": {"mode": "flat", "rate": 0.15, **overrides}}, fetch=fetch)


def at(*when):
    return datetime(*when).timestamp()


def utc(*when):
    return datetime(*when, tzinfo=timezone.utc).timestamp()


def cost(segs, start, hours, watts):
    """Reference: the job's energy cost by direct overlap, independent of plan_window."""
    end = start + hours * 3600
    return sum(max(0.0, min(e, end) - max(s, start)) * r for s, e, r in segs) / 3600 * watts / 1000


class Berlin(unittest.TestCase):
    """Every outlook test runs in one fixed zone, restored afterwards."""

    def setUp(self):
        saved = os.environ.get("TZ")
        os.environ["TZ"] = "Europe/Berlin"
        time.tzset()

        def restore():
            if saved is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = saved
            time.tzset()
        self.addCleanup(restore)

    def outlook(self, t, now, hours):
        return [(s["start"], s["end"], s["rate"]) for s in price_outlook(t, now, hours)["segments"]]

    def assertShared(self, t, segs, now, hours):
        """Contiguous from now to the end, merged, and each rate is what billing charges."""
        self.assertEqual(segs[0][0], now)
        for (a, b, r), (c, _, q) in zip(segs, segs[1:]):
            self.assertEqual(b, c)
            self.assertNotEqual(r, q)
        for s, e, r in segs:
            self.assertLess(s, e)
            for ts in (s, (s + e) / 2, e - 1):
                self.assertEqual(t.rate_at(ts), r, (s, e, ts))


class OutlookTests(Berlin):
    def test_flat_is_one_segment_that_does_not_vary(self):
        now = at(2026, 11, 19, 12, 7)
        out = price_outlook(tariff(tax_pct=10), now, 36)
        self.assertEqual(out["segments"], [{"start": now, "end": now + 36 * 3600, "rate": 0.15 * 1.1}])
        self.assertFalse(out["varies"])
        self.assertIsNone(out["known_until"])
        self.assertAlmostEqual(out["current_rate"], 0.165)

    def test_none_is_empty_not_an_error(self):
        out = price_outlook(tariff(mode="none"), 1000.0, 36)
        self.assertEqual((out["mode"], out["segments"], out["current_rate"], out["min"]),
                         ("none", [], None, None))

    def test_tou_across_the_weekday_to_weekend_boundary(self):
        t = tariff(mode="tou", tou_weekday=DAY, tou_weekend="0-24=0.09")
        now = at(2026, 11, 20, 20, 30)                  # Friday evening
        segs = self.outlook(t, now, 12)
        self.assertEqual(segs, [(now, at(2026, 11, 20, 22), 0.20),
                                (at(2026, 11, 20, 22), at(2026, 11, 21), 0.14),
                                (at(2026, 11, 21), now + 12 * 3600, 0.09)])
        self.assertShared(t, segs, now, 12)
        out = price_outlook(t, now, 12)
        self.assertTrue(out["varies"])
        self.assertEqual(out["min"], {"start": at(2026, 11, 21), "end": now + 12 * 3600, "rate": 0.09})
        self.assertEqual(out["max"]["rate"], 0.20)

    def test_tou_holiday_is_priced_as_a_weekend(self):
        t = tariff(mode="tou", tou_weekday=DAY, tou_weekend="0-24=0.09", tou_holidays="2026-12-08")
        now = at(2026, 12, 7, 23)                      # Monday 23:00, Tuesday a holiday
        segs = self.outlook(t, now, 36)
        self.assertEqual(segs, [(now, at(2026, 12, 8), 0.14),
                                # the holiday, merged with Wednesday's night band
                                (at(2026, 12, 8), at(2026, 12, 9, 8), 0.09),
                                (at(2026, 12, 9, 8), at(2026, 12, 9, 10), 0.14),
                                (at(2026, 12, 9, 10), now + 36 * 3600, 0.20)])
        self.assertShared(t, segs, now, 36)

    BANDS = "0-2=0.10, 2-3=0.30, 3-24=0.20"

    def test_tou_on_the_fall_back_day(self):
        t = tariff(mode="tou", tou_weekday=self.BANDS)
        now = utc(2026, 10, 24, 20)                    # 22:00 CEST, the evening before
        segs = self.outlook(t, now, 10)
        self.assertEqual(segs, [(now, utc(2026, 10, 24, 22), 0.20),             # to 00:00 CEST
                                (utc(2026, 10, 24, 22), utc(2026, 10, 25, 0), 0.10),
                                # 02:00 CEST to 03:00 CET: the band's hour, twice over
                                (utc(2026, 10, 25, 0), utc(2026, 10, 25, 2), 0.30),
                                (utc(2026, 10, 25, 2), now + 10 * 3600, 0.20)])
        self.assertShared(t, segs, now, 10)

    def test_tou_on_the_spring_forward_day(self):
        t = tariff(mode="tou", tou_weekday=self.BANDS)
        now = utc(2026, 3, 28, 21)                     # 22:00 CET
        segs = self.outlook(t, now, 10)
        self.assertEqual(segs, [(now, utc(2026, 3, 28, 23), 0.20),
                                (utc(2026, 3, 28, 23), utc(2026, 3, 29, 1), 0.10),   # 00:00-02:00 CET
                                (utc(2026, 3, 29, 1), now + 10 * 3600, 0.20)])       # 03:00 CEST on
        self.assertNotIn(0.30, [r for _, _, r in segs])
        self.assertShared(t, segs, now, 10)

    def test_tou_boundaries_off_the_hour_and_a_gap_billed_at_rate(self):
        t = tariff(mode="tou", tou_weekday="7.25-9.5=0.30, 9.5-20=0.25", tax_pct=19)
        now = at(2026, 11, 19, 6, 59, 30)
        segs = self.outlook(t, now, 24)
        self.assertEqual([s for s, _, _ in segs][1:4],
                         [at(2026, 11, 19, 7, 15), at(2026, 11, 19, 9, 30), at(2026, 11, 19, 20)])
        self.assertAlmostEqual(segs[0][2], 0.15 * 1.19)                     # outside the schedule
        self.assertShared(t, segs, now, 24)


class DynamicOutlookTests(Berlin):
    def dynamic(self, points, **kw):
        t = tariff(mode="dynamic", dynamic_source="energy-charts", dynamic_zone="DE-LU",
                   fetch=lambda ts: points, **kw)
        t._tried = 1e12                                # no background fetch from the tests
        t.load(0)
        return t

    def test_quarter_hours_end_where_publication_ends(self):
        start = at(2026, 11, 19, 10)
        raw = {start + 900 * i: 0.05 + (i % 7) / 100 for i in range(4 * 14)}   # to 24:00
        t = self.dynamic(raw, dynamic_scale=1.1, dynamic_surcharge=0.18, tax_pct=19)
        now = start + 3 * 900 + 100
        out = price_outlook(t, now, 36)
        segs = [(s["start"], s["end"], s["rate"]) for s in out["segments"]]
        self.assertEqual(out["known_until"], at(2026, 11, 20))
        self.assertEqual(segs[-1][1], at(2026, 11, 20))                  # nothing past it
        self.assertTrue(out["varies"])
        self.assertFalse(out["fallback"])
        self.assertAlmostEqual(segs[0][2], ((0.05 + 3 / 100) * 1.1 + 0.18) * 1.19)
        self.assertShared(t, segs, now, 36)
        self.assertEqual(t.rate_at(at(2026, 11, 20) + 1), t.flat_rate)   # and billing agrees

    def test_known_beyond_the_window_is_clipped_but_reported(self):
        start = at(2026, 11, 19)
        t = self.dynamic({start + 3600 * i: 0.1 + (i % 3) / 10 for i in range(48)})
        now = start + 60
        out = price_outlook(t, now, 12)
        self.assertEqual(out["segments"][-1]["end"], now + 12 * 3600)
        self.assertEqual(out["known_until"], start + 48 * 3600)

    def test_a_gap_in_the_series_ends_the_outlook(self):
        start = at(2026, 11, 19)
        pts = {start + 3600 * i: 0.1 + i / 100 for i in range(10) if i != 5}
        out = price_outlook(self.dynamic(pts), start, 36)
        self.assertEqual(out["known_until"], start + 5 * 3600)
        self.assertEqual(out["segments"][-1]["end"], start + 5 * 3600)

    def test_fallback_claims_nothing_about_the_future(self):
        t = tariff(mode="dynamic", dynamic_source="pvpc", tax_pct=10)
        t._tried = 1e12
        out = price_outlook(t, at(2026, 11, 19, 12), 36)
        self.assertTrue(out["fallback"])
        self.assertEqual(out["segments"], [])
        self.assertIsNone(out["known_until"])
        self.assertAlmostEqual(out["current_rate"], 0.165)
        self.assertFalse(out["varies"])

    def test_a_now_only_source_has_no_outlook(self):
        t = tariff(mode="dynamic", dynamic_source="http", dynamic_url="http://ha.local/p",
                   fetch=lambda ts: {ts: 0.31})
        t._tried = 1e12
        t.load(1000.0)
        out = price_outlook(t, 1100.0, 36)
        self.assertEqual((out["segments"], out["known_until"], out["current_rate"]), ([], 1100.0, 0.31))

    def test_outlook_makes_no_request(self):
        t = tariff(mode="dynamic", dynamic_source="pvpc",
                   fetch=lambda ts: self.fail("the outlook must not fetch"))
        price_outlook(t, at(2026, 11, 19, 12), 36)
        time.sleep(0.05)

    def test_tomorrow_is_fetched_once_published_with_backoff(self):
        today = at(2026, 11, 19)
        tomorrow = at(2026, 11, 20)
        calls, done = [], threading.Event()

        def fetch(ts):
            calls.append(ts)
            done.set()
            if len(calls) == 1:
                return {today + 3600 * i: 0.20 for i in range(24)}
            if len(calls) == 2:
                raise OSError("not published yet")
            return {tomorrow + 3600 * i: 0.10 for i in range(24)}
        t = tariff(mode="dynamic", dynamic_source="pvpc", fetch=fetch)
        t.load(today)
        t._tried = today                              # as if that load was the miss's

        def ask(ts, expect=False):
            done.clear()
            n = len(calls)
            with contextlib.redirect_stderr(io.StringIO()):
                t.rate_at(ts)
                if done.wait(5 if expect else 0.2):
                    time.sleep(0.05)                  # let load() finish merging
            return calls[n:]
        self.assertEqual(ask(today + 3 * 3600), [])               # 21 h of prices left
        self.assertEqual(ask(today + 13 * 3600, True), [tomorrow])      # under 12 h: try for tomorrow
        self.assertEqual(ask(today + 13 * 3600 + 600), [])        # not every sample
        self.assertEqual(ask(today + 13 * 3600 + 1800, True), [tomorrow])   # 30 min later, it is there
        out = price_outlook(t, today + 14 * 3600, 36)
        self.assertEqual(out["known_until"], tomorrow + 86400)
        self.assertEqual(t.rate_at(tomorrow + 60), 0.10)          # midnight needs no fetch


class PlanTests(unittest.TestCase):
    SEGS = [(0, 3600, 0.30), (3600, 7200, 0.10), (7200, 10800, 0.20)]

    def test_hand_computed_optimum(self):
        p = plan_window(self.SEGS, 0, 1, 1000)
        self.assertIsNone(p["reason"])
        self.assertEqual(p["kwh"], 1.0)
        self.assertAlmostEqual(p["start_now"]["cost"], 0.30)
        self.assertEqual((p["best"]["start"], p["best"]["end"]), (3600, 7200))
        self.assertAlmostEqual(p["best"]["cost"], 0.10)
        self.assertEqual(p["worst"]["start"], 0)
        self.assertAlmostEqual(p["saving"], 0.20)
        self.assertEqual(p["saving_pct"], 66.7)
        self.assertTrue(p["energy_only"])
        self.assertIn("standing charge", p["note"])

    def test_optimum_that_ends_on_a_boundary(self):
        segs = [(0, 7200, 0.15), (7200, 10800, 0.10), (10800, 21600, 0.40)]
        p = plan_window(segs, 0, 1.5, 1000)
        self.assertEqual((p["best"]["start"], p["best"]["end"]), (5400, 10800))   # starts mid-segment
        self.assertAlmostEqual(p["best"]["cost"], 0.5 * 0.15 + 0.10)

    def test_ties_prefer_the_earliest_start(self):
        segs = [(0, 3600, 0.3), (3600, 7200, 0.1), (7200, 10800, 0.3), (10800, 14400, 0.1),
                (14400, 18000, 0.3)]
        self.assertEqual(plan_window(segs, 0, 1, 500)["best"]["start"], 3600)
        flat_floor = [(0, 3600, 0.3), (3600, 18000, 0.1)]
        self.assertEqual(plan_window(flat_floor, 0, 1, 500)["best"]["start"], 3600)

    def test_job_longer_than_the_outlook(self):
        p = plan_window(self.SEGS, 0, 4, 300)
        self.assertEqual(p["reason"], "outlook_too_short")
        self.assertIsNone(p["best"])
        self.assertIsNone(p["start_now"])
        self.assertEqual(plan_window([], 0, 1, 300)["reason"], "outlook_too_short")

    def test_flat_price(self):
        p = plan_window([(0, 86400, 0.25)], 0, 2, 400)
        self.assertEqual(p["reason"], "flat")
        self.assertIsNone(p["best"])
        self.assertAlmostEqual(p["start_now"]["cost"], 0.8 * 0.25)

    def test_within_and_deadline_limit_the_window(self):
        p = plan_window(self.SEGS, 0, 1, 1000, within=1.5)
        self.assertEqual((p["until"], p["best"]["start"]), (5400, 1800))
        self.assertAlmostEqual(p["best"]["cost"], 0.5 * 0.30 + 0.5 * 0.10)
        self.assertEqual(plan_window(self.SEGS, 0, 1, 1000, deadline=5400)["best"]["start"], 1800)
        self.assertEqual(plan_window(self.SEGS, 0, 1, 1000, deadline=9000)["best"]["start"], 3600)
        self.assertEqual(plan_window(self.SEGS, 0, 1, 1000, within=0.5)["reason"], "window_too_short")
        self.assertEqual(plan_window(self.SEGS, 0, 1, 1000, deadline=99999)["until"], 10800)

    def test_negative_prices(self):
        p = plan_window([(0, 3600, 0.2), (3600, 7200, -0.05), (7200, 10800, 0.1)], 0, 1, 1000)
        self.assertAlmostEqual(p["best"]["cost"], -0.05)
        self.assertAlmostEqual(p["saving"], 0.25)
        self.assertEqual(p["saving_pct"], 125.0)
        p = plan_window([(0, 3600, -0.1), (3600, 7200, -0.3)], 0, 1, 1000)
        self.assertAlmostEqual(p["best"]["cost"], -0.3)
        self.assertIsNone(p["saving_pct"])           # a percentage of a negative cost means nothing

    def test_quarter_hours_match_a_brute_force_search(self):
        rng = random.Random(4)
        for now in (0.0, 123.4):
            segs = [(max(now, 900.0 * i), 900.0 * (i + 1), round(rng.uniform(-0.05, 0.45), 4))
                    for i in range(96)]
            for hours in (0.25, 2.25, 7.1):
                p = plan_window(segs, now, hours, 650)
                latest = segs[-1][1] - hours * 3600
                grid = [now + k for k in range(0, int(latest - now) + 1, 30)] + [latest]
                brute = min(cost(segs, s, hours, 650) for s in grid)
                self.assertLessEqual(p["best"]["cost"], round(brute, 6) + 1e-6, (now, hours))
                self.assertAlmostEqual(p["best"]["cost"], cost(segs, p["best"]["start"], hours, 650), 6)
                self.assertAlmostEqual(p["start_now"]["cost"], cost(segs, now, hours, 650), 6)
                worst = max(cost(segs, s, hours, 650) for s in grid)
                self.assertGreaterEqual(p["worst"]["cost"], round(worst, 6) - 1e-6)

    def test_cost_scales_linearly_with_watts(self):
        a, b = plan_window(self.SEGS, 0, 1.5, 1000), plan_window(self.SEGS, 0, 1.5, 3000)
        self.assertEqual(a["best"]["start"], b["best"]["start"])
        self.assertAlmostEqual(b["best"]["cost"], 3 * a["best"]["cost"])
        self.assertAlmostEqual(b["start_now"]["cost"], 3 * a["start_now"]["cost"])
        self.assertAlmostEqual(b["kwh"], 4.5)


class TypicalJobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "p.db")
        self.addCleanup(self.store.close)

    def run_row(self, start, minutes, watts, end=True):
        secs = minutes * 60
        self.store.execute(
            "INSERT INTO runs (start_ts, end_ts, updated_ts, wh, cost, peak_w, secs_known, name)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (start, start + secs if end else None, start + secs, watts * secs / 3600, 0.0, watts,
             secs, "x"))

    def test_medians_of_recent_closed_runs_of_ten_minutes_or_more(self):
        self.run_row(1000, 60, 300)
        self.run_row(20000, 120, 400)
        self.assertIsNone(typical_job(self.store))            # two is not a habit
        self.run_row(30000, 5, 900)                          # too short to count
        self.run_row(40000, 600, 900, end=False)             # still open
        self.assertIsNone(typical_job(self.store))
        self.run_row(50000, 180, 500)
        self.assertEqual(typical_job(self.store), {"hours": 2.0, "watts": 400.0, "runs": 3})

    def test_only_the_last_twenty(self):
        for i in range(10):
            self.run_row(1000 + i * 10000, 600, 900)          # old and long
        for i in range(20):
            self.run_row(200000 + i * 10000, 30, 200)
        self.assertEqual(typical_job(self.store), {"hours": 0.5, "watts": 200.0, "runs": 20})


class RouteTests(unittest.TestCase):
    """The routes over a demo daemon, whose tariff is time of use."""

    @classmethod
    def setUpClass(cls):
        cls.saved = {k: getattr(Handler, k, None) for k in HANDLER_STATE}
        cls.tmp = tempfile.TemporaryDirectory()
        cls.monitor = build_demo(Path(cls.tmp.name))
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

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def test_outlook(self):
        code, d = self.get("/api/prices")
        self.assertEqual(code, 200)
        self.assertEqual((d["mode"], d["currency"], d["symbol"], d["varies"]), ("tou", "EUR", "€", True))
        segs = d["segments"]
        self.assertEqual(segs[0]["start"], d["now"])
        self.assertAlmostEqual(segs[-1]["end"], d["now"] + 36 * 3600)
        for a, b in zip(segs, segs[1:]):
            self.assertEqual(a["end"], b["start"])
        for s in segs:
            self.assertEqual(self.monitor.tariff.rate_at((s["start"] + s["end"]) / 2), s["rate"])
        self.assertGreaterEqual(d["typical"]["runs"], 3)
        self.assertLess(self.get("/api/prices?hours=72")[1]["segments"][-1]["end"] - d["now"],
                        72 * 3600 + 60)

    def test_plan(self):
        code, p = self.get("/api/prices/plan?hours=2.5&watts=420")
        self.assertEqual(code, 200)
        self.assertIsNone(p["reason"])
        self.assertGreaterEqual(p["best"]["start"], p["now"])
        self.assertLessEqual(p["best"]["cost"], p["start_now"]["cost"])
        self.assertTrue(p["energy_only"])
        self.assertEqual(p["symbol"], "€")
        deadline = round(time.time() + 7200)
        code, p = self.get(f"/api/prices/plan?hours=1&watts=100&deadline={deadline}")
        self.assertEqual(code, 200)
        self.assertEqual(p["until"], deadline)
        self.assertLessEqual(((p["best"] or p["start_now"])["end"]), deadline)

    def test_bad_parameters_are_400_with_a_reason(self):
        for path, words in (("/api/prices?hours=abc", "hours must be a number"),
                            ("/api/prices?hours=73", "between"),
                            ("/api/prices?hours=0", "between"),
                            ("/api/prices/plan?watts=300", "hours is required"),
                            ("/api/prices/plan?hours=2", "watts is required"),
                            ("/api/prices/plan?hours=0.1&watts=300", "hours must be between 0.25 and 72"),
                            ("/api/prices/plan?hours=2&watts=5", "watts must be between 10 and 20000"),
                            ("/api/prices/plan?hours=2&watts=nan", "watts"),
                            ("/api/prices/plan?hours=2&watts=300&within=inf", "within"),
                            ("/api/prices/plan?hours=2&watts=300&deadline=1000", "deadline is in the past")):
            code, d = self.get(path)
            self.assertEqual(code, 400, path)
            self.assertIn(words, d["error"], path)

    def test_no_tariff(self):
        t = Tariff({"tariff": {"mode": "none", "rate": 0.3}})
        p = prices_payload("/api/prices/plan", {"hours": ["2"], "watts": ["300"]}, t,
                           self.monitor.store, CFG, 1000.0)
        self.assertEqual((p["reason"], p["best"], p["start_now"]), ("no_tariff", None, None))


class WhenCheapTests(unittest.TestCase):
    NOW = 1_800_000_000.0

    def plan(self, best_in=None, reason=None, **extra):
        p = {"symbol": "€", "reason": reason, "hours": 2, "known_until": None,
             "start_now": {"start": self.NOW, "cost": 0.84}, "best": None}
        if best_in is not None:
            p["best"] = {"start": self.NOW + best_in, "cost": 0.51}
        p.update(extra)
        return p

    def decide(self, plan, max_wait_h=24):
        start, segs = pwr.when_to_start(plan, self.NOW, self.NOW + max_wait_h * 3600)
        return start, pwr.plain(segs)

    def test_waits_for_a_cheaper_start(self):
        start, text = self.decide(self.plan(best_in=3 * 3600 + 1200))
        self.assertEqual(start, self.NOW + 3 * 3600 + 1200)
        self.assertRegex(text, r"^pwr: waiting until (\w{3} )?\d\d:\d\d \(in 3 h 20 m\) to start: "
                               r"€0\.51 then versus €0\.84 now\.$")

    def test_every_doubt_starts_now(self):
        for plan, words in ((None, "could not get prices"),
                            (self.plan(reason="flat"), "does not vary"),
                            (self.plan(reason="no_tariff"), "no tariff"),
                            (self.plan(reason="outlook_too_short"), "no price outlook"),
                            (self.plan(reason="outlook_too_short", known_until=self.NOW + 3600),
                             "published until"),
                            (self.plan(reason="window_too_short"), "--within"),
                            (self.plan(best_in=10), "now is the cheapest"),
                            (self.plan(best_in=25 * 3600), "past --max-wait")):
            start, text = self.decide(plan)
            self.assertIsNone(start, words)
            self.assertIn(words, text)
            self.assertIn("now", text)
        self.assertIsNone(self.decide(self.plan(best_in=2 * 3600), max_wait_h=1)[0])

    def args(self, **kw):
        base = dict(hours=2.0, watts=300.0, within=None, max_wait=24.0, no_color=True,
                    color=False, host=None, url="http://x", token=None)
        base.update(kw)
        return argparse.Namespace(**base)

    def test_loop_replans_and_starts_when_the_plan_says_now(self):
        clock = [self.NOW]
        plans = [self.plan(best_in=3 * 3600), self.plan(best_in=3 * 3600 - 900), self.plan(best_in=0)]
        sleeps, paths = [], []

        def read(args, path="/api/now"):
            paths.append(path)
            p = plans.pop(0)
            if p["best"]:
                p["best"]["start"] = self.NOW + 3 * 3600 if len(plans) else clock[0]
            return p

        def sleep(s):
            sleeps.append(s)
            clock[0] += s
        err = io.StringIO()
        with mock.patch.object(pwr, "read", read), contextlib.redirect_stderr(err):
            pwr.wait_until_cheap(self.args(), sleep=sleep, now=lambda: clock[0])
        self.assertEqual(sleeps, [900.0, 900.0])               # re-checked every 15 minutes
        self.assertEqual(paths[0], "/api/prices/plan?hours=2&watts=300")
        self.assertIn("now is the cheapest", err.getvalue())
        self.assertEqual(err.getvalue().count("waiting until"), 1)   # said once, not every check

    def test_unreachable_server_starts_now_and_defaults_apply(self):
        paths = []

        def read(args, path="/api/now"):
            paths.append(path)
            raise urllib.error.URLError("refused")
        err = io.StringIO()
        with mock.patch.object(pwr, "read", read), contextlib.redirect_stderr(err):
            pwr.wait_until_cheap(self.args(hours=None, watts=None), sleep=self.fail)
        self.assertEqual(paths, ["/api/prices", "/api/prices/plan?hours=2&watts=300"])
        self.assertIn("could not get prices from powermon; starting now", err.getvalue())

    def main(self, *argv):
        calls = []
        with mock.patch.object(sys, "argv", ["pwr", *argv]), \
             mock.patch.object(pwr, "run_command", lambda a: calls.append(("run", list(a.command))) or 0), \
             mock.patch.object(pwr, "wait_until_cheap", lambda a: calls.append(("wait", a.hours, a.max_wait))):
            return pwr.main(), calls

    def test_plain_run_is_untouched(self):
        self.assertEqual(self.main("run", "--", "python", "train.py", "--hours", "3"),
                         (0, [("run", ["python", "train.py", "--hours", "3"])]))
        self.assertEqual(self.main("run", "make", "--", "x"), (0, [("run", ["make", "--", "x"])]))

    def test_when_cheap_waits_then_runs(self):
        self.assertEqual(self.main("run", "--when-cheap", "--hours", "3", "--", "make", "-j"),
                         (0, [("wait", 3.0, 24.0), ("run", ["make", "-j"])]))

    def test_ctrl_c_while_waiting_does_not_run(self):
        def interrupted(a):
            raise KeyboardInterrupt
        err = io.StringIO()
        with mock.patch.object(sys, "argv", ["pwr", "run", "--when-cheap", "--", "make"]), \
             mock.patch.object(pwr, "run_command", self.fail), \
             mock.patch.object(pwr, "wait_until_cheap", interrupted), contextlib.redirect_stderr(err):
            self.assertEqual(pwr.main(), 130)
        self.assertIn("the command was not run", err.getvalue())


class PricesRenderTests(unittest.TestCase):
    def payload(self):
        now = 1_800_000_000.0
        rates = [0.31, 0.22, -0.012, 0.38, 0.28, 0.25]
        segs = [{"start": now + i * 3600, "end": now + (i + 1) * 3600, "rate": r}
                for i, r in enumerate(rates)]
        return {"mode": "dynamic", "varies": True, "currency": "EUR", "symbol": "€", "now": now,
                "known_until": now + 6 * 3600, "current_rate": 0.31, "fallback": False,
                "segments": segs, "min": {"rate": -0.012, "start": segs[2]["start"]},
                "max": {"rate": 0.38, "start": segs[3]["start"]}}

    def test_fits_80_columns_and_marks_both_ends(self):
        for cols in (30, 64, 80, 200):
            for mode in (None, "256", "true"):
                text = pwr.render_prices(self.payload(), mode, cols)
                if mode is None:
                    self.assertNotIn("\x1b", text)
                for line in ANSI.sub("", text).splitlines():
                    self.assertLessEqual(len(line), 80, line)
        text = pwr.render_prices(self.payload(), None, 80)
        self.assertEqual(text.lower().count("cheapest"), 2)              # in the sentence and on its row
        self.assertIn("dearest", text)
        self.assertIn("Prices are published until", text)
        self.assertIn("€-0.012", text)

    def test_honest_when_little_is_known(self):
        d = self.payload()
        d.update(fallback=True, segments=[], varies=False, current_rate=0.3, known_until=None)
        self.assertIn("fallback", pwr.render_prices(d))
        d.update(mode="none", fallback=False)
        self.assertIn("No tariff", pwr.render_prices(d))


if __name__ == "__main__":
    unittest.main()


class NextDayFetchTimerTests(unittest.TestCase):
    def test_a_fresh_start_asks_for_tomorrow_without_waiting_out_todays_timer(self):
        """Found against the real source: today's fetch and the next-day fetch
        shared one timer, so a restart in the evening showed prices only to
        midnight for half an hour although tomorrow's were published."""
        import threading
        from unittest import mock
        asked = []

        def fetch(ts):
            day = int(ts // 86400) * 86400
            asked.append(day)
            return {float(day + h * 3600): 0.05 + h / 1000 for h in range(24)}

        now = 20000 * 86400 + 18 * 3600         # 18:00 UTC: six hours of today left
        cfg = powermon.load_config(powermon.Path("/nonexistent.toml"))
        cfg["tariff"].update(mode="dynamic", dynamic_source="energy-charts", dynamic_zone="DE-LU")
        tariff = powermon.Tariff(cfg, fetch=fetch)

        class Inline:                            # run the "thread" at once, in order
            def __init__(self, target, args, daemon): self.run = lambda: target(*args)
            def start(self): self.run()

        with mock.patch.object(threading, "Thread", Inline):
            tariff.rate_at(now)                  # miss: loads today
            tariff.rate_at(now + 2)              # the very next sample asks for tomorrow
        self.assertEqual(asked, [20000 * 86400, 20001 * 86400])
        self.assertGreater(tariff.outlook(now + 2, now + 40 * 3600)[-1][1], 20001 * 86400 + 20 * 3600)
