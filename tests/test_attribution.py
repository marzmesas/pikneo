"""Who ran a GPU job, and in what: cgroup, uid and command-line resolution over a fake /proc.

Run from the repository root:  python3 -m unittest discover -s tests
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from powermon import (  # noqa: E402
    CMD_MAX, Attribution, container_id, container_label, mask_cmdline, proc_start,
    proc_user, resolve_process)

CID = "0123456789abcdef" * 4          # 64 hex
STAT = "%d (my (proc) x) S 1 1 1 0 -1 4194560 100 0 0 0 1 1 0 0 20 0 1 0 %d 1000 100 18446744073709551615"


class FakeProc:
    """A /proc and a Docker directory in a temp dir."""

    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "proc"
        self.docker = Path(tmp.name) / "docker"
        self.root.mkdir()

    def add(self, pid, uid=0, cgroup="0::/\n", cmdline=b"python\0train.py\0", start=500):
        d = self.root / str(pid)
        d.mkdir(exist_ok=True)
        (d / "status").write_text(f"Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        (d / "cgroup").write_text(cgroup)
        (d / "cmdline").write_bytes(cmdline)
        (d / "stat").write_text(STAT % (pid, start))
        return d


class CgroupTests(unittest.TestCase):
    def test_every_form_gives_the_id(self):
        forms = [
            f"12:cpu,cpuacct:/docker/{CID}\n",                                   # v1 docker
            f"0::/system.slice/docker-{CID}.scope\n",                            # v2 docker
            f"0::/machine.slice/libpod-{CID}.scope\n",                           # podman
            f"0::/kubepods.slice/kubepods-burstable.slice/cri-containerd-{CID}.scope\n",
            f"11:memory:/kubepods/burstable/pod1234/{CID}\n",                    # v1 kubernetes
            f"0::/kubepods.slice/kubepods-pod1.slice/crio-{CID}.scope\n",
        ]
        for text in forms:
            self.assertEqual(container_id(text), CID, text)

    def test_a_plain_process_is_not_in_a_container(self):
        for text in ("0::/user.slice/user-1000.slice/session-3.scope\n", "0::/\n", "",
                     "12:cpu:/system.slice/ssh.service\n", "0::/docker/short\n"):
            self.assertIsNone(container_id(text), text)

    def test_name_from_docker_config_else_short_id(self):
        fake = FakeProc(self)
        self.assertEqual(container_label(CID, fake.docker), CID[:12])          # unreadable
        (fake.docker / CID).mkdir(parents=True)
        (fake.docker / CID / "config.v2.json").write_text(json.dumps({"Name": "/trainer"}))
        self.assertEqual(container_label(CID, fake.docker), "trainer")
        (fake.docker / CID / "config.v2.json").write_text("not json")
        self.assertEqual(container_label(CID, fake.docker), CID[:12])


class CmdlineTests(unittest.TestCase):
    def test_plain_command(self):
        self.assertEqual(mask_cmdline(b"python\0train.py\0--config\0x.yaml\0"),
                         "python train.py --config x.yaml")

    def test_secrets_are_masked(self):
        raw = (b"p\0--lr\0--epochs\0--token\0abc123\0--password=hunter2\0--api-key\0k1\0--key\0k2\0"
               b"HF_TOKEN=zzz\0DB_PASSWORD=p\0MY_SECRET=s\0API_KEY=q\0")
        out = mask_cmdline(raw)
        for leaked in ("abc123", "hunter2", "k1", "k2", "zzz", "=p", "=s", "=q"):
            self.assertNotIn(leaked, out)
        self.assertIn("--token ***", out)
        self.assertIn("HF_TOKEN=***", out)
        self.assertIn("--lr --epochs", out)

    def test_trimmed_to_the_limit_and_clean(self):
        out = mask_cmdline(b"python\0" + b"a" * 500 + b"\0")
        self.assertEqual(len(out), CMD_MAX)
        self.assertTrue(out.endswith("…"))
        self.assertEqual(mask_cmdline(b"a\0b\x07c\0"), "a b c")

    def test_empty_is_none(self):
        self.assertIsNone(mask_cmdline(b""))
        self.assertIsNone(mask_cmdline(b"\0\0"))


class ResolveTests(unittest.TestCase):
    def test_uid_to_name_and_numeric_fallback(self):
        fake = FakeProc(self)
        fake.add(10, uid=0)
        fake.add(11, uid=4242424)               # no such user
        self.assertEqual(proc_user(10, fake.root), "root")
        self.assertEqual(proc_user(11, fake.root), "4242424")

    def test_start_time_survives_parentheses_in_the_name(self):
        fake = FakeProc(self)
        fake.add(10, start=777)
        self.assertEqual(proc_start(10, fake.root), 777)

    def test_full_resolution(self):
        fake = FakeProc(self)
        fake.add(10, uid=0, cgroup=f"0::/system.slice/docker-{CID}.scope\n")
        info = resolve_process(10, fake.root, fake.docker)
        self.assertEqual(info, {"user": "root", "container": CID[:12], "cmd": "python train.py"})

    def test_a_vanished_pid_is_all_none_and_does_not_raise(self):
        fake = FakeProc(self)
        self.assertEqual(resolve_process(999, fake.root, fake.docker),
                         {"user": None, "container": None, "cmd": None})
        self.assertIsNone(proc_start(999, fake.root))

    def test_a_partly_unreadable_process_keeps_what_it_can(self):
        fake = FakeProc(self)
        d = fake.add(10)
        (d / "cmdline").unlink()
        info = resolve_process(10, fake.root, fake.docker)
        self.assertEqual(info["user"], "root")
        self.assertIsNone(info["cmd"])


class CacheTests(unittest.TestCase):
    def test_resolved_once_per_pid_and_start_time(self):
        fake = FakeProc(self)
        d = fake.add(10, start=500)
        att = Attribution(True, fake.root, fake.docker)
        procs = [{"pid": "10", "name": "python", "mem_mib": 1}]
        self.assertEqual(att.annotate(procs)[0]["cmd"], "python train.py")
        (d / "cmdline").write_bytes(b"changed\0")
        self.assertEqual(att.annotate(procs)[0]["cmd"], "python train.py")     # from the cache
        fake.add(10, cmdline=b"reused\0", start=900)                           # same pid, new process
        self.assertEqual(att.annotate(procs)[0]["cmd"], "reused")

    def test_a_vanished_process_is_retried_not_remembered(self):
        fake = FakeProc(self)
        att = Attribution(True, fake.root, fake.docker)
        procs = [{"pid": "10", "name": "python"}]
        self.assertIsNone(att.annotate(procs)[0]["user"])
        self.assertEqual(att.cache, {})
        fake.add(10)
        self.assertEqual(att.annotate(procs)[0]["user"], "root")

    def test_cache_drops_gone_pids_and_is_capped(self):
        fake = FakeProc(self)
        for pid in range(1, 400):
            fake.add(pid, start=pid)
        att = Attribution(True, fake.root, fake.docker)
        att.annotate([{"pid": str(p)} for p in range(1, 400)])
        self.assertLessEqual(len(att.cache), Attribution.MAX)
        att.annotate([{"pid": "5"}])
        self.assertEqual(list(att.cache), [(5, 5)])

    def test_record_commands_off_returns_no_cmd(self):
        fake = FakeProc(self)
        fake.add(10)
        out = Attribution(False, fake.root, fake.docker).annotate([{"pid": "10"}])[0]
        self.assertIsNone(out["cmd"])
        self.assertEqual(out["user"], "root")

    def test_a_bad_pid_value_does_not_raise(self):
        att = Attribution(True, Path("/nonexistent"))
        self.assertEqual(att.annotate([{"pid": "x"}, {"name": "n"}])[1]["user"], None)


if __name__ == "__main__":
    unittest.main()
