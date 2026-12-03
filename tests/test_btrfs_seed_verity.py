"""Host-side coverage for the btrfs seed fs-verity qualification (issue #395).

The QEMU run itself (scripts/btrfs-seed-verity-qemu.sh on a Dakota kernel) is
the real gate and runs in btrfs-seed-verity.yml. These tests pin the parts a
host can run: the verdict read from the guest's serial log, the fs-verity
ioctl helper Dakota needs because it ships no fsverity binary, and the probe's
fallback to that helper.
"""

import contextlib
import fcntl
import importlib.util
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).parent.parent / "scripts"
QEMU = SCRIPTS / "btrfs-seed-verity-qemu.sh"
PROBE = SCRIPTS / "btrfs-verity-probe.sh"

spec = importlib.util.spec_from_file_location("fsverity_helper", SCRIPTS / "fsverity.py")
fsverity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fsverity)

CORRUPTED = (
    "[   17.5] fs-verity (loop0, inode 258): FILE CORRUPTED! pos=2228224, level=-1, "
    "want_hash=sha512:ae, real_hash=sha512:74\r\n"
)


def verdict(log_text):
    with tempfile.TemporaryDirectory() as t:
        log = Path(t) / "serial.log"
        log.write_text(log_text)
        return subprocess.run([str(QEMU), "--verdict", str(log)], capture_output=True, text=True)


class Verdict(unittest.TestCase):
    def test_pass_is_qualified(self):
        r = verdict("STAGE target: fs-verity errors logged=0\r\nBTRFS_SEED_VERITY: PASS kernel=7.4.1\r\n")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("QUALIFIED", r.stdout)

    def test_fail_is_not_qualified(self):
        r = verdict(CORRUPTED + "BTRFS_SEED_VERITY: FAIL stages=written,seed kernel=7.3.7\r\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("stages=written,seed", r.stdout)

    def test_failed_migration_step_is_not_qualified(self):
        r = verdict("BTRFS_SEED_VERITY: ERROR step failed: btrfs device remove /dev/loop0 /mnt kernel=7.4.1\r\n")
        self.assertEqual(r.returncode, 1)

    def test_kernel_error_overrides_a_guest_pass(self):
        # The serial log is the second witness: a guest that missed the kernel's
        # message must not turn it into a pass.
        r = verdict(CORRUPTED + "BTRFS_SEED_VERITY: PASS kernel=7.3.7\r\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("FILE CORRUPTED", r.stdout)

    def test_guest_that_never_finished_has_no_verdict(self):
        r = verdict("[    6.7] Kernel panic - not syncing: VFS: Unable to mount root fs\r\n")
        self.assertEqual(r.returncode, 3)

    def test_verdict_found_mid_line(self):
        # Kernel messages share the serial console and can land mid-line.
        r = verdict("[   53.0] reboot: Power downBTRFS_SEED_VERITY: PASS kernel=7.4.1\r\n")
        self.assertEqual(r.returncode, 0, r.stdout)


class FsverityHelper(unittest.TestCase):
    @staticmethod
    def _ioc(direction, nr, size):
        # include/uapi/asm-generic/ioctl.h: dir:2 size:14 type:8 nr:8
        return direction << 30 | size << 16 | ord("f") << 8 | nr

    def test_ioctl_numbers_match_the_uapi(self):
        self.assertEqual(fsverity.ENABLE_ARG.size, 128)
        self.assertEqual(fsverity.FS_IOC_ENABLE_VERITY, self._ioc(1, 133, fsverity.ENABLE_ARG.size))
        self.assertEqual(fsverity.FS_IOC_MEASURE_VERITY, self._ioc(3, 134, fsverity.DIGEST_HEADER.size))

    def test_enable_arg_layout(self):
        arg = fsverity.enable_arg("sha512")
        self.assertEqual(len(arg), 128)
        version, alg, block_size, salt_size = fsverity.ENABLE_ARG.unpack(arg)[:4]
        self.assertEqual((version, alg, block_size, salt_size), (1, 2, 4096, 0))

    def test_measure_prints_like_fsverity_utils(self):
        digest = bytes(range(64))

        def fake_ioctl(fd, request, buf, mutate):
            self.assertEqual(request, fsverity.FS_IOC_MEASURE_VERITY)
            fsverity.DIGEST_HEADER.pack_into(buf, 0, 2, 64)
            buf[4:68] = digest
            return 0

        with tempfile.NamedTemporaryFile() as f, mock.patch.object(fcntl, "ioctl", fake_ioctl):
            self.assertEqual(fsverity.measure(f.name), "sha512:" + digest.hex())

    def _fake_enable(self, calls, error=None):
        def fake_ioctl(fd, request, arg):
            flags = fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE
            calls.append((flags, request, arg))
            if error:
                raise error
            return 0
        return fake_ioctl

    def test_enable_opens_read_only_and_sends_the_enable_arg(self):
        # The kernel refuses FS_IOC_ENABLE_VERITY on a file open for writing.
        calls = []
        with tempfile.NamedTemporaryFile() as f, \
                mock.patch.object(fcntl, "ioctl", self._fake_enable(calls)):
            fsverity.enable(f.name, "sha512")
        self.assertEqual(calls, [(os.O_RDONLY, fsverity.FS_IOC_ENABLE_VERITY, fsverity.enable_arg("sha512"))])

    def test_enable_closes_the_file_when_the_ioctl_fails(self):
        calls = []
        with tempfile.NamedTemporaryFile() as f, \
                mock.patch.object(fcntl, "ioctl", self._fake_enable(calls, OSError(95, "Operation not supported"))), \
                mock.patch.object(os, "close", wraps=os.close) as close:
            with self.assertRaises(OSError):
                fsverity.enable(f.name, "sha256")
        self.assertEqual(len(calls), 1)
        close.assert_called_once()

    def test_main_enable_uses_the_requested_hash_and_defaults_to_sha256(self):
        with mock.patch.object(fsverity, "enable") as enable:
            self.assertEqual(fsverity.main(["enable", "/f"]), 0)
            self.assertEqual(fsverity.main(["enable", "--hash-alg=sha512", "/g"]), 0)
        self.assertEqual(enable.call_args_list, [mock.call("/f", "sha256"), mock.call("/g", "sha512")])

    def test_main_enable_failure_exits_1_with_a_message(self):
        err = io.StringIO()
        with mock.patch.object(fsverity, "enable", side_effect=OSError(95, "Operation not supported")), \
                contextlib.redirect_stderr(err):
            self.assertEqual(fsverity.main(["enable", "/f"]), 1)
        self.assertIn("fsverity.py: enable:", err.getvalue())

    def test_main_rejects_an_unknown_hash(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            fsverity.main(["enable", "--hash-alg=md5", "/f"])
        self.assertEqual(cm.exception.code, 2)

    def test_main_measure_prints_one_line_per_file(self):
        # btrfs-seed-verity-check.sh compares these lines stage to stage with cmp.
        out = io.StringIO()
        with mock.patch.object(fsverity, "measure", side_effect=lambda p: f"sha512:{p[-1]}0"), \
                contextlib.redirect_stdout(out):
            self.assertEqual(fsverity.main(["measure", "/a", "/b"]), 0)
        self.assertEqual(out.getvalue(), "sha512:a0 /a\nsha512:b0 /b\n")

    def test_measure_names_an_unknown_algorithm(self):
        def fake_ioctl(fd, request, buf, mutate):
            fsverity.DIGEST_HEADER.pack_into(buf, 0, 9, 2)
            buf[4:6] = b"\xab\xcd"
            return 0

        with tempfile.NamedTemporaryFile() as f, mock.patch.object(fcntl, "ioctl", fake_ioctl):
            self.assertEqual(fsverity.measure(f.name), "alg9:abcd")

    def test_file_without_verity_is_an_error_not_a_traceback(self):
        with tempfile.NamedTemporaryFile() as f:
            r = subprocess.run(["python3", str(SCRIPTS / "fsverity.py"), "measure", f.name],
                               capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("fsverity.py: measure:", r.stderr)
        self.assertNotIn("Traceback", r.stderr)


class ProbeWithoutFsverityBinary(unittest.TestCase):
    def test_probe_falls_back_to_the_helper(self):
        # Dakota has no fsverity binary: PATH here holds only the tools the probe
        # needs, so it must reach the helper through python3.
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            bin_ = t / "bin"
            bin_.mkdir()
            for tool in ("bash", "seq", "sync", "mktemp", "dd", "grep", "rm", "dirname", "sleep", "uname"):
                (bin_ / tool).symlink_to(shutil.which(tool))
            calls = t / "calls"
            stubs = {
                "findmnt": '#!/bin/sh\ncase "$*" in *FSTYPE*) echo btrfs;; *) echo rw,compress=zstd:1;; esac\n',
                "dmesg": "#!/bin/sh\nexit 0\n",
                "python3": f'#!/bin/sh\necho "$*" >> {calls}\n[ "$2" = measure ] && echo "sha256:ab $3"\nexit 0\n',
            }
            for name, body in stubs.items():
                (bin_ / name).write_text(body)
                (bin_ / name).chmod(0o755)
            target = t / "mnt"
            target.mkdir()
            env = {"PATH": str(bin_), "DROP_CACHES": str(t / "drop_caches"), "VERITY_LOG_WAIT": "0"}
            r = subprocess.run([str(bin_ / "bash"), str(PROBE), str(target)], env=env,
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            helper = str(SCRIPTS / "fsverity.py")
            lines = calls.read_text().splitlines()
            self.assertTrue(lines[0].startswith(f"{helper} enable --hash-alg=sha256 "), lines)
            self.assertTrue(lines[1].startswith(f"{helper} measure "), lines)


if __name__ == "__main__":
    unittest.main()
