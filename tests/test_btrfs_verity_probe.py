"""Executed coverage for scripts/btrfs-verity-probe.sh (issue #395).

findmnt, fsverity and dmesg are stubbed on PATH so the decision logic runs for
real on any host.
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).parent.parent / "scripts" / "btrfs-verity-probe.sh"


def run(fstype="btrfs", opts="rw,compress=zstd:1", enable_rc=0, corrupt=False, dmesg_rc=0):
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        bin_ = t / "bin"
        bin_.mkdir()
        target = t / "mnt"
        target.mkdir()
        stubs = {
            "findmnt": f'#!/bin/sh\ncase "$*" in *FSTYPE*) echo {fstype};; *) echo {opts};; esac\n',
            "fsverity": f'#!/bin/sh\n[ "$1" = enable ] && exit {enable_rc}\necho "sha256:abc /f"\n',
            "dmesg": "#!/bin/sh\n"
            + ('[ -f "$STATE" ] && echo "FILE CORRUPTED"; touch "$STATE"\n' if corrupt else f"exit {dmesg_rc}\n"),
        }
        for name, body in stubs.items():
            p = bin_ / name
            p.write_text(body)
            p.chmod(0o755)
        env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "STATE": str(t / "state"),
               "DROP_CACHES": str(t / "drop_caches"), "VERITY_LOG_WAIT": "0"}
        return subprocess.run([str(SCRIPT), str(target)], env=env, capture_output=True, text=True)


class BtrfsVerityProbe(unittest.TestCase):
    def test_usage(self):
        r = subprocess.run([str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)

    def test_pass(self):
        r = run()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("PASS", r.stdout)

    def test_not_btrfs(self):
        self.assertEqual(run(fstype="ext4").returncode, 1)

    def test_enable_failure_is_failure(self):
        self.assertEqual(run(enable_rc=1).returncode, 1)

    def test_new_corruption_message_fails(self):
        r = run(corrupt=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("254e15591ee4", r.stderr)

    def test_unreadable_kernel_log_fails(self):
        self.assertEqual(run(dmesg_rc=1).returncode, 1)

    def test_warns_without_compress(self):
        self.assertIn("compress", run(opts="rw").stderr)


if __name__ == "__main__":
    unittest.main()
