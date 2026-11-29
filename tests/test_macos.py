"""The experimental macOS (Apple Silicon) readers.

Run from the repository root:  python3 -m unittest discover -s tests

The IOReport and mach calls cannot run on Linux CI, so the logic around them is
tested with fakes everywhere, and a few live tests run only on an arm64 Mac.
The command outputs below were captured on an M1 Pro running macOS 15.7, with
MAC addresses, IP addresses, the battery id and home paths replaced.
"""
import os
import platform
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import powermon  # noqa: E402
from powermon import (MacCpu, MacGpu, MacNet, ioreport_watts, parse_netstat,  # noqa: E402
                      parse_pmset, parse_ps_top)

LIVE = sys.platform == "darwin" and platform.machine() == "arm64"

PMSET_AC = """Now drawing from 'AC Power'
 -InternalBattery-0 (id=1234567)\t100%; charged; 0:00 remaining present: true
"""
# Same format, written by hand: the test machine could not be unplugged.
PMSET_BATTERY = """Now drawing from 'Battery Power'
 -InternalBattery-0 (id=1234567)\t87%; discharging; 5:12 remaining present: true
"""
NETSTAT = """Name       Mtu   Network       Address            Ipkts Ierrs     Ibytes    Opkts Oerrs     Obytes  Coll
lo0        16384 <Link#1>                       6648248     0 3240621379  6648248     0 3240621379     0
lo0        16384 127           127.0.0.1        6648248     - 3240621379  6648248     - 3240621379     -
gif0*      1280  <Link#2>                             0     0          0        0     0          0     0
utun0      1500  <Link#16>                            0     0          0        1     0         80     0
en0        1500  <Link#14>   02:00:00:00:00:01 155245861     0 138532951033 250519396     0 284572034079     0
en0        1500  192.0.2       192.0.2.10      155245861     - 138532951033 250519396     - 284572034079     -
awdl0      1500  <Link#18>   02:00:00:00:00:02    36316     0   32791609   105670     0   15032768     0
"""
PS = """ %CPU COMM
 13.7 claude bg-spare
  7.6 /bin/zsh
  3.0 /Users/user/Library/Developer/CoreSimulator/Devices/X/data/Containers/Bundle/Application/Y/Expo Go.app/Expo Go
  2.7 /usr/libexec/diskimagesiod
"""
# The one-second deltas seen at idle on the M1 Pro, abridged.
M1PRO = {"EACC_CPU": ("mJ", 67), "PACC0_CPU": ("mJ", 389), "PACC1_CPU": ("mJ", 0),
         "PACC0_CPU0": ("mJ", 140), "EACC_CPM": ("mJ", 19), "PCPUDTL0e": ("mJ", 89),
         "CPU Energy": ("mJ", 456), "GPU0": ("mJ", 0), "GPU SRAM0": ("mJ", 0),
         "ANE0": ("mJ", 0), "DRAM0": ("mJ", 371), "DCS0": ("mJ", 341), "AMCC0": ("mJ", 215),
         "PCIe Port 0 Energy": ("uJ", 0), "GPU Energy": ("nJ", 0)}


def cfg():
    return powermon.load_config(Path("/nonexistent.toml"), overrides=False)


class FakeHost:
    def __init__(self):
        self.ticks = [(100, 1000), (150, 1100)]

    def cpu_ticks(self):
        return self.ticks.pop(0) if self.ticks else None

    def gpu_util(self):
        return 12.0

    def chip(self):
        return "Apple M9 Test"


class FakeIOReport:
    """read() replays a script: a (channels, dt) tuple, None, or an exception."""

    def __init__(self, *script):
        self.script = [None, *script]          # the first read primes

    def read(self, now):
        item = self.script.pop(0) if self.script else None
        if isinstance(item, Exception):
            raise item
        return item


class IOReportMappingTests(unittest.TestCase):
    def test_units_are_converted_to_joules(self):
        for unit, value in (("mJ", 2000), ("uJ", 2_000_000), ("µJ", 2_000_000), ("nJ", 2_000_000_000)):
            self.assertAlmostEqual(ioreport_watts({"CPU Energy": (unit, value)}, 2.0)["cpu"], 1.0)

    def test_the_aggregate_wins_and_its_parts_are_not_added(self):
        w = ioreport_watts(M1PRO, 1.0)
        self.assertAlmostEqual(w["cpu"], 0.456)       # not 0.456 + clusters + cores
        self.assertAlmostEqual(w["dram"], 0.371)      # DCS/AMCC left to the baseline
        self.assertEqual(w["gpu"], 0.0)
        self.assertEqual(w["ane"], 0.0)

    def test_without_the_aggregate_the_clusters_are_summed_not_the_cores(self):
        channels = {k: v for k, v in M1PRO.items() if k not in ("CPU Energy", "GPU Energy")}
        channels["GPU0"] = ("mJ", 500)
        w = ioreport_watts(channels, 0.5)
        self.assertAlmostEqual(w["cpu"], (67 + 389 + 0) / 1000 / 0.5)
        self.assertAlmostEqual(w["gpu"], 1.0)

    def test_missing_unknown_or_bad_channels_are_none_not_zero(self):
        w = ioreport_watts({"Mystery": ("mJ", 5), "CPU Energy": ("kWh", 5), "DRAM0": ("mJ", -3)}, 1.0)
        self.assertEqual(w, {"cpu": None, "gpu": None, "ane": None, "dram": None})

    def test_watts_are_energy_over_the_steady_interval(self):
        self.assertAlmostEqual(ioreport_watts({"GPU Energy": ("nJ", 27_000_000_000)}, 2.0)["gpu"], 13.5)
        self.assertIsNone(ioreport_watts(M1PRO, 0.0))
        self.assertIsNone(ioreport_watts(M1PRO, -1.0))


class MacReaderTests(unittest.TestCase):
    def test_cpu_term_is_cpu_plus_ane_plus_dram_and_gpu_reads_the_same_sample(self):
        cpu = MacCpu(cfg(), FakeHost(), FakeIOReport((M1PRO, 1.0)))
        self.assertEqual(cpu.source, "ioreport")
        self.assertAlmostEqual(cpu.power(5.0, 10.0), 0.456 + 0.371)
        gpu = MacGpu(cfg(), cpu, FakeHost()).sample()
        self.assertEqual((gpu["power_w"], gpu["name"], gpu["util"]), (0.0, "Apple M9 Test GPU", 12.0))
        self.assertIsNone(gpu["mem_total"])
        self.assertIsNone(gpu["temp"])

    def test_a_failed_sample_makes_the_gpu_unknown_and_repeats_raise_an_issue(self):
        cpu = MacCpu(cfg(), FakeHost(), FakeIOReport(None, RuntimeError("boom"), None, (M1PRO, 1.0)))
        gpu = MacGpu(cfg(), cpu, FakeHost())
        for _ in range(3):
            self.assertIsInstance(cpu.power(0.0, 1.0), float)   # the estimate; never raises
            self.assertIsNone(cpu.watts)
            self.assertEqual(gpu.sample(), {"present": True, "error": True})
        with mock.patch.object(cpu, "on_battery", return_value=False):
            self.assertIn("ioreport_failing", {i["code"] for i in cpu.health_issues()})
            cpu.power(0.0, 1.0)
            self.assertNotIn("ioreport_failing", {i["code"] for i in cpu.health_issues()})
        self.assertEqual(gpu.sample()["power_w"], 0.0)

    def test_an_unavailable_ioreport_falls_back_to_the_estimate(self):
        with mock.patch.object(powermon, "IOReport", side_effect=OSError("no library")):
            cpu = MacCpu(cfg(), FakeHost())
        self.assertEqual(cpu.source, "estimated")
        self.assertEqual(MacGpu(cfg(), cpu, FakeHost()).sample().get("error"), True)

    def test_utilisation_from_tick_deltas(self):
        cpu = MacCpu(cfg(), FakeHost(), FakeIOReport())
        self.assertEqual(cpu.util(), 0.0)
        self.assertAlmostEqual(cpu.util(), 50.0)
        self.assertEqual(cpu.util(), 0.0)      # unreadable: CpuReader's value

    def test_battery_state_is_cached(self):
        cpu = MacCpu(cfg(), FakeHost(), FakeIOReport())
        with mock.patch.object(powermon, "_run_text", return_value=PMSET_BATTERY) as run:
            self.assertTrue(cpu.on_battery())
            self.assertTrue(cpu.power_fields()["on_battery"])
            self.assertIn("on_battery", {i["code"] for i in cpu.health_issues()})
        self.assertEqual(run.call_count, 1)

    def test_network_rates_and_unknowns(self):
        outputs = [NETSTAT, NETSTAT.replace("138532951033", "138533951033"), ""]
        net = MacNet(run=lambda args: outputs.pop(0))
        self.assertEqual(net.sample(1.0), {"rx_mbps": None, "tx_mbps": None})
        self.assertAlmostEqual(net.sample(2.0)["rx_mbps"], 8.0)
        self.assertEqual(net.sample(3.0), {"rx_mbps": None, "tx_mbps": None})


class ParserTests(unittest.TestCase):
    def test_pmset(self):
        self.assertIs(parse_pmset(PMSET_AC), False)
        self.assertIs(parse_pmset(PMSET_BATTERY), True)
        self.assertIsNone(parse_pmset("Now drawing from 'UPS Power'"))
        self.assertIsNone(parse_pmset(""))

    def test_netstat_sums_link_rows_without_loopback(self):
        self.assertEqual(parse_netstat(NETSTAT), (138532951033 + 32791609, 80 + 284572034079 + 15032768))
        self.assertIsNone(parse_netstat(""))
        self.assertIsNone(parse_netstat(NETSTAT.replace("32791609", "garbage")))

    def test_ps(self):
        self.assertEqual(parse_ps_top(PS), "Busiest process: claude bg-spare, 14 % of a core.")
        self.assertEqual(parse_ps_top(PS.replace(" 13.7 claude bg-spare\n", "")),
                         "Busiest process: zsh, 8 % of a core.")
        self.assertEqual(parse_ps_top(" %CPU COMM\n  0.0 idle\n"), "")
        self.assertEqual(parse_ps_top(""), "")


class PlatformSelectionTests(unittest.TestCase):
    def test_linux_gets_the_default_readers(self):
        with mock.patch.object(powermon, "IS_APPLE_SILICON", False), \
                mock.patch.object(powermon, "mac_readers") as mac:
            self.assertEqual(powermon.platform_readers(cfg()), {})
        mac.assert_not_called()

    def test_apple_silicon_gets_the_mac_readers(self):
        with mock.patch.object(powermon, "IS_APPLE_SILICON", True), \
                mock.patch.object(powermon, "mac_readers", return_value={"demo": False}) as mac:
            self.assertEqual(powermon.platform_readers(cfg()), {"demo": False})
        mac.assert_called_once()

    def test_an_intel_mac_is_refused_clearly(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "c.toml"
            conf.write_text(f'[sampling]\ndb = "{tmp}/p.db"\n')
            with mock.patch.object(sys, "platform", "darwin"), \
                    mock.patch.object(powermon, "IS_APPLE_SILICON", False), \
                    mock.patch.object(sys, "argv", ["powermon.py", str(conf)]), \
                    mock.patch("sys.stderr") as err:
                self.assertEqual(powermon.main(), 2)
            self.assertIn("Intel Macs are not supported", "".join(c.args[0] for c in err.write.call_args_list))
            self.assertFalse((Path(tmp) / "p.db").exists())


@unittest.skipUnless(LIVE, "needs an Apple Silicon Mac")
class LiveTests(unittest.TestCase):
    def test_real_readers_give_plausible_numbers(self):
        readers = powermon.mac_readers(cfg())
        cpu, gpu = readers["cpu"], readers["gpu"]
        cpu.util()
        cpu.power(0.0, powermon.steady_clock())
        time.sleep(1)
        cpu_w = cpu.power(cpu.util(), powermon.steady_clock())
        self.assertEqual(cpu.source, "ioreport")
        self.assertIsNotNone(cpu.watts)
        self.assertTrue(0 < cpu_w < 150, cpu_w)
        self.assertGreaterEqual(gpu.sample()["power_w"], 0)
        self.assertGreater(readers["system"]["mem"]()["total_gib"], 1.0)
        self.assertGreater(readers["system"]["uptime"](), 0)

    def test_real_monitor_serves_ioreport_power_and_books_energy(self):
        with tempfile.TemporaryDirectory() as tmp:
            c = cfg()
            store = powermon.Store(Path(tmp) / "p.db")
            try:
                monitor = powermon.Monitor(c, store, **powermon.mac_readers(c))
                for _ in range(3):
                    monitor.sample_once()
                    time.sleep(0.5)
                now = powermon.now_payload(monitor, store, c)
                self.assertFalse(now["meta"]["demo"])
                self.assertEqual(now["power"]["source"], "ioreport")
                self.assertIn(now["power"]["on_battery"], (True, False, None))
                for key in ("total_w", "cpu_w", "gpu_w", "other_w"):
                    self.assertIsNotNone(now["power"][key], key)
                self.assertTrue(now["gpu"]["present"])
                self.assertIn("wall_estimated_macos", {i["code"] for i in now["health"]["issues"]})
                wh = store.query("SELECT SUM(wh) AS wh FROM hourly")[0]["wh"]
                self.assertGreater(wh or 0, 0)
                monitor.stop()
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
