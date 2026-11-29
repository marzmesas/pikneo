"""Idle-draw alert: one push per episode, an urgent reminder, one all-clear.

Run from the repository root:  python3 -m unittest discover -s tests
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import sqlite3  # noqa: E402
import tempfile  # noqa: E402
from datetime import datetime  # noqa: E402

import time  # noqa: E402

from powermon import (BudgetAlert, IdleAlert, Notifier, Store,  # noqa: E402
                      ThresholdAlert, hour_floor)


def make(**overrides):
    alerts = {"idle_w": 130, "after_min": 10, "remind_min": 60,
              "ntfy_url": "https://ntfy.example/topic", **overrides}
    sent = []
    cfg = {"alerts": alerts}
    notifier = Notifier(cfg, send=lambda url, title, body, priority, tags:
                        sent.append((title, priority)))
    return IdleAlert(cfg, notifier), sent


def feed(alert, start, seconds, watts, busy=False, step=2):
    """Samples every `step` s for `seconds`; returns (end time, last state)."""
    state, t = None, start
    while t < start + seconds:
        state = alert.observe(t, watts, busy)
        t += step
    return t, state


class IdleAlertTests(unittest.TestCase):
    def test_this_mornings_episode(self):
        # 103 W idle, then 174 W with the GPU idle for three hours, then back.
        alert, sent = make()
        t, state = feed(alert, 0, 600, 103)
        self.assertEqual((sent, state["active"]), ([], False))
        t, state = feed(alert, t, 3 * 3600, 174)
        self.assertTrue(state["active"])
        self.assertEqual([p for _, p in sent], ["default", "urgent"])
        t, state = feed(alert, t, 120, 103)
        self.assertFalse(state["active"])
        self.assertEqual([p for _, p in sent], ["default", "urgent", "low"])
        self.assertIn("back to 103 W", sent[-1][0])

    def test_short_spike_is_ignored(self):
        alert, sent = make()
        t, _ = feed(alert, 0, 300, 205)
        feed(alert, t, 600, 103)
        self.assertEqual(sent, [])

    def test_training_is_not_an_alert(self):
        alert, sent = make()
        feed(alert, 0, 7200, 420, busy=True)
        self.assertEqual(sent, [])

    def test_brief_dip_does_not_restart_the_clock_or_clear(self):
        alert, sent = make()
        t, _ = feed(alert, 0, 500, 174)
        t, _ = feed(alert, t, 20, 103)          # shorter than CLEAR_S
        t, state = feed(alert, t, 200, 174)
        self.assertTrue(state["active"])
        self.assertEqual(len(sent), 1)

    def test_off_by_default_and_bad_url_never_sends(self):
        alert, sent = make(idle_w=0)
        feed(alert, 0, 7200, 500)
        self.assertEqual(sent, [])
        alert, sent = make(ntfy_url="file:///etc/passwd")
        _, state = feed(alert, 0, 7200, 500)
        self.assertEqual(sent, [])
        self.assertTrue(state["active"])        # still shown in /api/now

    def test_unknown_wall_power_is_not_over(self):
        alert, sent = make()
        feed(alert, 0, 7200, None)
        self.assertEqual(sent, [])



class TopProcessTests(unittest.TestCase):
    def test_names_the_process_that_used_the_most_cpu_in_the_window(self):
        import os
        import tempfile
        from powermon import top_cpu_process

        def stat(pid, name, ticks):
            folder = Path(tmp) / str(pid)
            folder.mkdir(exist_ok=True)
            # A name with spaces and brackets, as the kernel really writes them.
            (folder / "stat").write_text(
                f"{pid} ({name}) S 1 1 1 0 -1 0 0 0 0 0 {ticks} 0 0 0 20 0 1 0 0 0 0\n")

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "meminfo").write_text("")          # non-pid entries are skipped
            stat(10, "old hog", 900_000)                     # busy long ago, quiet now
            stat(20, "gnome-shell (x)", 100)

            def spin(_):
                stat(20, "gnome-shell (x)", 100 + os.sysconf("SC_CLK_TCK") // 2)

            text = top_cpu_process(window=1.0, proc=Path(tmp), sleep=spin)
        self.assertEqual(text, "Busiest process: gnome-shell (x), 50 % of a core.")

    def test_detail_is_only_computed_when_a_push_goes_out(self):
        alert, sent = make()
        calls = []
        for t in range(0, 1200, 2):
            alert.observe(t, 174, False, lambda: calls.append(t) or "")
        self.assertEqual((len(sent), len(calls)), (1, 1))


def notifier(**overrides):
    """A Notifier recording what each channel receives."""
    ntfy, hook = [], []
    cfg = {"alerts": {"ntfy_url": "https://ntfy.example/t", "webhook_url": "", **overrides}}
    n = Notifier(cfg, send=lambda url, title, body, prio, tags: ntfy.append((url, title, prio)),
                 post=lambda url, payload: hook.append((url, payload)))
    return n, ntfy, hook


class NotifierTests(unittest.TestCase):
    def test_webhook_payload_shape(self):
        n, ntfy, hook = notifier(webhook_url="https://hooks.example/x")
        n.push("disk", "box disk 91 %", " full ", "default", "warning")
        (url, payload), = hook
        self.assertEqual(url, "https://hooks.example/x")
        self.assertEqual(payload, {"title": "powermon: box disk 91 %", "message": "full",
                                   "priority": "default", "tags": "warning",
                                   "host": n.host, "kind": "disk"})

    def test_both_channels_receive_a_push(self):
        n, ntfy, hook = notifier(webhook_url="https://hooks.example/x")
        n.push("idle", "t", "b", "urgent", "x")
        self.assertEqual((len(ntfy), len(hook)), (1, 1))

    def test_webhook_only_and_non_http_refused(self):
        n, ntfy, hook = notifier(ntfy_url="", webhook_url="https://hooks.example/x")
        n.push("idle", "t", "b", "low", "x")
        self.assertEqual((len(ntfy), len(hook)), (0, 1))
        n, ntfy, hook = notifier(ntfy_url="file:///etc/passwd", webhook_url="ftp://h/x")
        n.push("idle", "t", "b", "low", "x")
        self.assertEqual((ntfy, hook), ([], []))

    def test_webhook_failure_is_dropped(self):
        from unittest import mock
        import powermon
        import time
        with mock.patch.object(powermon.urllib.request, "urlopen", side_effect=OSError("down")):
            powermon.webhook_send("https://hooks.example/x", {"a": 1})   # must not raise
            time.sleep(0.1)


def threshold(limit=80, after_s=300):
    n, ntfy, hook = notifier()
    return ThresholdAlert("gpu_temp", "GPU temperature", " C", limit, after_s, n), ntfy


def run(alert, start, seconds, value, step=2):
    t, state = start, None
    while t < start + seconds:
        state = alert.observe(t, value)
        t += step
    return t, state


class ThresholdAlertTests(unittest.TestCase):
    def test_trips_only_after_the_dwell_pushes_once_clears_once(self):
        alert, sent = threshold()
        t, state = run(alert, 0, 290, 90)
        self.assertEqual((sent, state), ([], False))
        t, state = run(alert, t, 600, 90)
        self.assertTrue(state)
        self.assertEqual(len(sent), 1)
        self.assertEqual(alert.entry()["kind"], "gpu_temp")
        t, state = run(alert, t, 30, 60)           # shorter than CLEAR_S
        self.assertTrue(state)
        t, state = run(alert, t, 120, 60)
        self.assertFalse(state)
        self.assertEqual([p for _, _, p in sent], ["default", "low"])
        self.assertIsNone(alert.entry())

    def test_short_excursion_is_ignored(self):
        alert, sent = threshold()
        t, _ = run(alert, 0, 200, 95)
        run(alert, t, 600, 60)
        self.assertEqual(sent, [])

    def test_unknown_reading_neither_trips_nor_clears(self):
        alert, sent = threshold()
        run(alert, 0, 3600, None)
        self.assertEqual(sent, [])
        t, state = run(alert, 0, 400, 90)
        self.assertTrue(state)
        t, state = run(alert, t, 3600, None)       # sensor lost while hot
        self.assertTrue(state)
        self.assertEqual(len(sent), 1)

    def test_disk_trips_immediately_and_zero_limit_is_off(self):
        n, ntfy, _ = notifier()
        disk = ThresholdAlert("disk", "Disk usage", " %", 90, 0, n)
        self.assertFalse(disk.observe(0, 89))
        self.assertTrue(disk.observe(2, 91))
        self.assertEqual(len(ntfy), 1)
        off = ThresholdAlert("disk", "Disk usage", " %", 0, 0, n)
        self.assertFalse(off.observe(0, 100))
        self.assertEqual(len(ntfy), 1)


class BudgetAlertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "p.db")
        self.cost = 0.0
        self.n, self.ntfy, _ = notifier()

    def tearDown(self):
        self.tmp.cleanup()

    def alert(self, budget=50):
        return BudgetAlert(budget, "EUR", self.store, self.n, lambda when: self.cost)

    def test_fires_once_per_month_and_again_next_month(self):
        a = self.alert()
        jan = datetime(2026, 1, 10, 12).timestamp()
        a.observe(jan)
        self.cost = 60
        a.observe(jan + 100)                       # inside the 5-minute window: not checked
        self.assertEqual(len(self.ntfy), 0)
        a.observe(jan + 400)
        a.observe(jan + 4000)
        self.assertEqual(len(self.ntfy), 1)
        self.assertEqual(a.entry(jan + 4000)["kind"], "budget")
        feb = datetime(2026, 2, 2, 12).timestamp()
        self.assertIsNone(a.entry(feb))
        a.observe(feb)
        self.assertEqual(len(self.ntfy), 2)

    def test_restart_in_the_same_month_does_not_resend(self):
        jan = datetime(2026, 1, 10, 12).timestamp()
        self.cost = 60
        self.alert().observe(jan)
        again = self.alert()                       # a fresh process, same database
        again.observe(jan + 3600)
        self.assertEqual(len(self.ntfy), 1)
        self.assertIsNotNone(again.entry(jan + 3600))

    def test_a_failed_marker_write_delays_the_push_rather_than_losing_it(self):
        jan = datetime(2026, 1, 10, 12).timestamp()
        self.cost = 60
        a = self.alert()
        real = self.store.set_budget_alert

        def full(*_):
            raise sqlite3.OperationalError("database or disk is full")
        self.store.set_budget_alert = full
        with self.assertRaises(sqlite3.OperationalError):
            a.observe(jan)
        self.assertEqual(self.ntfy, [])
        self.assertIsNone(a.entry(jan))
        self.store.set_budget_alert = real
        a.observe(jan + 400)                       # the next check retries
        self.assertEqual(len(self.ntfy), 1)
        self.assertEqual(self.store.query("SELECT month FROM budget_alert")[0][0], "2026-01")

    def test_under_budget_and_off(self):
        jan = datetime(2026, 1, 10, 12).timestamp()
        self.cost = 40
        self.alert().observe(jan)
        self.cost = 1000
        self.alert(budget=0).observe(jan + 4000)
        self.assertEqual(self.ntfy, [])


class SelfTuningTests(unittest.TestCase):
    """alerts.idle_auto: the limit is the median idle hour plus a margin."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "p.db")
        self.t0 = hour_floor(time.time())   # the current hour starts here

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def hour(self, back, watts, busy=False, secs=3600, complete=True):
        start = self.t0 - back * 3600
        w = {"total": watts, "cpu": 0.0, "gpu": 0.0, "other": watts}
        self.store.add_energy(start, start + secs, w, busy, 0.2, complete)

    def idle_hours(self, n, watts=100.0, first=1):
        for back in range(first, first + n):
            self.hour(back, watts)

    def alert(self, **overrides):
        sent = []
        cfg = {"alerts": {"idle_w": 130, "after_min": 10, "remind_min": 60, "ntfy_url": "",
                          "idle_auto": True, "idle_margin_pct": 25, **overrides}}
        return IdleAlert(cfg, Notifier(cfg), self.store), sent

    def test_learning_needs_24_idle_hours_and_stays_off(self):
        self.idle_hours(23)
        alert, _ = self.alert()
        state = alert.observe(self.t0 + 60, 500, False)
        self.assertEqual((state["threshold_w"], state["auto"]), (None, True))
        self.assertEqual(state["learning"], {"have": 23, "need": 24})
        feed(alert, self.t0 + 60, 7200, 500)   # far above any guess: still no alert
        self.assertFalse(alert.entry())

    def test_margin_applies_to_the_median(self):
        self.idle_hours(24, 100.0)
        for margin, want in ((25, 125.0), (50, 150.0)):
            alert, _ = self.alert(idle_margin_pct=margin)
            state = alert.observe(self.t0 + 60, 90, False)
            self.assertAlmostEqual(state["threshold_w"], want)
            self.assertIsNone(state["learning"])

    def test_busy_partial_and_unmeasured_hours_are_excluded(self):
        self.idle_hours(23)
        self.hour(24, 100.0, busy=True)                 # training
        self.hour(25, 100.0, secs=3000)                 # under 3300 s measured
        self.hour(26, 100.0, secs=1800)
        self.hour(26 + 0, 0.0, complete=False)          # same hour, 1 h unmeasured
        self.hour(27, 100.0, secs=3000, complete=False) # missing time
        alert, _ = self.alert()
        self.assertEqual(alert.learned(self.t0 + 60), (23, None))
        self.hour(28, 100.0)
        alert, _ = self.alert()
        self.assertEqual(alert.learned(self.t0 + 60)[0], 24)

    def test_median_ignores_a_few_spiky_hours(self):
        self.idle_hours(21, 100.0)
        for back in (22, 23, 24):
            self.hour(back, 400.0)
        alert, _ = self.alert()
        self.assertAlmostEqual(alert.learned(self.t0 + 60)[1], 100.0)

    def test_old_hours_fall_out_of_the_window(self):
        self.idle_hours(24, 100.0, first=14 * 24 + 1)
        alert, _ = self.alert()
        self.assertEqual(alert.learned(self.t0 + 60)[0], 0)

    def test_recomputed_at_most_once_an_hour(self):
        self.idle_hours(24, 100.0)
        alert, _ = self.alert()
        alert.learned(self.t0 + 60)
        self.store.execute("DELETE FROM hourly")
        self.assertEqual(alert.learned(self.t0 + 3000)[0], 24)      # cached
        self.assertEqual(alert.learned(self.t0 + 60 + 3600)[0], 0)  # an hour later

    def test_an_alert_episode_does_not_raise_the_learned_level(self):
        self.idle_hours(24, 100.0)
        alert, sent = self.alert(after_min=1)
        t, state = feed(alert, self.t0 + 10, 2.5 * 3600, 150, step=30)
        self.assertTrue(state["active"])
        for back in (0, -1, -2):                  # the sampler records those hours at 150 W
            self.hour(back, 150.0)
        later = self.t0 + 3 * 3600 + 10
        self.assertEqual(alert.learned(later), (24, 100.0))
        # Control: an alert that never saw the episode counts the three hours.
        naive, _ = self.alert()
        self.assertEqual(naive.learned(later)[0], 27)

    def test_the_learned_level_survives_a_settings_change(self):
        from powermon import DEFAULTS, Monitor, build_policies
        self.idle_hours(24, 100.0)
        cfg = {k: dict(v) for k, v in DEFAULTS.items()}
        cfg["alerts"].update(idle_auto=True)
        holder = type("M", (), {"cfg": {}, "apply_settings": Monitor.apply_settings})()
        holder.apply_settings(cfg, build_policies(cfg, self.store))
        holder.alert.observe(self.t0 + 60, 90, False)
        holder.alert._tainted.add(123)
        learned = holder.alert._learned
        cfg2 = {k: dict(v) for k, v in cfg.items()}
        cfg2["alerts"]["idle_margin_pct"] = 50.0
        holder.apply_settings(cfg2, build_policies(cfg2, self.store))
        self.assertEqual((holder.alert._tainted, holder.alert._learned), ({123}, learned))
        self.assertAlmostEqual(holder.alert.threshold(self.t0 + 61), 150.0)

    def test_auto_off_behaves_as_before(self):
        self.idle_hours(24, 100.0)
        alert, sent = self.alert(idle_auto=False, ntfy_url="")
        state = alert.observe(self.t0, 120, False)
        self.assertEqual((state["threshold_w"], state["auto"], state["learning"]),
                         (130.0, False, None))
        state = alert.observe(self.t0 + 1, 120, False)
        self.assertFalse(state["active"])
        _, state = feed(alert, self.t0 + 2, 700, 140)
        self.assertTrue(state["active"])
        # Manual limit 0 = off, and says so.
        off, _ = self.alert(idle_auto=False, idle_w=0)
        self.assertEqual(off.observe(self.t0, 500, False)["threshold_w"], None)

    def test_now_payload_fields_in_each_state(self):
        from powermon import build_demo
        with tempfile.TemporaryDirectory() as tmp:
            monitor = build_demo(Path(tmp))
            alert = monitor.latest["alert"]
            self.assertTrue(alert["auto"])
            self.assertIsNone(alert["learning"])             # the seeded history is enough
            self.assertGreater(alert["threshold_w"], 100)
            self.assertEqual(set(alert), {"active", "since", "threshold_w", "auto", "learning"})
            monitor.store.execute("DELETE FROM hourly")
            monitor.alert._learned = None
            alert = monitor.alert.observe(time.time(), 100, False)
            self.assertEqual((alert["threshold_w"], alert["learning"]),
                             (None, {"have": 0, "need": 24}))
            monitor.store.close()


if __name__ == "__main__":
    unittest.main()
