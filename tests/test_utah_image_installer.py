"""Utah's gnome-setup medium (image-installer/utah/), moved from projectbluefin/utah."""

import configparser
import contextlib
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import yaml

REPO = Path(__file__).resolve().parents[1]
ROOT = REPO / "image-installer/utah"
RAW = ROOT / "iso/raw"
WORKFLOW = REPO / ".github/workflows/utah-image-installer.yml"
POST_INSTALL = RAW / "src/usr/libexec/utah-sysinstall-post"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


medium = load("raw_medium", RAW / "medium.py")
raw_e2e = load("raw_e2e", RAW / "raw_e2e.py")
measure_medium = load("measure_medium", RAW / "measure_medium.py")
kernel_verity = load("kernel_verity", ROOT / "scripts/kernel_verity.py")

ENTRY = """title Fedora Linux 44 (Utah) (ostree:0)
version 1
options root=UUID=8f3e rw boot=UUID=1b2c rhgb quiet ostree=/ostree/boot.1/default/abc/0
linux /ostree/default-abc/vmlinuz-7.0
initrd /ostree/default-abc/initramfs-7.0.img
"""


class LiveEntryTests(unittest.TestCase):
    def test_live_entry_boots_read_only_with_the_live_karg_first(self):
        live = medium.live_entry(ENTRY, ["utah.live.debug"])
        self.assertIn("title Utah Live (try or install)\n", live)
        self.assertIn("version 1001\n", live)
        options = next(line for line in live.splitlines() if line.startswith("options "))
        words = options.split()[1:]
        self.assertNotIn("rw", words)
        self.assertEqual(words[-3:], ["ro", "utah.live", "utah.live.debug"])
        self.assertIn("rhgb", words)
        self.assertIn("linux /ostree/default-abc/vmlinuz-7.0\n", live)

    def test_live_entry_never_duplicates_the_karg(self):
        twice = medium.live_entry(medium.live_entry(ENTRY))
        self.assertEqual(twice.count("utah.live"), 1)

    def test_an_entry_without_options_is_rejected(self):
        with self.assertRaises(ValueError):
            medium.live_entry("title x\nversion 1\n")


class GrubenvTests(unittest.TestCase):
    def test_grubenv_is_one_padded_block_defaulting_to_the_live_entry(self):
        current = "# GRUB Environment Block\nboot_success=1\nsaved_entry=old\n" + "#" * 900
        env = medium.grubenv(current, "utah-live")
        self.assertEqual(len(env), medium.GRUBENV_SIZE)
        self.assertTrue(env.startswith(medium.GRUBENV_HEADER))
        body = [line for line in env.split("\n") if line and not line.startswith("#")]
        self.assertEqual(body, ["boot_success=1", "saved_entry=utah-live"])


# tesseract's transcripts of an early boot frame: shim's fallback as Post-Testing
# run 45918946265's 00-grub-menu.png showed it, and GRUB's menu on the medium
# as image-installer run 45935827310's debug/grub-probe.png showed it.
SHIM_FALLBACK_OCR = "Boot Option Restoration\n\nPress any key to stop system reset\n\nBooting in 2 seconds\n"
GRUB_MENU_OCR = ("GRUB version 2.12\n\nUtah Live (try or install)\nBluefin Wersion: test ing-20261127-2de3690)\n"
                 "UEFI Firmware Settings\n\nUse the 4 and ¥ keys to select uhich entry is highlighted.\n"
                 "Press enter to boot the selected 0S, \u201ce\u2019 to edit the conmands before booting or "
                 "\u201cc\u2019 for a command-line. ESC to return previous menu.\n")


class GrubMenuTests(unittest.TestCase):
    """Stage 1 proves firmware -> shim -> GRUB on the medium, not shim's fallback."""

    def test_grub_menu_frame_reads_as_grub(self):
        self.assertEqual(raw_e2e.boot_frame(GRUB_MENU_OCR), "grub")
        # tesseract may break the title across lines or change its case.
        self.assertEqual(raw_e2e.boot_frame(GRUB_MENU_OCR.replace("Utah Live", "UTAH\nLIVE")), "grub")

    def test_grub_menu_two_colour_frame_is_read_back(self):
        # Grey text on black: run 45935827310 skipped every GRUB frame as undrawn at 3 colours.
        w, h = 200, 100
        text = bytes(b for i in range(w * h) for b in ((0x98,) * 3 if i % 7 == 0 else (0,) * 3))
        with tempfile.TemporaryDirectory() as d:
            ppm = Path(d) / "grub.ppm"
            ppm.write_bytes(b"P6\n%d %d\n255\n" % (w, h) + text)
            self.assertTrue(raw_e2e.drawn(ppm, min_colors=raw_e2e.GRUB_MIN_COLORS))
            ppm.write_bytes(b"P6\n%d %d\n255\n" % (w, h) + bytes(3 * w * h))
            self.assertFalse(raw_e2e.drawn(ppm, min_colors=raw_e2e.GRUB_MIN_COLORS))

    def test_grub_shim_fallback_frame_reads_as_fallback(self):
        self.assertEqual(raw_e2e.boot_frame(SHIM_FALLBACK_OCR), "fallback")
        self.assertEqual(raw_e2e.boot_frame("Press any key to stop\nsystem reset\n"), "fallback")

    def test_grub_absent_from_firmware_or_kernel_frames(self):
        for ocr in ("", "TianoCore\n", GRUB_MENU_OCR.replace("Utah Live (try or install)\n", ""),
                    "[  OK  ] Started utah-live-root.service - Utah live root overlay.\n"):
            with self.subTest(ocr=ocr):
                self.assertEqual(raw_e2e.boot_frame(ocr), "other")

    def test_without_kvm_ci_fails_and_a_local_run_falls_back_to_tcg(self):
        # A vanished KVM grant made the candidate's installed VM run under TCG and
        # time out into emergency mode (run 45950837602); CI must say so up front.
        self.assertEqual(raw_e2e.accel_args(True, ci=True), ["-accel", "kvm", "-cpu", "host"])
        with self.assertRaisesRegex(raw_e2e.Fail, "/dev/kvm is not writable"):
            raw_e2e.accel_args(False, ci=True)
        with mock.patch.object(raw_e2e, "log") as log:
            self.assertEqual(raw_e2e.accel_args(False, ci=False), ["-accel", "tcg"])
        log.assert_called_once()

    def test_grub_live_text_is_the_live_entry_title(self):
        self.assertTrue(medium.LIVE_TITLE.lower().startswith(raw_e2e.GRUB_LIVE_TEXT))

    def test_grub_countdown_is_held_by_a_key_the_menu_ignores(self):
        # GRUB's menu maps these keys to moves, edits or a boot (normal/menu.c).
        self.assertNotIn(raw_e2e.GRUB_HOLD_KEY, ("ret", "esc", "e", "c", "v", "up", "down", "home", "end",
                                                 "pgup", "pgdn", "right"))

    def test_grub_build_drops_shim_fallback_from_the_medium_esp(self):
        build = (RAW / "build-raw-image.sh").read_text()
        delete = build.index("-iname fbx64.efi -print -delete")
        listing = build.index('tee "${EVIDENCE}/esp-files.txt"')
        self.assertLess(delete, listing)
        self.assertIn("grep -qix '/EFI/BOOT/fbx64.efi' \"${EVIDENCE}/esp-files.txt\"", build)
        self.assertIn('cp "${bootupd_state}" "${EVIDENCE}/bootupd-state.json"', build)

    def test_grub_build_drops_shim_fallback_from_bootupd_state(self):
        build = (RAW / "build-raw-image.sh").read_text()
        script = build.split("<<'EOF'\n", 1)[1].split("\nEOF\n", 1)[0]
        entry = {"size": 1, "sha512": "sha512:00"}
        state = {"installed": {"EFI": {"meta": {"version": "grub2-efi-x64-1:2.12-66.fc44,shim-x64-16.1-7"},
                                       "filetree": {"children": {"BOOT/BOOTX64.EFI": entry,
                                                                 "BOOT/fbx64.efi": entry,
                                                                 "fedora/shimx64.efi": entry}}}}}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bootupd-state.json"
            path.write_text(json.dumps(state))
            subprocess.run([sys.executable, "-", str(path)], input=script, text=True, check=True)
            children = json.loads(path.read_text())["installed"]["EFI"]["filetree"]["children"]
        self.assertEqual(sorted(children), ["BOOT/BOOTX64.EFI", "fedora/shimx64.efi"])


def eltorito_image(rba, platform=0xEF, boot=0x88):
    """The first 64 KiB of an image as systemd-repart --el-torito writes them:
    primary descriptor (block 16), El Torito boot record (17) naming the
    catalog at block 19, terminator (18), validation and initial entry (19)."""
    head = bytearray(medium.ISO9660_HEAD)
    block = 2048
    head[16 * block:16 * block + 7] = b"\x01CD001\x01"
    rec = 17 * block
    head[rec:rec + 7] = b"\x00CD001\x01"
    head[rec + 7:rec + 30] = b"EL TORITO SPECIFICATION"
    head[rec + 0x47:rec + 0x4B] = (19).to_bytes(4, "little")
    head[18 * block:18 * block + 7] = b"\xffCD001\x01"
    cat = 19 * block
    head[cat] = 1
    head[cat + 1] = platform
    head[cat + 30:cat + 32] = b"\x55\xaa"
    head[cat + 32] = boot
    head[cat + 40:cat + 44] = rba.to_bytes(4, "little")
    return bytes(head)


# tesseract's transcripts: systemd-boot's menu on the hybrid ISO, GRUB's menu
# on the raw medium (PR #1619), and a kernel console line naming a live unit.
SDBOOT_MENU_OCR = "Utah Live (try or install)\nReboot Into Firmware Interface\n\nBoot in 4s.\n"
GRUB_MENU_OCR_RAW = ("GNU GRUB version 2.12\n\nUtah Live (try or install)\nUEFI Firmware Settings\n\n"
                     "Use the * and v keys to select which entry is highlighted.\n")
LIVE_UNIT_OCR = "[  OK  ] Finished utah-live-root.service - Utah live: tmpfs overlay over the medium root.\n"
# What a CD-ROM boot of the hybrid ISO reported in a local VM: the loop device
# attached in the initrd names its backing device relative to the initrd's /dev.
CDROM_FACTS = {"loader": "systemd-boot 261.2-1.1.hum1", "loader_part_uuid": "82D819E3-81A7-4A05-A582-97E7ECCBE210",
               "root_part": "/dev/loop0p4", "root_disk": "/dev/loop0", "root_tran": "",
               "loop_backing": "/sr0", "loop_devices": "/dev/loop1:/ostree/deploy/default/deploy/b5fb.0/.ostree.cfs /dev/loop0:/sr0"}
USB_FACTS = {"loader": "systemd-boot 261.2-1.1.hum1", "loader_part_uuid": "80a68949-9ded-4b69-8867-c263b5e6e972",
             "root_part": "/dev/sda4", "root_disk": "/dev/sda", "root_tran": "usb",
             "loop_backing": "", "loop_devices": ""}


class HybridIsoTests(unittest.TestCase):
    """utah#1404: the raw medium as an El Torito hybrid ISO, systemd-boot on its ESP (Secure Boot off).

    Utah's tests/test_image_installer_iso.py, less its check of Utah's own
    workflow ISO legs: this repo's workflow does not build the ISO yet."""

    build = (RAW / "build-hybrid-iso.sh").read_text()

    def test_the_esp_entry_is_the_live_entry_booting_copies_on_the_esp(self):
        live = medium.live_entry(ENTRY, ["utah.live.installer=gnome-setup"])
        entry, files = medium.iso_entry(live)
        self.assertEqual(files, [("/utah-live/vmlinuz-7.0", "/ostree/default-abc/vmlinuz-7.0"),
                                 ("/utah-live/initramfs-7.0.img", "/ostree/default-abc/initramfs-7.0.img")])
        self.assertIn("linux /utah-live/vmlinuz-7.0\n", entry)
        self.assertIn("initrd /utah-live/initramfs-7.0.img\n", entry)
        options = lambda text: next(l for l in text.splitlines() if l.startswith("options "))  # noqa: E731
        self.assertEqual(options(entry), options(live))
        self.assertIn(f"title {medium.LIVE_TITLE}\n", entry)

    def test_an_entry_without_the_live_karg_or_with_clashing_files_is_rejected(self):
        with self.assertRaises(ValueError):
            medium.iso_entry(ENTRY)
        live = medium.live_entry(ENTRY + "initrd /other/initramfs-7.0.img\n")
        with self.assertRaises(ValueError):
            medium.iso_entry(live)

    def test_loader_conf_defaults_to_the_live_entry_with_a_visible_menu(self):
        conf = dict(line.split(" ", 1) for line in medium.iso_loader_conf().splitlines())
        self.assertEqual(conf["default"], "utah-live.conf")
        self.assertGreater(int(conf["timeout"]), 0)
        # The harness reads "Reboot Into Firmware Interface" off the menu.
        self.assertEqual(conf["auto-firmware"], "yes")
        self.assertIn('LIVE_ENTRY=utah-live\n', self.build)

    def test_the_el_torito_catalog_is_read_back(self):
        self.assertEqual(medium.eltorito_boot_rba(eltorito_image(1024)), 1024)
        for bad in (eltorito_image(1024, platform=0), eltorito_image(1024, boot=0), bytes(medium.ISO9660_HEAD)):
            with self.subTest(bad=bad[19 * 2048:19 * 2048 + 2]), self.assertRaises(ValueError):
                medium.eltorito_boot_rba(bad)

    def test_the_build_uses_the_mediums_own_repart_and_systemd_boot(self):
        self.assertIn("# Host tools:", self.build)
        self.assertNotRegex(self.build, r"\b(podman|xorriso|mtools|mcopy)\b")
        self.assertIn("--el-torito=yes", self.build)
        self.assertIn('chroot "$d" systemd-repart', self.build)
        self.assertIn("usr/lib/systemd/boot/efi/systemd-bootx64.efi", self.build)
        self.assertIn('medium.py" iso-entry', self.build)
        self.assertIn('medium.py" eltorito-rba', self.build)
        # Nothing but the ESP and the El Torito area may change.
        self.assertIn('diff <(table "${RAW}") <(table "${partial}")', self.build)
        self.assertIn('partition ${n} differs from the raw medium', self.build)
        self.assertIn('"${EVIDENCE}/iso.json"', self.build)
        self.assertIn('"iso_bytes": %s, "build_seconds": %s', self.build)

    def test_the_live_medium_boots_shim_then_systemd_boot(self):
        # shim stays first so PCR 7 matches the installed shim -> GRUB boot
        # (run 45940409726: systemd-boot first, the TPM2 policy did not unlock).
        self.assertIn('install -m 0644 "${deploy}/${SDBOOT}" "${efi}/EFI/BOOT/grubx64.efi"', self.build)
        self.assertNotIn('"${efi}/EFI/BOOT/BOOTX64.EFI"\n', self.build.split("SDBOOT}")[-1])
        self.assertIn('mv "${efi}/EFI/BOOT/grubx64.efi" "${efi}/${ESP_DIR}/BOOT/grubx64.efi"', self.build)
        # #1619 removed shim's fallback from the raw medium; the ISO must not bring it back.
        self.assertIn('[[ ! -e "${efi}/EFI/BOOT/fbx64.efi" ]] ||', self.build)
        after = self.build.split("still has EFI/BOOT/fbx64.efi\" >&2; exit 1; }\n", 1)[1]
        self.assertNotIn("fbx64", after)

    def test_the_installed_esp_gets_the_removable_path_back(self):
        post = (RAW / "src/usr/libexec/utah-sysinstall-post").read_text()
        self.assertIn(f"ISO_ESP_DIR={medium.ISO_ESP_DIR}\n", post)
        self.assertIn('mv -f "$f" "${boot_tree}/BOOT/${f##*/}"', post)
        self.assertIn('rm -rf "${iso_dir}" "${work}/mnt/efi/loader"', post)
        # Before the boot-config rewrite and the firmware entry.
        self.assertLess(post.index('iso_dir="${work}/mnt/efi/${ISO_ESP_DIR}"'), post.index('entry_dir="${bootdir}/loader/entries"'))
        good = ["EFI/BOOT/BOOTX64.EFI", "EFI/BOOT/grubx64.efi", "EFI/fedora/shimx64.efi", raw_e2e.VENDOR_GRUB_MARK]
        self.assertEqual(raw_e2e.target_esp_problems(good), [])
        self.assertEqual(raw_e2e.target_esp_problems(good + ["loader/loader.conf", "utah-live/vmlinuz"]),
                         ["live boot files left: loader/loader.conf utah-live/vmlinuz"])
        self.assertEqual(raw_e2e.target_esp_problems(good[:-1]), ["EFI/BOOT/grubx64.efi is not the vendor GRUB"])
        self.assertEqual(raw_e2e.target_esp_problems(["EFI/fedora/shimx64.efi"]),
                         ["no EFI/BOOT/BOOTX64.EFI", "no EFI/BOOT/grubx64.efi"])

    def test_the_live_initramfs_attaches_the_cdrom_partitions_once(self):
        dracut = (RAW / "src/usr/lib/dracut/dracut.conf.d/60-utah-live.conf").read_text()
        containerfile = (RAW / "Containerfile").read_text()
        for path in ("/usr/bin/systemd-dissect", "/usr/lib/systemd/system/systemd-loop@.service",
                     "/usr/lib/systemd/system/systemd-loop@.service.d/50-utah-live.conf"):
            self.assertIn(path, dracut)
            self.assertIn(path.lstrip("/"), containerfile)
        dropin = (RAW / "src/usr/lib/systemd/system/systemd-loop@.service.d/50-utah-live.conf").read_text()
        self.assertIn("ConditionPathExists=|/etc/initrd-release", dropin)
        self.assertIn("ConditionKernelCommandLine=|!utah.live", dropin)

    def test_the_medium_is_attached_as_the_leg_asks(self):
        raw = raw_e2e.medium_drive("/w/medium.raw")
        self.assertIn("virtio-blk-pci", raw["device"])
        cd = raw_e2e.medium_drive("/w/medium.raw", "/w/medium.iso", "cdrom")
        self.assertIn("file=/w/medium.iso", cd["drive"])
        self.assertIn("media=cdrom", cd["drive"])
        self.assertTrue(cd["device"].startswith("ide-cd,"))
        usb = raw_e2e.medium_drive("/w/medium.raw", "/w/medium.iso", "usb")
        self.assertTrue(usb["device"].startswith("usb-storage,"))
        for d in (raw, cd, usb):
            self.assertIn("readonly=on", d["drive"])
            self.assertIn("bootindex=1", d["device"])
        with self.assertRaises(ValueError):
            raw_e2e.medium_drive("/w/medium.raw", "/w/medium.iso", "floppy")
        self.assertEqual(raw_e2e.target_disk(), "/dev/vdb")
        self.assertEqual(raw_e2e.target_disk("/w/medium.iso"), "/dev/vda")

    def test_systemd_boot_menu_is_told_from_grub_and_the_kernel_console(self):
        self.assertEqual(raw_e2e.sdboot_frame(SDBOOT_MENU_OCR), "sdboot")
        self.assertEqual(raw_e2e.sdboot_frame(SDBOOT_MENU_OCR.upper()), "sdboot")
        self.assertEqual(raw_e2e.sdboot_frame(GRUB_MENU_OCR_RAW), "grub")
        for ocr in ("", "TianoCore\n", LIVE_UNIT_OCR, "Reboot Into Firmware Interface\n"):
            with self.subTest(ocr=ocr):
                self.assertEqual(raw_e2e.sdboot_frame(ocr), "other")
        self.assertTrue(medium.LIVE_TITLE.lower().startswith(raw_e2e.SDBOOT_LIVE_TEXT))

    def test_the_root_must_be_where_the_drive_puts_it(self):
        self.assertEqual(raw_e2e.iso_boot_problems("cdrom", CDROM_FACTS), [])
        self.assertEqual(raw_e2e.iso_boot_problems("usb", USB_FACTS), [])
        self.assertTrue(raw_e2e.iso_boot_problems("cdrom", USB_FACTS))
        self.assertTrue(raw_e2e.iso_boot_problems("usb", CDROM_FACTS))
        twice = {**CDROM_FACTS, "loop_devices": "/dev/loop0:/sr0 /dev/loop1:/dev/sr0"}
        self.assertEqual(raw_e2e.iso_boot_problems("cdrom", twice), ["2 loop devices over the CD-ROM: /dev/loop0:/sr0 /dev/loop1:/dev/sr0"])
        grub = {**USB_FACTS, "loader": "GRUB 2.12", "loader_part_uuid": ""}
        self.assertEqual(len(raw_e2e.iso_boot_problems("usb", grub)), 2)
        text = "loader=systemd-boot 261.2\nroot_disk=/dev/loop0\nloop_devices=/dev/loop0:/dev/sr0 \nNAME SIZE\n"
        self.assertEqual(raw_e2e.parse_facts(text),
                         {"loader": "systemd-boot 261.2", "root_disk": "/dev/loop0", "loop_devices": "/dev/loop0:/dev/sr0"})


TABLE = {"partitiontable": {"label": "gpt", "sectorsize": 512, "partitions": [
    {"node": "/dev/loop0p1", "start": 2048, "size": 2048},
    {"node": "/dev/loop0p2", "start": 4096, "size": 1048576},
    {"node": "/dev/loop0p3", "start": 1052672, "size": 2097152},
    {"node": "/dev/loop0p4", "start": 3149824, "size": 47181790},
]}}


ESP_TYPE = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"
LINUX_FS_TYPE = "0FC63DAF-8483-4772-8E79-3D69D8477DE4"
ROOT_X86_64_TYPE = "4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709"


class MediumContractTests(unittest.TestCase):
    """The medium layout and kargs an encrypted, graphical install needs."""

    def test_esp_then_a_separate_boot_then_root_last(self):
        names = [name for name, _, _ in medium.LAYOUT]
        types = {name: ptype for name, ptype, _ in medium.LAYOUT}
        sizes = {name: size for name, _, size in medium.LAYOUT}
        # build-raw-image.sh formats p2, p3 and p4 as vfat, ext4 and btrfs.
        self.assertEqual(names.index("EFI-SYSTEM"), 1)
        self.assertEqual(names.index("boot"), 2)
        self.assertEqual(names[-1], "root")
        self.assertEqual(types["EFI-SYSTEM"], ESP_TYPE)
        self.assertEqual(sizes["EFI-SYSTEM"], "512MiB")
        # GRUB reads /boot unencrypted; install.sh encrypts only the root.
        self.assertEqual(types["boot"], LINUX_FS_TYPE)
        self.assertEqual(sizes["boot"], "1GiB")
        # Root takes the rest, so the installer can grow it and shrinking can cut after it.
        self.assertEqual(types["root"], ROOT_X86_64_TYPE)
        self.assertIsNone(sizes["root"])

    def test_the_sfdisk_script_is_the_layout(self):
        script = medium.sfdisk_script().splitlines()
        self.assertEqual(script[0], "label: gpt")
        self.assertEqual(script[2], f'size=512MiB, type={ESP_TYPE}, name="EFI-SYSTEM"')
        self.assertEqual(script[-1], f'type={ROOT_X86_64_TYPE}, name="root"')

    def test_the_deployment_boots_into_the_graphical_splash(self):
        self.assertIn("rhgb", medium.INSTALL_KARGS)
        self.assertIn("quiet", medium.INSTALL_KARGS)
        self.assertNotIn("utah.live", medium.INSTALL_KARGS)

    def test_the_build_script_takes_both_from_medium_py(self):
        build = (RAW / "build-raw-image.sh").read_text()
        self.assertIn('medium.py" layout | sfdisk', build)
        self.assertIn('medium.py" install-kargs', build)
        self.assertNotIn("label: gpt", build)
        self.assertNotIn("--karg rhgb", build)
        self.assertIn('mkfs.fat -F 32 -n EFI-SYSTEM "${LOOP}p2"', build)
        self.assertIn('mkfs.ext4 -q -L boot "${LOOP}p3"', build)
        self.assertIn('mkfs.btrfs -q -L root "${LOOP}p4"', build)


class ShrinkPlanTests(unittest.TestCase):
    def test_root_is_cut_to_the_filesystem_rounded_to_a_mebibyte(self):
        number, sectors, image = medium.shrink_plan(TABLE, 7 * 2**30 + 1)
        self.assertEqual(number, 4)
        self.assertEqual(sectors % 2048, 0)
        self.assertGreaterEqual(sectors * 512, 7 * 2**30 + 1)
        self.assertLess(sectors * 512, 7 * 2**30 + 2**20 + 1)
        self.assertEqual(image, (3149824 + sectors) * 512 + medium.GPT_TAIL_BYTES)

    def test_a_filesystem_larger_than_its_partition_is_an_error(self):
        with self.assertRaises(ValueError):
            medium.shrink_plan(TABLE, 47181790 * 512 + 2**20)

    @unittest.skipUnless(shutil.which("sfdisk"), "sfdisk not installed")
    def test_the_cut_medium_keeps_a_valid_gpt(self):
        """Run 44874576635: truncating without rewriting the GPT left no partitions."""
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp, "m.raw")
            with open(raw, "wb") as f:
                f.truncate(24 * 2**30)
            layout = ('label: gpt\nsize=1MiB, type=21686148-6449-6E6F-744E-656564454649\n'
                      'size=512MiB, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B\n'
                      'size=1GiB, type=0FC63DAF-8483-4772-8E79-3D69D8477DE4\n'
                      'type=4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709, name="root"\n')
            run = lambda *a, **k: subprocess.run(["sfdisk", *a], check=True, capture_output=True, text=True, **k).stdout  # noqa: E731
            run("-q", str(raw), input=layout)
            number, sectors, size = medium.shrink_plan(json.loads(run("--json", str(raw))), 8 * 2**30)
            new = medium.shrunk_dump(run("--dump", str(raw)), number, sectors)
            with open(raw, "r+b") as f:
                f.truncate(size)
            run("-q", "--no-reread", "--wipe", "never", "--wipe-partitions", "never", str(raw), input=new)
            table = json.loads(run("--json", str(raw)))["partitiontable"]
            self.assertEqual(table["label"], "gpt")
            self.assertEqual(int(table["partitions"][-1]["size"]), sectors)
            self.assertLess(int(table["lastlba"]), size // 512)

    def test_shrunk_dump_needs_the_partition(self):
        with self.assertRaises(ValueError):
            medium.shrunk_dump("label: gpt\nx1 : start= 1, size= 2, type=a\n", 4, 8)

    def test_the_build_script_and_the_shrink_script_use_these_helpers(self):
        build = (RAW / "build-raw-image.sh").read_text()
        self.assertIn('medium.py" live-entry', build)
        self.assertIn('medium.py" grubenv', build)
        shrink = (RAW / "shrink-raw-image.sh").read_text()
        self.assertIn('medium.py" shrink-plan', shrink)
        self.assertIn('medium.py" shrunk-dump', shrink)
        self.assertIn("--wipe-partitions never", shrink)
        self.assertNotIn("--relocate", shrink)

    def test_the_root_is_balanced_into_small_chunks_before_the_resize(self):
        shrink = (RAW / "shrink-raw-image.sh").read_text()
        self.assertIn('UTAH_RAW_SHRINK_CHUNK_MIB:-256', shrink)
        sysfs = shrink.index('allocation/${kind}/chunk_size"')
        self.assertLess(sysfs, shrink.index("btrfs balance start"))
        self.assertLess(shrink.index("btrfs balance start"), shrink.rindex("btrfs filesystem resize"))

    def test_the_root_is_trimmed_again_after_the_resize(self):
        # Chunks the resize empties below the cut keep their data in the
        # file until trimmed (run 44910214722).
        shrink = (RAW / "shrink-raw-image.sh").read_text()
        resize = shrink.rindex("btrfs filesystem resize")
        self.assertIn("fstrim -v /m", shrink[resize:shrink.index("btrfs inspect-internal dump-super")])

    def test_compression_rewrites_the_files_after_the_flatpak_bake(self):
        # ostree and flatpak fallocate their objects, and btrfs does not
        # compress writes into preallocated extents, so compress-force on the
        # install mount changed nothing; the shrink step rewrites the files.
        build = (RAW / "build-raw-image.sh").read_text()
        self.assertNotIn("compress-force", build)
        shrink = (RAW / "shrink-raw-image.sh").read_text()
        defrag = shrink.index('btrfs filesystem defragment -r -c"${COMPRESS%%:*}" /m')
        self.assertLess(defrag, shrink.index("btrfs balance start"))
        workflow = (REPO / ".github/workflows/utah-image-installer.yml").read_text()
        bake = workflow.index("bash image-installer/utah/iso/raw/bake-flatpaks.sh")
        self.assertLess(bake, workflow.rindex('UTAH_RAW_BTRFS_COMPRESS="$BTRFS_COMPRESS"'))
        self.assertEqual(workflow.count('UTAH_RAW_BTRFS_COMPRESS="$BTRFS_COMPRESS"'), 2)

    def test_btrfs_compress_off_turns_compression_off_and_empty_is_the_default(self):
        # GitHub substitutes an input's default for an empty value, so runs
        # dispatched with btrfs_compress empty ran at zstd:3 (44938602008,
        # 44944477347): "off" is the explicit way out.
        workflow = yaml.safe_load(WORKFLOW.read_text())
        inputs = workflow[True]["workflow_dispatch"]["inputs"]
        self.assertEqual(inputs["btrfs_compress"]["default"], "zstd:3")
        job = workflow["jobs"]["e2e"]
        self.assertEqual(job["env"]["BTRFS_COMPRESS_INPUT"],
                         "${{ github.event_name == 'workflow_dispatch' && inputs.btrfs_compress || 'zstd:3' }}")
        self.assertNotIn("BTRFS_COMPRESS", job["env"])
        step = job["steps"][0]
        self.assertEqual(step["name"], "Resolve the btrfs compression")
        for given, want in (("off", ""), ("zstd:3", "zstd:3"), ("zstd:15", "zstd:15")):
            with tempfile.TemporaryDirectory() as tmp:
                env_file = Path(tmp) / "env"
                subprocess.run(["bash", "-c", step["run"]], check=True, capture_output=True,
                               env={"PATH": "/usr/bin:/bin", "BTRFS_COMPRESS_INPUT": given, "GITHUB_ENV": str(env_file)})
                self.assertEqual(env_file.read_text(), f"BTRFS_COMPRESS={want}\n", given)


class ResultsTests(unittest.TestCase):
    def test_stages_pass_fail_and_not_run(self):
        clock = iter(range(0, 1000, 10))
        results = raw_e2e.Results("gui", clock=lambda: next(clock))
        results.begin("live boot")
        results.begin("install")
        results.finish(RuntimeError("installer failed"))
        out = results.as_dict({"x": 1})
        self.assertEqual(out["result"], "fail")
        self.assertEqual(out["error"], "installer failed")
        status = {s["stage"]: s["status"] for s in out["stages"]}
        self.assertEqual(status["live boot"], "pass")
        self.assertEqual(status["install"], "fail")
        self.assertEqual(status["bootc rollback"], "not run")
        self.assertEqual([s["stage"] for s in out["stages"]], list(raw_e2e.STAGES))

    def test_all_stages_passed_is_a_pass(self):
        results = raw_e2e.Results("script")
        for stage in raw_e2e.STAGES:
            results.begin(stage)
        results.finish()
        self.assertEqual(results.as_dict()["result"], "pass")

    def test_unknown_stage_names_are_rejected(self):
        with self.assertRaises(ValueError):
            raw_e2e.Results("gui").begin("desktop")

    def test_failed_units_are_read_from_systemctl(self):
        text = "\u25cf bootc-generic-growpart.service loaded failed failed Grow root\nfoo.mount loaded failed failed x\n"
        self.assertEqual(raw_e2e.parse_failed_units(text), ["bootc-generic-growpart.service", "foo.mount"])
        self.assertEqual(raw_e2e.parse_failed_units(""), [])


LUKS_LOG = """\ufeff2026-11-20T04:35:36.3414740Z ISO ready: /home/runner/work/utah/utah/output/utah-live.iso (5.3G)
2026-11-20T04:36:01.6028470Z === Phase 1/7: boot the live ISO ===
2026-11-20T04:36:34.3891307Z === Phase 2/7: prove the live session reached a desktop ===
2026-11-20T04:36:48.1857085Z === Phase 3/7: install onto an encrypted disk ===
2026-11-20T04:44:43.1516846Z === Phase 4/7: boot the installed disk ===
"""
FAILED_LOG = """2026-11-21T05:10:00.4042580Z ISO ready: /x/utah-live.iso (5.3G)
2026-11-21T05:10:27.2196484Z === Phase 1/7: boot the live ISO ===
2026-11-21T05:10:58.4275890Z === Phase 2/7: prove the live session reached a desktop ===
2026-11-21T05:11:12.3095662Z === Phase 3/7: install onto an encrypted disk ===
2026-11-21T05:20:37.0384039Z ##[error]Process completed with exit code 13.
"""


class MeasureTests(unittest.TestCase):
    def test_sizes_and_pack_unpack_times_are_recorded_and_packs_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp, "medium.raw")
            with open(raw, "wb") as f:
                f.write(b"utah" * 4096)
                f.truncate(64 * 2**20)
            got = measure_medium.measure(raw, ["zstd-3"], "t")
            self.assertEqual(got["apparent_bytes"], 64 * 2**20)
            self.assertLess(got["allocated_bytes"], got["apparent_bytes"])
            self.assertLess(got["formats"]["zstd-3"]["bytes"], 2**20)
            self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["medium.raw"])
            with self.assertRaises(ValueError):
                measure_medium.measure(raw, ["gzip"])


class NonBlockingTrackTests(unittest.TestCase):
    workflow = yaml.safe_load(WORKFLOW.read_text())

    def test_the_track_is_manual_or_on_its_own_changes(self):
        self.assertEqual(set(self.workflow[True]), {"workflow_dispatch", "workflow_call", "pull_request"})

    def test_the_track_has_no_write_permission(self):
        self.assertEqual(self.workflow["permissions"], {})
        for name, job in self.workflow["jobs"].items():
            for scope, level in (job.get("permissions") or {}).items():
                self.assertEqual(level, "read", f"{name}: {scope}")

    def test_os_installer_is_gone(self):
        # ADR-0001 decision 4: the fallback until gnome-setup passed the E2E.
        for path in [WORKFLOW, *RAW.rglob("*")]:
            if path.is_file() and "__pycache__" not in path.parts:
                self.assertNotRegex(path.read_text(), r"(?i)os[-_]installer|OSI_REF", path.name)

    def test_gnome_setup_and_systemd_are_pinned_by_commit(self):
        containerfile = (RAW / "Containerfile").read_text()
        for ref in ("GS_REF", "SYSTEMD_REF"):
            self.assertRegex(containerfile, rf"(?m)^ARG {ref}=[0-9a-f]{{40}}$")
            self.assertIn(f'test "$(git -C /src rev-parse HEAD)" = "${{{ref}}}"', containerfile)

    def test_the_medium_is_never_uploaded(self):
        upload = next(s for s in self.workflow["jobs"]["e2e"]["steps"] if "upload-artifact" in s.get("uses", ""))
        paths = upload["with"]["path"]
        self.assertNotRegex(paths, r"medium\.raw|\.qcow2|id_ed25519")


class OfflineFlatpakTests(unittest.TestCase):
    """ADR-0001 decision 6: Flatpaks on the medium's /var, never in an image."""

    def test_a_removed_app_must_stay_removed_and_the_rest_stay(self):
        baked = ["org.gnome.Calculator", "org.mozilla.firefox", "com.mitchellh.ghostty"]
        self.assertEqual(raw_e2e.flatpak_problems(baked, baked), [])
        self.assertEqual(raw_e2e.flatpak_problems(baked, baked[1:], "org.gnome.Calculator"), [])
        self.assertEqual(raw_e2e.flatpak_problems(baked, baked, "org.gnome.Calculator"),
                         ["org.gnome.Calculator came back after it was removed"])
        self.assertEqual(raw_e2e.flatpak_problems(baked, baked[:1]),
                         ["missing com.mitchellh.ghostty", "missing org.mozilla.firefox"])

    def test_an_app_the_candidate_no_longer_preinstalls_may_go(self):
        # flatpak-preinstall.service uninstalls BudsLink after bootc switch to
        # an image without its preinstall file (#1950); others must stay.
        baked = ["io.github.maniacx.BudsLink", "org.mozilla.firefox"]
        dropped = {"io.github.maniacx.BudsLink"}
        self.assertEqual(raw_e2e.flatpak_problems(baked, ["org.mozilla.firefox"], dropped=dropped), [])
        self.assertEqual(raw_e2e.flatpak_problems(baked, baked, dropped=dropped), [])
        self.assertEqual(raw_e2e.flatpak_problems(baked, [], dropped=dropped), ["missing org.mozilla.firefox"])

    def test_an_empty_preinstall_read_does_not_excuse_every_app(self):
        # "baseline listed N, read none": a failed read must not look like a
        # full drop, or every missing app would be forgiven.
        baseline = {"io.github.maniacx.BudsLink", "org.mozilla.firefox"}
        self.assertEqual(raw_e2e.dropped_preinstalls(baseline, set()), set())
        self.assertEqual(raw_e2e.dropped_preinstalls(
            baseline, {"org.mozilla.firefox"}), {"io.github.maniacx.BudsLink"})
        self.assertEqual(raw_e2e.dropped_preinstalls(None, {"x"}), set())

    def test_preinstall_apps_reads_the_section_ids(self):
        text = ("[Flatpak Preinstall io.github.kolunmi.Bazaar]\nBranch=stable\n\n"
                "# [Flatpak Preinstall commented.Out]\n"
                "[Flatpak Preinstall com.mitchellh.ghostty]\nCollectionID=x\n")
        self.assertEqual(raw_e2e.preinstall_apps(text), {"io.github.kolunmi.Bazaar", "com.mitchellh.ghostty"})
        self.assertEqual(raw_e2e.preinstall_apps(""), set())

    def test_results_carry_the_flatpak_checks(self):
        results = raw_e2e.Results("gui")
        results.flatpak("first boot", ["a", "b"], [])
        self.assertEqual(results.as_dict()["flatpaks"], {"first boot": {"apps": 2, "problems": []}})

    def test_the_medium_bakes_them_into_the_stateroot_var_with_labels(self):
        bake = (RAW / "bake-flatpaks.sh").read_text()
        self.assertIn('-v "${stateroot}/var/lib/flatpak:/var/lib/flatpak"', bake)
        self.assertIn("flatpak preinstall --system", bake)
        self.assertIn("setfiles -F -r /stateroot", bake)
        self.assertNotRegex(bake, r"podman (build|commit|push)")

    def test_the_bake_labels_all_of_var_lib_and_fails_unless_it_is_var_lib_t(self):
        # utah#1598: an `install -d` from the host left /var/lib unlabeled, so
        # systemd's StateDirectory creation was denied on first boot.
        bake = (RAW / "bake-flatpaks.sh").read_text()
        self.assertIn("file_contexts /stateroot/var/lib\n", bake)
        self.assertIn("grep -q '^/var/lib: .*:var_lib_t:'", bake)

    def test_the_e2e_terminal_keeps_a_shell_without_rc_files(self):
        # utah#1599: /etc/bashrc's welcome banner scrolled fastfetch's lines away.
        self.assertIn("exec bash --norc", (RAW / "vte_term.py").read_text())

    def test_the_workflow_asserts_no_image_flatpaks_and_bakes_before_shrinking(self):
        steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["e2e"]["steps"]
        names = [s.get("name", "") for s in steps]
        assert_step = steps[names.index("Assert the published image and the live layer carry no Flatpaks")]
        self.assertIn("/var/lib/flatpak", assert_step["run"])
        bake = steps[names.index("Bake the Flatpaks into the medium and shrink it")]["run"]
        self.assertLess(bake.index("bake-flatpaks.sh"), bake.rindex('shrink-raw-image.sh localhost/utah-raw:ci "$WORK/medium.raw"'))
        e2e = steps[names.index("End-to-end with screenshots")]["run"]
        self.assertIn("--flatpaks", e2e)

    def test_flatpaks_are_on_by_default_and_a_dispatch_can_turn_them_off(self):
        workflow = yaml.safe_load(WORKFLOW.read_text())
        flag = workflow[True]["workflow_dispatch"]["inputs"]["flatpaks"]
        self.assertEqual((flag["type"], flag["default"]), ("boolean", True))
        # A bare inputs.flatpaks is null on schedule and pull_request, which
        # would turn the bake off there.
        self.assertEqual(workflow["jobs"]["e2e"]["env"]["FLATPAKS"],
                         "${{ github.event_name != 'workflow_dispatch' || inputs.flatpaks }}")



DIGEST = "ab" * 64
COMPOSEFS_ENTRY = f"""title Utah 44.20261120
version 44.20261120
sort-key bootc-utah-0
options root=UUID=8f3e rw rhgb quiet composefs={DIGEST} systemd.mount-extra=UUID=1b2c:/boot:ext4:defaults
linux /bootc_composefs-{DIGEST}/vmlinuz
initrd /bootc_composefs-{DIGEST}/initrd
"""


class ComposefsTests(unittest.TestCase):
    """The composefs backend: the medium's default on a kernel with the btrfs fs-verity fix, ostree otherwise."""

    def test_the_live_entry_keeps_fs_verity_strict(self):
        live = medium.live_entry(COMPOSEFS_ENTRY)
        words = next(line for line in live.splitlines() if line.startswith("options ")).split()[1:]
        self.assertIn(f"composefs={DIGEST}", words)
        self.assertFalse(any(w.startswith("composefs=?") for w in words))
        self.assertEqual(words[-2:], ["ro", "utah.live"])
        self.assertIn(f"linux /bootc_composefs-{DIGEST}/vmlinuz\n", live)
        self.assertEqual(medium.live_entry(live), live)

    def test_an_installed_boot_must_enforce_verity_on_every_object(self):
        good = {"cmdline": f"root=UUID=1 rw composefs={DIGEST}", "root_source": f"composefs:{DIGEST}",
                "objects": 10, "verity_objects": 10, "read_errors": 0, "corrupted_reports": 0}
        self.assertEqual(raw_e2e.composefs_problems(good), [])
        v1 = {**good, "cmdline": f"rw composefs.digest=v1-sha512-12:{DIGEST}"}
        self.assertEqual(raw_e2e.composefs_problems(v1), [])
        self.assertEqual(raw_e2e.composefs_problems({**good, "cmdline": "rw ostree=/x"}),
                         ["no composefs karg on the kernel command line"])
        bad = {**good, "cmdline": f"composefs=?{DIGEST}", "root_source": "/dev/vda4", "verity_objects": 7,
               "read_errors": 1, "corrupted_reports": 2}
        problems = raw_e2e.composefs_problems(bad)
        self.assertEqual(len(problems), 5)
        self.assertIn("3 of 10 composefs objects have no fs-verity", problems)
        results = raw_e2e.Results("gui")
        results.composefs_boot("first boot", good, [])
        self.assertNotIn("cmdline", results.as_dict()["composefs"]["first boot"])

    def test_the_medium_is_built_with_the_selected_backend(self):
        build = (RAW / "build-raw-image.sh").read_text()
        self.assertIn('REQUESTED_BACKEND="${UTAH_RAW_BACKEND:-auto}"', build)
        self.assertIn('- select --backend "${REQUESTED_BACKEND}"', build)
        self.assertIn('"${EVIDENCE}/backend.json"', build)
        self.assertIn("install_args+=(--composefs-backend)", build)
        self.assertIn('"${mnt}"/root/state/deploy/*', build)
        self.assertIn("composefs-verity.json", build)
        bake = (RAW / "bake-flatpaks.sh").read_text()
        self.assertIn('"${mnt}/state/os/default"', bake)
        workflow = yaml.safe_load(WORKFLOW.read_text())
        backend = workflow[True]["workflow_dispatch"]["inputs"]["backend"]
        self.assertEqual((backend["options"], backend["default"]), (["auto", "composefs", "ostree"], "auto"))
        self.assertIn("image-installer/utah/**", workflow[True]["pull_request"]["paths"])
        env = workflow["jobs"]["e2e"]["env"]
        self.assertEqual(env["BACKEND"], "${{ inputs.backend || 'auto' }}")
        steps = {s.get("name", ""): s.get("run", "") for s in workflow["jobs"]["e2e"]["steps"]}
        built = steps["Build the raw medium (bootc install to-filesystem, once)"]
        self.assertIn('UTAH_RAW_BACKEND="$BACKEND"', built)
        self.assertIn('MEDIUM_BACKEND=$(jq -r .backend "$WORK/raw-evidence/backend.json")', built)
        e2e = steps["End-to-end with screenshots"]
        self.assertIn('--backend "$MEDIUM_BACKEND"', e2e)
        self.assertIn('--backend-decision "$WORK/raw-evidence/backend.json"', e2e)

    def test_the_live_initramfs_is_the_booted_kernels(self):
        # Gaming images carry a second module tree that sorts above the OGC
        # kernel's; rebuilding that one left the booted initrd without the
        # live overlay (run 45729186820: "serial never showed UTAH_LIVE_READY").
        containerfile = (RAW / "Containerfile").read_text()
        self.assertNotIn("ls /usr/lib/modules | sort -V | tail -1", containerfile)
        self.assertIn("-name vmlinuz", containerfile)
        self.assertIn('kver="${kernel_dirs##*/}"', containerfile)

    def test_the_live_overlay_sits_under_both_root_setups(self):
        units = RAW / "src/usr/lib/systemd/system"
        live_root = (units / "utah-live-root.service").read_text()
        self.assertIn("Before=ostree-prepare-root.service bootc-root-setup.service initrd-root-fs.target", live_root)
        # The composefs repository is bound from the medium over the overlay:
        # erofs cannot mount its image from an overlayfs file.
        self.assertIn("mount --bind /sysroot/composefs /run/utah-live/composefs", live_root)
        self.assertIn("mount --bind /run/utah-live/composefs /sysroot/composefs", live_root)
        for dropin in ("ostree-prepare-root.service.d", "bootc-root-setup.service.d"):
            text = (units / dropin / "10-utah-live.conf").read_text()
            self.assertIn("Wants=utah-live-root.service", text)
            self.assertIn("After=utah-live-root.service", text)
        dracut = (RAW / "src/usr/lib/dracut/dracut.conf.d/60-utah-live.conf").read_text()
        containerfile = (RAW / "Containerfile").read_text()
        for path in ("/usr/lib/systemd/system/bootc-root-setup.service.d/10-utah-live.conf",
                     "/usr/lib/systemd/system/ostree-prepare-root.service.d/10-utah-live.conf"):
            self.assertIn(path, dracut)
            self.assertIn(path.lstrip("/"), containerfile)

    def test_the_checker_reads_every_object_only_on_request(self):
        checker = (RAW / "composefs_check.py").read_text()
        self.assertIn('OBJECTS = "/sysroot/composefs/objects"', checker)
        self.assertIn('read = "--read" in argv[1:]', checker)
        self.assertIn("FILE CORRUPTED", checker)
        harness = (RAW / "raw_e2e.py").read_text()
        self.assertIn('self.check_composefs(phase, read=phase == "first boot")', harness)

    def test_the_live_session_leaves_the_medium_boot_unmounted(self):
        # boot.mount is skipped live; on composefs the gpt-auto automount
        # would then fail every mount namespace with ENODEV (dbus-broker).
        units = RAW / "src/usr/lib/systemd/system"
        for unit in ("boot.mount.d", "boot.automount.d"):
            self.assertIn("ConditionKernelCommandLine=!utah.live", (units / unit / "50-utah-live.conf").read_text())

    def test_the_live_session_does_not_download_flatpaks(self):
        # The live session writes to RAM; the installed system preinstalls.
        units = RAW / "src/usr/lib/systemd/system"
        self.assertIn("ConditionKernelCommandLine=!utah.live",
                      (units / "flatpak-preinstall.service.d/50-utah-live.conf").read_text())

    def test_the_live_session_skips_the_booted_image_snapshot(self):
        # Its bootc status remounts /sysroot read-write, which the live RAM
        # overlay refuses, so the unit failed every live boot (run 45918946265).
        units = RAW / "src/usr/lib/systemd/system"
        self.assertIn("ConditionKernelCommandLine=!utah.live",
                      (units / "ublue-booted-image.service.d/50-utah-live.conf").read_text())

    def test_build_injected_etc_placeholders_are_removed(self):
        # podman RUN leaves empty 0700 resolv.conf/hostname; ostree-ext drops
        # them, bootc's composefs backend does not.
        build = (RAW / "build-raw-image.sh").read_text()
        self.assertIn('"${deployments[0]}/etc/resolv.conf" "${deployments[0]}/etc/hostname"', build)
        self.assertIn('! -s "$f"', build)
        harness = (RAW / "raw_e2e.py").read_text()
        self.assertIn("resolv.conf: Permission denied", harness)

    def test_boot_is_labeled_and_its_denials_fail_the_e2e(self):
        # bootc labels the /boot root only on ostree; the medium labels all of
        # /boot after its last write there, and the E2E fails on any denial (#1368).
        build = (RAW / "build-raw-image.sh").read_text()
        label = build.index("setfiles -F -r /target")
        self.assertGreater(label, build.index('medium.py" grubenv'))
        self.assertGreater(label, build.index('medium.py" live-entry'))
        self.assertIn('-v "${bootdir}:/target/boot"', build)
        self.assertIn("^/boot: .*:boot_t:", build)
        harness = (RAW / "raw_e2e.py").read_text()
        self.assertIn('path=\\"/boot[/\\"]', harness)


class InstalledSystemCheckTests(unittest.TestCase):
    """The installed-system checks raw_e2e.py took over from the fisherman harness (luks-e2e.sh)."""

    def test_image_name_is_the_repository_without_registry_tag_or_digest(self):
        for ref in ("ghcr.io/projectbluefin/utah@sha256:" + "a" * 64, "ghcr.io/projectbluefin/utah:testing",
                    "localhost:5000/utah:testing", "utah"):
            with self.subTest(ref=ref):
                self.assertEqual(raw_e2e.image_name(ref), "utah")

    def test_every_configured_flavor_is_found_from_its_image(self):
        flavors = json.loads((ROOT / "config/flavors.json").read_text())["flavors"]
        for flavor in flavors:
            image = subprocess.run([sys.executable, str(ROOT / "scripts/flavors.py"), "image", flavor],
                                   capture_output=True, text=True, check=True).stdout.strip()
            with self.subTest(flavor=flavor):
                self.assertEqual(raw_e2e.flavor_of(f"ghcr.io/projectbluefin/{image}@sha256:{'0' * 64}"), flavor)
        with self.assertRaises(SystemExit):
            raw_e2e.flavor_of("ghcr.io/projectbluefin/dakota:testing")

    def test_an_emergency_this_boot_is_seen_although_the_boot_carried_on(self):
        never = "InactiveExitTimestampMonotonic=0\nExecMainStartTimestamp=\n"
        self.assertFalse(raw_e2e.emergency_entered(never))
        self.assertFalse(raw_e2e.emergency_entered("InactiveExitTimestampMonotonic=0\nExecMainStartTimestamp=n/a\n"))
        self.assertTrue(raw_e2e.emergency_entered("InactiveExitTimestampMonotonic=8123456\nExecMainStartTimestamp=\n"))
        self.assertTrue(raw_e2e.emergency_entered(
            "InactiveExitTimestampMonotonic=0\nExecMainStartTimestamp=Thu 2026-11-26 10:00:01 UTC\n"))

    def test_only_a_denied_bootc_or_chcon_probe_fails_the_boot(self):
        denial = ('type=AVC msg=audit(1795247042.592:77): avc:  denied  { mac_admin } for  pid=2690 '
                  'comm="chcon" capability=33  scontext=system_u:system_r:initrc_t:s0 tclass=capability2 permissive=0')
        other = denial.replace('comm="chcon"', 'comm="logind"')
        self.assertEqual(raw_e2e.bootc_probe_denials(f"{other}\n{denial}\n"), [denial])
        self.assertEqual(raw_e2e.bootc_probe_denials(denial.replace("chcon", "bootc")), [denial.replace("chcon", "bootc")])
        self.assertEqual(raw_e2e.bootc_probe_denials(other), [])

    def test_the_flathub_remote_must_be_listed(self):
        self.assertTrue(raw_e2e.flathub_configured("fedora\nflathub\n"))
        self.assertFalse(raw_e2e.flathub_configured("flathub-beta\nfedora\n"))
        self.assertFalse(raw_e2e.flathub_configured(""))

    def test_rounded_blur_runtime_present_and_devel_absent(self):
        self.assertEqual(raw_e2e.rounded_blur_problems(0, 1), [])
        self.assertEqual(raw_e2e.rounded_blur_problems(1, 1),
                         ["installed image lacks the gnome-rounded-blur runtime package"])
        self.assertEqual(raw_e2e.rounded_blur_problems(0, 0),
                         ["build-only gnome-rounded-blur-devel leaked into the installed image"])
        self.assertEqual(raw_e2e.rounded_blur_problems(0, 2), ["could not verify gnome-rounded-blur-devel is absent"])

    def test_extension_state_is_decided_by_extension_state_sh(self):
        for info, expected in (("Name: GSConnect\n  State: ACTIVE\n", ("ACTIVE", True)),
                               ("State: ENABLED\n", ("ENABLED", True)),
                               ("State: ACTIVE\nState: ERROR\n", ("ERROR", False)),
                               ("State: OUT_OF_DATE\n", ("OUT_OF_DATE", False)),
                               ("ssh root: failed (1)\n", ("", False))):
            with self.subTest(info=info):
                self.assertEqual(raw_e2e.extension_state(info), expected)

    def test_fastfetch_is_read_back_by_fastfetch_ocr_match_sh(self):
        with tempfile.TemporaryDirectory() as d:
            transcript = Path(d) / "ocr.txt"
            transcript.write_text("root@utah:~# fastfetch && echo UTAH-E2E-FASTFETCH\n"
                                  "Utah (Version: testing-20261126)\nLinux 7.3.5-200.1.utah1.fc44.x86_64\n"
                                  "GNOME 51.1\nUTAH-E2E-FASTFETCH\n")
            self.assertTrue(raw_e2e.fastfetch_seen(transcript))
            # The sentinel in scrollback alone is not fastfetch on screen.
            transcript.write_text("UTAH-E2E-FASTFETCH\n[tester@utah ~]$\n")
            self.assertFalse(raw_e2e.fastfetch_seen(transcript))
            transcript.write_text("")
            self.assertFalse(raw_e2e.fastfetch_seen(transcript))
        self.assertTrue(raw_e2e.welcome_dialog_showing("Welcome to Bluefin\nSkip  Take Tour\n"))
        self.assertFalse(raw_e2e.welcome_dialog_showing("Linux 7.3"))

    def test_welcome_dialog_skip_is_located_from_tesseract_tsv(self):
        header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
        tsv = "\n".join([header,
                         "5\t1\t1\t1\t1\t1\t760\t630\t90\t24\t95\tWelcome",
                         "5\t1\t2\t1\t1\t1\t827\t744\t50\t20\t96\tSkip",
                         "5\t1\t2\t1\t1\t2\t1003\t744\t46\t20\t96\tTake"])
        self.assertEqual(raw_e2e.word_center(tsv, "Skip"), (852, 754))
        self.assertIsNone(raw_e2e.word_center(header + "\n", "Skip"))

    def test_a_frame_with_only_the_top_bar_drawn_is_not_drawn_below_it(self):
        w, h = 200, 100
        top = bytes(b for i in range(w * (h // 10)) for b in (i % 251, (i * 7) % 253, (i * 13) % 255))
        frame = b"P6\n%d %d\n255\n" % (w, h) + top + bytes(3 * w * (h - h // 10))
        with tempfile.TemporaryDirectory() as d:
            ppm = Path(d) / "f.ppm"
            ppm.write_bytes(frame)
            self.assertTrue(raw_e2e.drawn(ppm))
            self.assertFalse(raw_e2e.drawn(ppm, below_top_bar=True))
            ppm.write_bytes(b"P6\n%d %d\n255\n" % (w, h) + top * 10)
            self.assertTrue(raw_e2e.drawn(ppm, below_top_bar=True))

    def run_setup_state(self, failed_unit, disabled="kanata.service"):
        """setup_state_script against e2e-services.sh, with systemctl, sudo and the contract parser stubbed."""
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "scripts").mkdir()
            (d / "bin").mkdir()
            shutil.copy(ROOT / "iso/scripts/e2e-services.sh", d / "e2e-services.sh")
            (d / "scripts/verify-desktop-contract.py").write_text(
                'import sys\nprint({"enabled": "gdm.service", "user_enabled": "pipewire.socket", '
                f'"disabled": {disabled!r}}}[sys.argv[2]])\n')
            (d / "bin/sudo").write_text('#!/bin/bash\nwhile [[ $1 == -* ]]; do [[ $1 == -p ]] && shift; shift; done\n'
                                        'cat >/dev/null\nexec "$@"\n')
            (d / "bin/systemctl").write_text(
                '#!/bin/bash\ncase "$*" in\n  *is-enabled*) echo enabled ;;\n  *list-units*) ;;\n'
                '  *"$FAILED_UNIT"*) printf "LoadState=loaded\\nActiveState=failed\\nResult=exit-code\\n'
                'ExecMainStartTimestamp=n/a\\n" ;;\n'
                '  *) printf "LoadState=loaded\\nActiveState=active\\nResult=success\\n'
                'ExecMainStartTimestamp=Thu 2026-11-26 10:00:00 UTC\\n" ;;\nesac\n')
            for stub in ("sudo", "systemctl"):
                (d / "bin" / stub).chmod(0o755)
            self.addCleanup(Path("/tmp/utah-e2e-verify-desktop-contract.py").unlink, missing_ok=True)
            original = raw_e2e.GUEST_SCRIPTS
            raw_e2e.GUEST_SCRIPTS = str(d)
            try:
                script = raw_e2e.setup_state_script("repeat")
            finally:
                raw_e2e.GUEST_SCRIPTS = original
            return subprocess.run(["bash", "-c", script], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                                  env={"PATH": f"{d / 'bin'}:/usr/bin:/bin", "FAILED_UNIT": failed_unit})

    def test_the_contract_units_are_checked_by_e2e_services_sh_in_the_guest(self):
        ok = self.run_setup_state("none")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        for unit in ("flatpak-preinstall.service", "ublue-system-setup.service", "ublue-user-setup.service",
                     "gdm.service", "pipewire.socket", "kanata.service"):
            self.assertIn(unit, ok.stdout)
        failed = self.run_setup_state("gdm.service")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("FAIL: system unit gdm.service failed during repeat boot", failed.stderr)

    def test_kanata_is_checked_only_when_the_installed_contract_lists_it(self):
        # A :stable built before kanata (#1297) has no unit and no contract
        # entry; the publish run of that image must not fail on it.
        old = self.run_setup_state("none", disabled="")
        self.assertEqual(old.returncode, 0, old.stderr)
        self.assertNotIn("kanata.service", old.stdout)
        broken = self.run_setup_state("kanata.service")
        self.assertNotEqual(broken.returncode, 0)
        self.assertIn("FAIL: system unit kanata.service failed during repeat boot", broken.stderr)

    def test_the_reused_fisherman_checks_exist_where_the_harness_reads_them(self):
        # raw_e2e.py resolves these from its Utah-relative paths under image-installer/utah/.
        self.assertEqual(raw_e2e.REPO, ROOT)
        for script in ("e2e-services.sh", "verify-installed-flavor.py", "verify-countme-runtime.sh",
                       "extension-state.sh", "fastfetch-ocr-match.sh"):
            self.assertTrue((raw_e2e.SCRIPTS / script).is_file(), script)
        self.assertTrue((raw_e2e.REPO / "scripts/verify-desktop-contract.py").is_file())
        self.assertTrue((raw_e2e.REPO / "config/flavors.json").is_file())

    def test_the_e2e_host_has_tesseract_for_the_fastfetch_check(self):
        steps = {s.get("name"): s.get("run", "") for s in yaml.safe_load(WORKFLOW.read_text())["jobs"]["e2e"]["steps"]}
        self.assertIn("tesseract-ocr", steps["Prepare host (podman storage and work dir on /mnt, QEMU, KVM)"])

    def test_every_job_running_the_harness_grants_kvm_by_mode(self):
        # raw_e2e.py fails under CI unless /dev/kvm is writable; a setfacl grant
        # vanished before Utah's installed VM booted (utah#1631, run 45950837602),
        # while chmod lasts across every VM of the job.
        jobs = []
        for path in sorted((REPO / ".github/workflows").glob("*.yml")):
            for name, job in (yaml.safe_load(path.read_text())["jobs"] or {}).items():
                run = "\n".join(s.get("run", "") for s in job.get("steps", []))
                if "iso/raw/raw_e2e.py" in run:
                    jobs.append((path.name, name))
                    with self.subTest(workflow=path.name, job=name):
                        self.assertIn("sudo chmod a+rw /dev/kvm", run)
                        self.assertLess(run.index("sudo chmod a+rw /dev/kvm"), run.index("iso/raw/raw_e2e.py"))
                        self.assertNotIn("setfacl", run)
        self.assertIn(("utah-image-installer.yml", "e2e"), jobs)


class MirrorTests(unittest.TestCase):
    """image-installer/utah/ is a byte-identical copy of projectbluefin/utah; it changes only by resync."""

    def test_renovate_leaves_the_mirror_to_utah(self):
        # Utah's own Renovate bumps these files; a bump here breaks the copy.
        # A packageRule, not ignorePaths: an explicit ignorePaths replaces the
        # list config:recommended's :ignoreModulesAndTests sets.
        config = json.loads((REPO / "renovate.json").read_text())
        rules = [r for r in config["packageRules"] if r.get("matchFileNames") == ["image-installer/utah/**"]]
        self.assertEqual(len(rules), 1)
        self.assertIs(rules[0]["enabled"], False)
        self.assertNotIn("ignorePaths", config)


class KernelVeritySelectorTests(unittest.TestCase):
    """scripts/kernel_verity.py: composefs only on a kernel with the btrfs fs-verity fix."""

    def decide(self, release, changelog="", config=""):
        return kernel_verity.decide(release, changelog, config)[0]

    def test_fixed_kernels(self):
        self.assertTrue(self.decide("7.3.3-200.1.utah1.fc44.x86_64"))  # Utah's rebuild (main, nvidia)
        self.assertTrue(self.decide("7.1.8-ogc1"))  # gaming: before large data folios
        self.assertTrue(self.decide("7.3.9-200.fc44.x86_64", "- btrfs: fix the fsverity callback where "
                                    "unexpected range is verified (Qu Wenruo)"))
        self.assertTrue(self.decide("7.3.9-200.fc44.x86_64", "- Backport 254e15591ee4"))
        self.assertTrue(self.decide("7.4.0-0.rc2.24.fc45.x86_64"))
        self.assertTrue(self.decide("7.4.1-100.fc45.x86_64"))
        self.assertTrue(self.decide("7.5.0-1.fc45.x86_64"))

    def test_unfixed_kernels(self):
        self.assertFalse(self.decide("7.3.3-200.fc44.x86_64"))  # Fedora's signed kernel today (#1379)
        self.assertFalse(self.decide("7.2.15-200.fc44.x86_64", "- btrfs: something else"))
        self.assertFalse(self.decide("7.4.0-0.rc1.20261012git1.fc45.x86_64"))
        self.assertFalse(self.decide("7.4.0-rc1"))
        self.assertFalse(self.decide("7.1.8-ogc1", config="CONFIG_BTRFS_FS=m\nCONFIG_BTRFS_EXPERIMENTAL=y\n"))
        self.assertFalse(self.decide("weird"))

    def test_auto_picks_composefs_only_on_a_fixed_kernel(self):
        fixed = kernel_verity.select("auto", "7.3.3-200.1.utah1.fc44.x86_64", True, "patched")
        self.assertEqual((fixed["backend"], fixed["requested"]), ("composefs", "auto"))
        unfixed = kernel_verity.select("auto", "7.3.3-200.fc44.x86_64", False, "unpatched")
        self.assertEqual(unfixed["backend"], "ostree")
        self.assertEqual(kernel_verity.select("ostree", "7.3.3-200.1.utah1.fc44.x86_64", True, "")["backend"], "ostree")
        self.assertEqual(kernel_verity.select("composefs", "7.1.8-ogc1", True, "")["backend"], "composefs")
        with self.assertRaises(kernel_verity.Unfixed):
            kernel_verity.select("composefs", "7.3.3-200.fc44.x86_64", False, "unpatched")

    def image_root(self, d, release, config=None, ogc=False):
        tree = Path(d) / "usr/lib/modules" / release
        tree.mkdir(parents=True)
        (tree / "vmlinuz").write_bytes(b"\0")
        if config is not None:
            target = Path(d) / "usr/lib/utah/ogc-kernel.config" if ogc else tree / "config"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(config)
        if ogc:
            (Path(d) / "usr/lib/utah").mkdir(parents=True, exist_ok=True)
            (Path(d) / "usr/lib/utah/ogc-kernel-release").write_text(release + "\n")
        return d

    def run_select(self, root, backend):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = kernel_verity.main(["select", "--backend", backend, "--root", root])
        return code, json.loads(out.getvalue()) if out.getvalue() else None

    def test_the_cli_reads_the_image_kernel_and_config(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.image_root(d, "7.1.8-ogc1", "CONFIG_BTRFS_EXPERIMENTAL=y\n", ogc=True)
            self.assertEqual(self.run_select(root, "auto")[1]["backend"], "ostree")
            self.assertEqual(self.run_select(root, "composefs"), (kernel_verity.EXIT_UNFIXED, None))
        with tempfile.TemporaryDirectory() as d:
            root = self.image_root(d, "7.3.3-200.1.utah1.fc44.x86_64", "CONFIG_BTRFS_FS=y\n")
            code, decision = self.run_select(root, "auto")
            self.assertEqual((code, decision["backend"], decision["fixed"]), (0, "composefs", True))
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "usr/lib/modules/7.3.3-200.fc44.x86_64").mkdir(parents=True)
            self.image_root(d, "7.1.8-ogc1", ogc=True)
            # Only the tree with a vmlinuz is the kernel bootc deploys.
            self.assertEqual(kernel_verity.booted_kernel(Path(d)), "7.1.8-ogc1")

class GnomeSetupTests(unittest.TestCase):
    """gnome-setup drives systemd-sysinstall on the live medium."""

    workflow = yaml.safe_load(WORKFLOW.read_text())

    def test_the_live_karg_starts_the_installer(self):
        build = (RAW / "build-raw-image.sh").read_text()
        self.assertIn("utah.live.installer=gnome-setup", build)
        for unit in ("utah-sysinstall.socket", "utah-cryptenroll.socket"):
            text = (RAW / "src/usr/lib/systemd/system" / unit).read_text()
            self.assertIn("ConditionKernelCommandLine=utah.live.installer=gnome-setup", text)

    def test_sysinstall_leaves_the_copied_boot_chain_alone(self):
        service = (RAW / "src/usr/lib/systemd/system/utah-sysinstall@.service").read_text()
        self.assertIn("--install-kernel=no --install-boot-loader=no", service)
        self.assertIn("SYSTEMD_REPART_PATH=/usr/libexec/utah-sysinstall/systemd-repart", service)

    def test_the_post_install_unit_is_the_one_gnome_setup_starts(self):
        pages = (RAW / "src/usr/share/utah/gnome-setup/pages.conf").read_text()
        self.assertIn("post-install-unit=utah-sysinstall-post@.service", pages)
        self.assertTrue((RAW / "src/usr/lib/systemd/system/utah-sysinstall-post@.service").exists())
        rules = (RAW / "src/usr/share/polkit-1/rules.d/50-utah-live-gnome-setup.rules").read_text()
        self.assertIn("utah-sysinstall-post@", rules)
        containerfile = (RAW / "Containerfile").read_text()
        self.assertIn("ln -s /run/utah-live/repart.d /out/usr/lib/gnome-setup/definitions", containerfile)
        self.assertIn("/usr/share/utah/gnome-setup/pages.conf /usr/lib/gnome-setup/pages.conf", containerfile)

    def test_the_live_user_is_authorized_by_name_not_by_a_marker_polkit_cannot_read(self):
        # gnome-setup's rule cats /run/gnomeos/is-live from polkitd, which
        # SELinux denies (policykit_t, var_run_t) on every check
        # (run 45918946265); the live user is granted by name instead.
        setup = (RAW / "src/usr/libexec/utah-live-setup").read_text()
        code = [line for line in setup.splitlines() if not line.lstrip().startswith("#")]
        self.assertFalse([line for line in code if "/run/gnomeos" in line])
        rules = (RAW / "src/usr/share/polkit-1/rules.d/50-utah-live-gnome-setup.rules").read_text()
        self.assertIn('subject.user != "liveuser"', rules)
        for action in ("io.systemd.sysinstall.Run", "io.systemd.sysinstall.ListCandidateDevices",
                       "io.systemd.cryptenroll.enroll", "io.systemd.cryptenroll.list-slots"):
            self.assertIn(f'action.id == "{action}"', rules)
        self.assertNotIn("polkit.spawn", rules)

    def test_without_a_tpm_the_user_picks_a_passphrase_next_to_the_recovery_key(self):
        pages = (RAW / "src/usr/share/utah/gnome-setup/pages.conf").read_text()
        flow = next(line for line in pages.splitlines() if line.startswith("live-initial-setup="))
        steps = flow.split("=", 1)[1].split(";")
        self.assertLess(steps.index("installer"), steps.index("disk-passphrase"))
        self.assertLess(steps.index("disk-passphrase"), steps.index("recovery-key"))
        inputs = self.workflow[True]["workflow_dispatch"]["inputs"]
        self.assertEqual(inputs["tpm"]["type"], "boolean")
        self.assertTrue(inputs["tpm"]["default"])
        self.assertIn('[[ "$TPM" != true ]] || tpm=(--tpm)', WORKFLOW.read_text())

    def test_the_live_session_names_the_product_as_dakota_does(self):
        setup = (RAW / "src/usr/libexec/utah-live-setup").read_text()
        self.assertNotIn("Install Utah", setup)
        self.assertIn("\nName=Install Bluefin\n", setup)
        # The sed line itself, over a desktop file shaped like upstream's.
        line = setup[setup.index("sed -e '/^Name"):setup.index("# end of desktop entry")]
        with tempfile.TemporaryDirectory() as d:
            src, dst = Path(d) / "src.desktop", Path(d) / "dst.desktop"
            src.write_text("[Desktop Entry]\nName[de]=Einrichtung\nName=Setup\nExec=gnome-setup\n")
            line = line.replace("/usr/share/utah/gnome-setup/org.gnome.Setup.desktop", str(src))
            line = line.replace("/usr/local/share/applications/org.gnome.Setup.desktop", str(dst))
            subprocess.run(["bash", "-euc", line], check=True)
            self.assertEqual(dst.read_text(), "[Desktop Entry]\nName=Install Bluefin\n"
                             "Comment=Install Bluefin on this computer\nExec=gnome-setup\n")

    def test_installed_systems_do_not_offer_gnome_setup(self):
        containerfile = (RAW / "Containerfile").read_text()
        self.assertIn("mv /out/usr/share/applications/org.gnome.Setup.desktop", containerfile)
        self.assertIn("rm -rf /out/usr/lib/systemd/user", containerfile)

    def test_results_record_the_installer_and_encryption(self):
        results = raw_e2e.Results("gui")
        results.installer = "gnome-setup"
        out = results.as_dict()
        self.assertEqual(out["installer"], "gnome-setup")
        self.assertIn("encryption", out)

    @staticmethod
    def showing(*names, role="label"):
        return [{"path": f"0.{i}", "role": role, "name": name, "text": "",
                 "ext": [0, 0, 10, 10], "states": ["sensitive", "showing", "visible"]}
                for i, name in enumerate(names)]

    def test_installer_pages_classify_from_gnome_setup_text(self):
        # Headings and response labels of gnome-setup 80825ae's dialogs
        # (src/page/installer/disk/confirm.rs) and pages; the dialogs sit over
        # the still-showing disk page.
        disk = self.showing("Select a Disk", "Unknown Disk 51.5\u00a0GB", raw_e2e.DISK_EMPTY_TEXT)
        page = raw_e2e.Page
        for nodes, expected in (
            (disk, page.DISK),
            (disk + self.showing("Begin Installation?") + self.showing("Cancel", "Install", role="button"),
             page.CONFIRM),
            (self.showing("Existing Data Found", "Install to Free Space"), page.DATA_FOUND),
            (disk + self.showing("Begin Installation?") + self.showing("Cancel", "Erase and Install", role="button"),
             page.ERASE),
            (disk + self.showing("Insufficient Free Space") + self.showing("Erase and Install (3)", role="button"),
             page.ERASE),
            (disk + self.showing("Disk is Full") + self.showing("Erase and Install", role="button"), page.ERASE),
        ):
            with self.subTest(expected=expected, last=nodes[-1]["name"]):
                self.assertIs(raw_e2e.classify_setup_page(nodes), expected)

    def test_existing_data_on_the_blank_target_is_a_failure(self):
        # install.qcow2 is created fresh: the data page, any erase confirmation,
        # or a target row saying it holds data means empty-disk detection broke.
        page = raw_e2e.Page
        for p in (page.DATA_FOUND, page.ERASE):
            self.assertEqual(raw_e2e.blank_target_problem(p), raw_e2e.BLANK_TARGET_DATA)
        self.assertIn("existing data on the blank target disk", raw_e2e.BLANK_TARGET_DATA)
        data_row = self.showing("Unknown Disk 51.5\u00a0GB", raw_e2e.DISK_DATA_TEXT)
        self.assertEqual(raw_e2e.blank_target_problem(page.DISK, data_row), raw_e2e.BLANK_TARGET_DATA)
        for p in (page.DISK, page.CONFIRM, page.PROGRESS, page.UNKNOWN):
            self.assertIsNone(raw_e2e.blank_target_problem(p))
        empty_row = self.showing("Unknown Disk 51.5\u00a0GB", raw_e2e.DISK_EMPTY_TEXT)
        self.assertIsNone(raw_e2e.blank_target_problem(page.DISK, empty_row))

    def test_the_target_row_status_is_read_from_its_own_subtree(self):
        # The live medium's row says it holds data; only the target's row counts.
        nodes = [
            {"path": "1.0", "role": "table row", "name": "Unknown Disk 51.5\u00a0GB", "text": "",
             "ext": [0, 0, 100, 20], "states": ["showing"]},
            {"path": "1.0.1", "role": "label", "name": raw_e2e.DISK_EMPTY_TEXT, "text": "",
             "ext": [0, 0, 100, 20], "states": ["showing"]},
            {"path": "1.1", "role": "table row", "name": "Unknown Disk 9.7\u00a0GB", "text": "",
             "ext": [0, 30, 100, 20], "states": ["showing"]},
            {"path": "1.1.1", "role": "label", "name": raw_e2e.DISK_DATA_TEXT, "text": "",
             "ext": [0, 30, 100, 20], "states": ["showing"]},
        ]
        row = raw_e2e.row_containing(nodes, raw_e2e.TARGET_SIZE_TEXT)
        shown = raw_e2e.subtree(nodes, row)
        self.assertEqual([n["path"] for n in shown], ["1.0", "1.0.1"])
        self.assertIsNone(raw_e2e.blank_target_problem(raw_e2e.Page.DISK, shown))

    def test_recovery_key_read_from_label_shaped_like_a_key(self):
        # Run 44972858422's atspi-timeout-recovery-key.json: the key label's
        # accessible name IS the key, so named(nodes, 'Recovery Key') misses it.
        key = "reclhuld-icvnrelc-kjtnebnh-ucghgbnn-kffbvtuf-gbeuntuv-ukbkrgrk-kvhcerjg"
        nodes = [
            {"path": "0.1", "role": "label", "name": "Back Up Recovery Key",
             "text": "Back Up Recovery Key", "ext": [0, 0, 10, 10], "states": []},
            {"path": "0.2", "role": "label", "name": key, "text": key,
             "ext": [0, 0, 10, 10], "states": ["sensitive", "showing", "visible"]},
        ]
        self.assertIsNone(raw_e2e.named(nodes, "Recovery Key"))
        self.assertEqual(raw_e2e.Harness.recovery_key_text(nodes), key)

    def test_done_predicate_ignores_panel_before_checkbox_tick(self):
        # Run 44972858422's atspi-timeout-recovery-key.json: three nodes share
        # the name 'Done' (sensitive panel, insensitive button, sensitive
        # label). Without a role filter the predicate is already true before
        # 'I backed up my recovery key' is ticked, and act may target the panel.
        panel = {"path": "0.0.0.0.0.0.0", "role": "panel", "name": "Done",
                 "text": "", "ext": [0, 0, 1920, 977],
                 "states": ["sensitive", "showing", "visible"]}
        button = {"path": "0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.1.2",
                  "role": "button", "name": "Done", "text": "",
                  "ext": [909, 699, 102, 44],
                  "states": ["focusable", "showing", "visible"]}
        label = {"path": "0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.1.2.0",
                 "role": "label", "name": "Done", "text": "Done",
                 "ext": [909, 699, 38, 24],
                 "states": ["sensitive", "showing", "visible"]}
        nodes = [panel, button, label]
        self.assertTrue(raw_e2e.has_name(nodes, "Done", sensitive=True))
        self.assertFalse(raw_e2e.has_name(nodes, "Done", sensitive=True, role="button"))
        self.assertIsNone(raw_e2e.named(nodes, "Done", sensitive=True, role="button"))
        ticked = [dict(button, states=button["states"] + ["sensitive"])]
        self.assertTrue(raw_e2e.has_name(ticked, "Done", sensitive=True, role="button"))
        self.assertEqual(raw_e2e.named(ticked, "Done", sensitive=True, role="button")["role"], "button")

    def test_qr_dialog_done_is_the_dialogs_button(self):
        # Run 44978556102's atspi-timeout-qr-code-dialog-closed.json: with the QR
        # dialog open the page has a sensitive panel 'Done' (the whole window),
        # the still-insensitive main button 'Done' behind the modal, and the
        # dialog's own sensitive button 'Done'. The press must land on the last.
        nodes = [
            {"path": "0", "role": "panel", "name": "Done", "text": "",
             "ext": [0, 0, 1920, 977], "states": ["sensitive", "showing"]},
            {"path": "0.1", "role": "button", "name": "Done", "text": "",
             "ext": [909, 699, 102, 44], "states": ["focusable", "showing"]},
            {"path": "0.2", "role": "dialog", "name": "QR Code", "text": "",
             "ext": [0, 0, 1920, 977], "states": ["sensitive", "showing"]},
            {"path": "0.2.0", "role": "button", "name": "Done", "text": "",
             "ext": [808, 619, 304, 44], "states": ["focusable", "sensitive", "showing"]},
        ]
        self.assertEqual(raw_e2e.named(nodes, "Done")["role"], "panel")  # the old pick
        picked = raw_e2e.named(nodes, "Done", sensitive=True, role="button")
        self.assertEqual(picked["ext"], [808, 619, 304, 44])

    def test_setup_done_press_ignores_panels_and_insensitive_buttons(self):
        from unittest.mock import Mock
        harness = object.__new__(raw_e2e.Harness)
        harness.atspi = Mock(return_value={"how": "action:click"})
        nodes = [
            {"name": "Done", "role": "panel", "states": ["sensitive"]},
            {"name": "Done", "role": "button", "states": []},
            {"name": "Done", "role": "button", "states": ["sensitive"]},
        ]
        harness.setup_press(None, nodes, "Done")
        harness.atspi.assert_called_once_with(None, "act", raw_e2e.GS_APP, "Done", "button")

    def test_timeout_summary_lists_buttons_and_labels(self):
        nodes = [
            {"path": "0.1", "role": "button", "name": "Install",
             "text": "", "ext": [0, 0, 1, 1], "states": ["sensitive", "showing"]},
            {"path": "0.2", "role": "panel", "name": "",
             "text": "", "ext": [0, 0, 1, 1], "states": []},
        ]
        lines = raw_e2e.summarize_nodes(nodes)
        self.assertEqual(len(lines), 1)
        self.assertIn("button", lines[0])
        self.assertIn("'Install'", lines[0])
        self.assertIn("showing=True", lines[0])

    def test_disk_rows_match_despite_glib_nbsp_size(self):
        # glib's format_size separates value and unit with a non-breaking space
        # (CI run 44964323210: 'Unknown Disk 51.5\\xa0GB'); the harness matches
        # with a plain space.
        nodes = [{
            "path": "0.1", "role": "table row",
            "name": "Unknown Disk 51.5\u00a0GB", "text": "",
            "ext": [0, 0, 100, 20], "states": [],
        }]
        self.assertTrue(raw_e2e.has_text(nodes, "51.5 GB"))
        row = raw_e2e.row_containing(nodes, raw_e2e.TARGET_SIZE_TEXT)
        self.assertIsNotNone(row)
        self.assertEqual(row["role"], "table row")


class LiveSessionDiagnosticsTests(unittest.TestCase):
    """A live session that cannot draw the installer is explained, not guessed.

    Run 45927940366 (attempt 1) wedged after the live session drew: the
    session's desktop portal never started, gnome-setup blocked on it and
    never opened a window, and the AT-SPI desktop listed no application at
    all, so the harness only saw "no buttons, check boxes or labels".
    """

    FAILED_PORTAL = ("Id=xdg-desktop-portal.service\nActiveState=failed\nSubState=failed\n"
                     "Result=timeout\n"
                     "Id=xdg-desktop-portal-gnome.service\nActiveState=failed\nSubState=failed\n"
                     "Result=timeout\n")

    def test_a_failed_portal_is_read_from_the_unit_report(self):
        self.assertEqual(raw_e2e.failed_session_units(self.FAILED_PORTAL),
                         ["xdg-desktop-portal.service", "xdg-desktop-portal-gnome.service"])

    def test_a_healthy_or_starting_portal_is_not_a_failure(self):
        healthy = ("Id=xdg-desktop-portal.service\nActiveState=active\nSubState=running\n"
                   "Result=success\n")
        self.assertEqual(raw_e2e.failed_session_units(healthy), [])
        starting = "Id=xdg-desktop-portal.service\nActiveState=activating\nSubState=start\n"
        self.assertEqual(raw_e2e.failed_session_units(starting), [])
        self.assertEqual(raw_e2e.failed_session_units(""), [])

    def test_the_session_state_command_reports_the_portal_the_shell_and_the_coredumps(self):
        command = raw_e2e.session_state_command()
        self.assertIn("xdg-desktop-portal.service", command)
        self.assertIn("at-spi2-registryd.service", command)
        self.assertIn("journalctl --user -b", command)
        self.assertIn("/proc/$p/stack", command)
        self.assertIn("coredumpctl list", command)
        self.assertIn("coredumpctl info --no-pager gnome-shell", command)

    def test_the_session_commands_carry_the_live_session_environment(self):
        # `systemctl --user` without XDG_RUNTIME_DIR answers "Failed to connect
        # to bus" and the report comes back empty, which reads as no failure.
        for command in (raw_e2e.portal_state_command(), raw_e2e.session_state_command()):
            self.assertIn("XDG_RUNTIME_DIR", command)
            self.assertIn("DBUS_SESSION_BUS_ADDRESS", command)

    def test_a_failed_portal_ends_the_wait_with_the_reason(self):
        harness = object.__new__(raw_e2e.Harness)
        harness.portal_failed_at = None
        harness.ssh = lambda *args, **kwargs: self.FAILED_PORTAL
        # The first failure only starts the grace period: the portal can still
        # come back, and the installer can open its window without one.
        self.assertIsNone(harness.live_session_stall())
        harness.portal_failed_at = time.monotonic() - raw_e2e.PORTAL_GRACE - 1
        message = harness.live_session_stall()
        self.assertIn("xdg-desktop-portal.service", message)
        self.assertIn("portal", message)

    def test_a_healthy_portal_never_stalls_the_wait(self):
        harness = object.__new__(raw_e2e.Harness)
        harness.portal_failed_at = None
        harness.ssh = lambda *args, **kwargs: (
            "Id=xdg-desktop-portal.service\nActiveState=active\nSubState=running\nResult=success\n")
        self.assertIsNone(harness.live_session_stall())

    def test_the_atspi_desktop_lists_the_applications_it_has(self):
        harness = object.__new__(raw_e2e.Harness)
        harness.atspi = lambda *args, **kwargs: {"error": "no application matching 'setup'",
                                                  "apps": ["Firefox", "org.gnome.Nautilus"]}
        self.assertEqual(harness.atspi_apps(None), ["Firefox", "org.gnome.Nautilus"])

    def test_the_stage_two_failure_path_collects_the_live_session_state(self):
        source = (RAW / "raw_e2e.py").read_text()
        self.assertIn("lambda: self.live_session_diagnose(runner, label)", source)
        self.assertIn("stall=self.live_session_stall", source)


class EncryptedInstallTests(unittest.TestCase):
    """An encrypted disk boots only after its recovery key is enrolled and the blank password is gone."""

    def test_boot_publication_requires_verified_enrollment(self):
        post = POST_INSTALL.read_text()
        self.assertIn('mv "$efi/EFI" "$efi/utah-pending"', post)
        self.assertLess(post.index('    verify_enrollment\n'), post.index('mv "$efi/utah-pending" "$efi/EFI"'))
        self.assertLess(post.index('mv "$efi/utah-pending" "$efi/EFI"'), post.index('    publish_boot\n'))
        patch = (RAW / "gnome-setup-boot.patch").read_text()
        self.assertIn("publish_installed_boot().await?", patch)
        self.assertIn("Ok(()) => self.obj().go_next()", patch)

    def test_blank_password_check_only_accepts_a_wrong_password(self):
        post = POST_INSTALL.read_text()
        probe = post.split('python3 - "$root_part" "$@" <<\'PY\'\n')[1].split("\nPY\n")[0]
        for result in (0, 1, -1, -5):
            with self.subTest(result=result), mock.patch("ctypes.CDLL") as library:
                lib = library.return_value
                lib.crypt_init.return_value = lib.crypt_load.return_value = 0
                lib.crypt_activate_by_passphrase.return_value = result
                with mock.patch.object(sys, "argv", ["probe", "disk"]):
                    if result == -1:
                        exec(probe)
                    else:
                        with self.assertRaises(SystemExit):
                            exec(probe)
                lib.crypt_activate_by_passphrase.assert_called_once_with(mock.ANY, None, -1, b"", 0, 0)
                lib.crypt_free.assert_called_once()

    def test_enrollment_gate_checks_slots_and_blank_password(self):
        post = POST_INSTALL.read_text()
        gate = post[post.index("verify_enrollment()"):post.index("# Stage the whole EFI tree")]
        recovery = {"type": "systemd-recovery", "keyslots": ["2"]}
        tpm = {"type": "systemd-tpm2", "keyslots": ["1"]}
        for tokens, slots, tpm2, blank_rejected, accepted in (
            ([recovery, tpm], "12", 1, True, True),
            ([recovery], "12", 0, True, True),
            ([recovery], "12", 0, False, False),
            ([recovery, tpm], "012", 1, True, False),
            ([recovery], "012", 0, True, False),
            ([recovery], "12", 1, True, False),
            ([tpm], "12", 1, True, False),
            ([recovery], "2", 0, True, False),
            ([recovery, {"type": "unknown", "keyslots": ["1"]}], "12", 0, True, False),
        ):
            with self.subTest(tokens=tokens, slots=slots, tpm2=tpm2, blank_rejected=blank_rejected):
                metadata = {"tokens": dict(enumerate(tokens)), "keyslots": dict.fromkeys(slots)}
                script = f"""
                set -euo pipefail
                root_part=test
                target=test
                tpm2={tpm2}
                luks=1
                esp=test
                efi=$PWD
                receipt=prepared
                echo "root esp $tpm2" > "$receipt"
                mkdir utah-pending
                cryptsetup() {{ if [[ $1 == luksUUID ]]; then echo root; else cat; fi; }}
                blkid() {{ echo esp; }}
                mount() {{ :; }}
                umount() {{ :; }}
                log() {{ :; }}
                empty_passphrase() {{ {"true" if blank_rejected else "false"}; }}
                {gate}
                """
                with tempfile.TemporaryDirectory() as tmp:
                    result = subprocess.run(["bash", "-c", script], input=json.dumps(metadata),
                                            cwd=tmp, text=True, capture_output=True)
                    self.assertEqual(result.returncode == 0, accepted, result.stderr)
                    self.assertEqual((Path(tmp) / "EFI").exists(), accepted)
                    self.assertEqual((Path(tmp) / "utah-pending").exists(), not accepted)

    def test_a_leftover_receipt_does_not_block_a_reinstall(self):
        post = POST_INSTALL.read_text()
        gate = post[post.index("verify_enrollment()"):post.index("# Stage the whole EFI tree")]
        for luks, root, esp in ((1, "new", "esp"), (1, "root", "new"), (0, "root", "esp")):
            with self.subTest(luks=luks, root=root, esp=esp):
                script = f"""
                set -euo pipefail
                root_part=test
                target=test
                luks={luks}
                esp=test
                efi=$PWD
                receipt=prepared
                echo "root esp 0" > "$receipt"
                mkdir utah-pending
                cryptsetup() {{ echo {root}; }}
                blkid() {{ echo {esp}; }}
                mount() {{ exit 9; }}
                log() {{ :; }}
                {gate}
                echo prepare
                """
                with tempfile.TemporaryDirectory() as tmp:
                    result = subprocess.run(["bash", "-c", script], cwd=tmp, text=True, capture_output=True)
                    self.assertEqual((result.returncode, result.stdout), (0, "prepare\n"), result.stderr)
                    self.assertFalse((Path(tmp) / "prepared").exists())
                    self.assertFalse((Path(tmp) / "EFI").exists())


class OptionalEncryptionTests(unittest.TestCase):
    """gnome-setup's "Encrypt Disk" switch: encrypted by default, the user may turn it off.

    Utah's tests of utah#1655, less its check of Utah's own workflow's
    unencrypted leg: this repo's E2E runs with the default (--encryption on)."""

    definitions = RAW / "src/usr/libexec/utah-live-definitions"
    post = RAW / "src/usr/libexec/utah-sysinstall-post"
    bios = "21686148-6449-6e6f-744e-656564454649"
    table = {"partitiontable": {"sectorsize": 512, "partitions": [
        {"node": "/dev/vda1", "type": "21686148-6449-6E6F-744E-656564454649",
         "uuid": "0A0A0A0A-0000-4000-8000-000000000001", "size": 2048, "name": "BIOS-BOOT"},
        {"node": "/dev/vda2", "type": "C12A7328-F81F-11D2-BA4B-00A0C93EC93B",
         "uuid": "0A0A0A0A-0000-4000-8000-000000000002", "size": 1024000, "name": "EFI-SYSTEM"},
        {"node": "/dev/vda3", "type": "0FC63DAF-8483-4772-8E79-3D69D8477DE4",
         "uuid": "0A0A0A0A-0000-4000-8000-000000000003", "size": 2048000, "name": "boot"},
        {"node": "/dev/vda4", "type": "4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709",
         "uuid": "0A0A0A0A-0000-4000-8000-000000000004", "size": 9000000, "name": "root"},
    ]}}

    def generate(self, tpm2):
        """Run utah-live-definitions' generator over a medium's sfdisk table."""
        text = self.definitions.read_text()
        script = text[text.index("<<'PY'\n") + len("<<'PY'\n"):text.index("\nPY\n")]
        with tempfile.TemporaryDirectory() as d:
            out, plain = Path(d) / "repart.d", Path(d) / "repart-unencrypted.d"
            out.mkdir()
            plain.mkdir()
            subprocess.run([sys.executable, "-", str(out), "/dev/vda4", "1" if tpm2 else "0", self.bios,
                            json.dumps(self.table), str(plain)], input=script, text=True, check=True)
            return ({f.name: f.read_text() for f in sorted(out.iterdir())},
                    {f.name: f.read_text() for f in sorted(plain.iterdir())})

    def test_both_definition_sets_copy_the_same_partitions_only_one_encrypts_the_root(self):
        for tpm2, encrypt in ((True, ["Encrypt=key-file+tpm2", "TPM2PCRs=7"]), (False, ["Encrypt=key-file"])):
            with self.subTest(tpm2=tpm2):
                encrypted, plain = self.generate(tpm2)
                self.assertEqual(sorted(encrypted), ["02-copy.conf", "03-copy.conf", "04-copy.conf"])
                self.assertEqual(sorted(plain), sorted(encrypted))
                for name in ("02-copy.conf", "03-copy.conf"):
                    self.assertEqual(plain[name], encrypted[name])
                root = encrypted["04-copy.conf"].splitlines()
                self.assertEqual(root[-len(encrypt):], encrypt)
                self.assertEqual(plain["04-copy.conf"].splitlines(), root[:-len(encrypt)])
                self.assertIn("CopyBlocks=/dev/disk/by-partuuid/0a0a0a0a-0000-4000-8000-000000000004",
                              plain["04-copy.conf"])
                for text in plain.values():
                    self.assertNotIn("Encrypt=", text)
                    self.assertNotIn("TPM2PCRs=", text)

    def test_gnome_setup_is_pointed_at_the_unencrypted_definitions(self):
        pages = configparser.ConfigParser(interpolation=None)
        pages.read_string((RAW / "src/usr/share/utah/gnome-setup/pages.conf").read_text())
        path = pages["page:installer"]["unencrypted-definitions"]
        self.assertEqual(path, "/run/utah-live/repart-unencrypted.d")
        self.assertEqual(path, raw_e2e.PLAIN_DEFINITIONS)
        self.assertIn(f"out_plain={path}\n", self.definitions.read_text())
        steps = pages["modes"]["live-initial-setup"].split(";")
        self.assertLess(steps.index("installer"), steps.index("disk-passphrase"))

    def test_post_install_takes_a_plain_btrfs_root_and_leaves_luks_settings_to_luks(self):
        lines = self.post.read_text().splitlines()
        self.assertIn('    elif [[ "${fstype}" == crypto_LUKS ]]; then root_part="${part}" luks=1', lines)
        self.assertIn('    elif [[ "${fstype}" == btrfs ]]; then root_part="${part}"', lines)
        self.assertIn('    root_dev="${root_part}"', lines)
        guarded = set()
        for start, line in enumerate(lines):
            if line == 'if [[ "${luks}" == 1 ]]; then':
                end = next(i for i in range(start, len(lines)) if lines[i] in ("fi", "else"))
                guarded.update(range(start, end))
        for needle in ("empty_passphrase \"$mapper\"", 'root_dev="/dev/mapper/',
                       "rd.luks.uuid=${luks_uuid}", '>"$d/etc/crypttab"'):
            with self.subTest(needle=needle):
                at = [i for i, line in enumerate(lines) if needle in line]
                self.assertTrue(at)
                self.assertTrue(all(i in guarded for i in at), f"{needle!r} runs for a plain root too")
        self.assertIn('[[ "${luks}" == 0 ]] || cryptsetup close "${mapper}"', lines)

    def test_the_harness_takes_the_encryption_mode(self):
        base = ["--raw", "m.raw", "--work", "w", "--candidate", "r@sha256:0", "--ssh-key", "k"]
        self.assertEqual(raw_e2e.arg_parser().parse_args(base).encryption, "on")
        self.assertEqual(raw_e2e.arg_parser().parse_args(base + ["--encryption", "off"]).encryption, "off")
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            raw_e2e.arg_parser().parse_args(base + ["--encryption", "maybe"])

    def test_unencrypted_boots_expect_no_prompt_at_all(self):
        phases = ("first boot", "after bootc switch", "after bootc rollback")
        plain = raw_e2e.unlock_plan(False, tpm=True)
        self.assertEqual([plain[p][0] for p in phases], ["none"] * 3)
        self.assertEqual([raw_e2e.unlock_plan(True, tpm=True)[p][0] for p in phases], ["tpm", "recovery", "tpm"])
        self.assertEqual([raw_e2e.unlock_plan(True, tpm=False)[p][0] for p in phases], ["pin", "recovery", "pin"])
        self.assertEqual(raw_e2e.unlock_plan(True, tpm=False)["first boot"][1], "12-first-boot-luks-prompt")
        self.assertEqual(len({label for _, label in plain.values()}), 3)

    def test_a_plain_root_has_no_dm_crypt_crypttab_or_luks_karg(self):
        clean = raw_e2e.parse_facts("root_source=/dev/vda4\nroot_types=part disk \ncrypttab=\nluks_kargs=\n")
        self.assertEqual(raw_e2e.plain_root_problems(clean), [])
        for facts, problem in (
            ({**clean, "root_source": "/dev/mapper/luks-1", "root_types": "crypt part disk"}, "dm-crypt"),
            ({**clean, "crypttab": "luks-1 UUID=1 none discard;"}, "/etc/crypttab"),
            ({**clean, "luks_kargs": "rd.luks.uuid=1"}, "rd.luks.uuid=1"),
            ({**clean, "root_types": ""}, "no block device"),
        ):
            with self.subTest(problem=problem):
                problems = raw_e2e.plain_root_problems(facts)
                self.assertEqual(len(problems), 1)
                self.assertIn(problem, problems[0])
        self.assertIn("lsblk -nso TYPE", raw_e2e.PLAIN_ROOT_FACTS)

    @staticmethod
    def switch_nodes(checked, role="switch"):
        states = ["sensitive", "showing"] + (["checked"] if checked else [])
        return [{"path": "0.1", "role": "label", "name": "Encrypt Disk", "text": "Encrypt Disk",
                 "ext": [0, 0, 10, 10], "states": ["sensitive", "showing"]},
                {"path": "0.0", "role": role, "name": "Encrypt Disk", "text": "",
                 "ext": [0, 0, 100, 40], "states": states}]

    def test_the_switch_is_found_by_role_not_by_its_title_label(self):
        for role in raw_e2e.SWITCH_ROLES:
            with self.subTest(role=role):
                self.assertEqual(raw_e2e.encrypt_switch(self.switch_nodes(True, role))["path"], "0.0")
        self.assertIsNone(raw_e2e.encrypt_switch(self.switch_nodes(True)[:1]))
        self.assertTrue(raw_e2e.switch_is(True)(self.switch_nodes(True)))
        self.assertFalse(raw_e2e.switch_is(False)(self.switch_nodes(True)))
        self.assertTrue(raw_e2e.switch_is(False)(self.switch_nodes(False)))

    @staticmethod
    def harness(encrypt):
        harness = object.__new__(raw_e2e.Harness)
        harness.encrypt = encrypt
        harness.results = raw_e2e.Results("gui")
        harness.press = mock.Mock()
        harness.shot = mock.Mock()
        return harness

    def test_the_switch_is_on_by_default_and_turned_off_only_when_asked(self):
        on = self.harness(True)
        self.assertTrue(on.choose_encryption(None, self.switch_nodes(True), 0))
        on.press.assert_not_called()
        self.assertEqual(on.results.encryption["switch_default"], "on")
        off = self.harness(False)
        self.assertFalse(off.choose_encryption(None, self.switch_nodes(True), 0))
        args, kwargs = off.press.call_args
        self.assertEqual(args[1:3], (raw_e2e.GS_APP, "Encrypt Disk"))
        self.assertEqual(kwargs["role"], "switch")
        self.assertTrue(off.choose_encryption(None, self.switch_nodes(False), 5))
        self.assertEqual(off.press.call_count, 1)
        with self.assertRaises(raw_e2e.Fail):
            self.harness(True).choose_encryption(None, self.switch_nodes(False), 0)

    def test_a_disk_page_without_the_switch_fails_after_a_grace(self):
        harness = self.harness(True)
        self.assertFalse(harness.choose_encryption(None, [], 5))
        with self.assertRaises(raw_e2e.Fail):
            harness.choose_encryption(None, [], 30)

    def test_the_confirmation_must_not_contradict_the_switch(self):
        def says(text):
            return raw_e2e.confirm_says([{"name": "", "text": text}])
        self.assertEqual(says("Erase all data? The disk will not be encrypted."), "unencrypted")
        self.assertEqual(says("The disk will be encrypted, and you will need to save a recovery key."), "encrypted")
        self.assertIsNone(says("Begin Installation?"))
        # Neither sentence may make the confirmation read as another page.
        for text in (raw_e2e.CONFIRM_ENCRYPTED_TEXT, raw_e2e.CONFIRM_PLAIN_TEXT):
            nodes = [{"path": "0", "role": "label", "name": "Begin Installation?", "text": "",
                      "states": ["showing"]},
                     {"path": "1", "role": "label", "name": text, "text": "", "states": ["showing"]}]
            self.assertIs(raw_e2e.classify_setup_page(nodes), raw_e2e.Page.CONFIRM)


if __name__ == "__main__":
    unittest.main()
