"""Tests for live ISO build correctness — regression guards for cross-distro support.

These tests ensure that changes made to support Fedora/CentOS-based images
(bluefin, bluefin-lts-hwe) do not break the existing GnomeOS/dakota pipeline.

Covered invariants
------------------
1. Boot cmdline uses LABEL=<variant volume label>, NOT CDLABEL= (cdrom_id-based) or
   /dev/sr0 (optical-only).
   - CDLABEL= requires the cdrom_id udev helper, which fails with the
     Debian-built initramfs on GnomeOS native kernels.
   - /dev/sr0 only exists for optical drives; USB flash drive boots
     present the ISO as /dev/sdX and silently black-screen when /dev/sr0
     is not found (regression introduced post-alpha2).
   - LABEL= uses blkid (any block device) and works on USB, optical, QEMU.
2. xfsprogs (mkfs.xfs) is present in the Containerfile's build stage so
   fisherman's XFS preflight check passes on images that don't ship it.
3. Initramfs selection logic: Containerfile tries native dracut first
   (for Fedora/RPM images) and falls back to Debian cross-build (for
   GnomeOS images that have no package manager).
4. configure-live.sh shell syntax is valid for all target distros.
5. Variant config files are complete and consistent for known variants.
6. Release builds keep debug-only SSH/password config inside the DEBUG guard.
7. build-iso.yml uploads to R2 only after the full install + verify gates pass.

live/src/ is the single source of truth for the live ISO source tree; there is
no second copy to keep in sync.
"""

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).parent.parent
LIVE_BUILD_ISO = REPO / "live" / "src" / "build-iso.sh"
CONTAINERFILE = REPO / "live" / "Containerfile"
CONFIGURE_LIVE = REPO / "live" / "src" / "configure-live.sh"
GUI_E2E_JUSTFILE = REPO / "justfile"
BUILD_ISO_WORKFLOW = REPO / ".github" / "workflows" / "build-iso.yml"
BUILD_ISO_UTAH_WORKFLOW = REPO / ".github" / "workflows" / "build-iso-utah.yml"
TEST_LUKS_WORKFLOW = REPO / ".github" / "workflows" / "test-luks-install.yml"
TEST_PLAIN_WORKFLOW = REPO / ".github" / "workflows" / "test-plain-install.yml"
LIVE_LUKS_UNLOCK = REPO / "live" / "src" / "luks-unlock.py"
BUILD_LIVE_SQUASHFS = REPO / "scripts" / "build-live-squashfs.sh"
ISO_SD_BOOT = REPO / "scripts" / "iso-sd-boot.sh"
FISHERMAN_INSTALL = REPO / "scripts" / "fisherman-install.sh"
PAYLOAD_OCI = REPO / "scripts" / "payload-oci.sh"
README = REPO / "README.md"

# Variant directories that must be fully configured.
KNOWN_VARIANTS = ["dakota", "bluefin", "bluefin-lts-hwe", "utah"]

# Required files in every variant directory.
VARIANT_REQUIRED_FILES = ["payload_ref", "live_target", "tag", "registry"]

# Required files in live/src/<variant>/ for every non-dakota variant.
LIVE_SRC_VARIANT_FILES = [
    "base_imgref",
    "nvidia_imgref",
    "bootloader",
    "composefs",
    "images.json",
]

# Keys owned by the top-level <variant>/ directory. Nothing reads them from
# live/src/<variant>/, so a copy there is an unreconciled duplicate.
NAMESPACE_A_ONLY_FILES = ["payload_ref", "live_target", "live_title", "live_label", "registry", "tag"]

# Scalar files nothing reads. flatpak_var_path is taken from images.json.
UNREAD_LIVE_SRC_FILES = ["flatpak_var_path"]


def strip_yaml_comments(text: str) -> str:
    """Drop whole-line YAML comments so retired (commented-out) entries are invisible."""
    return "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )


def active_matrix_variants(workflow_text: str) -> set:
    """Variant names present as live (uncommented) matrix entries in a workflow."""
    return set(re.findall(r"- variant:\s*(\S+)", strip_yaml_comments(workflow_text)))


class TestVolumeLabelPerVariant(unittest.TestCase):
    """Each variant has its own ISO volume label; build-iso.sh, the kernel
    cmdline and the dracut hook must all use one value (no hardcoded label)."""

    LABEL_RE = re.compile(r"^[A-Z0-9_]{1,32}$")

    def _variant_labels(self):
        labels = {}
        for p in sorted(REPO.glob("*/live_title")):
            f = p.parent / "live_label"
            self.assertTrue(f.is_file(), f"{p.parent.name}: missing live_label")
            labels[p.parent.name] = f.read_text().strip()
        return labels

    def test_every_variant_has_valid_unique_label(self):
        labels = self._variant_labels()
        self.assertTrue(labels)
        for name, label in labels.items():
            self.assertRegex(label, self.LABEL_RE, f"{name}: bad ISO volume label")
        self.assertEqual(len(set(labels.values())), len(labels), f"duplicate labels: {labels}")
        self.assertEqual(labels.get("dakota"), "DAKOTA_LIVE")

    def test_build_iso_uses_label_variable_everywhere(self):
        text = LIVE_BUILD_ISO.read_text()
        code = [l for l in text.splitlines() if not l.strip().startswith("#")]
        joined = "\n".join(code)
        self.assertIn('-V "${LABEL}"', joined)
        self.assertEqual(joined.count("root=live:LABEL=${LABEL}"), 2)
        self.assertNotIn("root=live:LABEL=DAKOTA_LIVE", joined)
        self.assertIn("--label)", joined)

    def test_dracut_hook_reads_label_from_cmdline(self):
        hook = (REPO / "live/src/dracut/95dakota-isofile/dakota-isofile.sh").read_text()
        self.assertIn('root=live:LABEL=*) LABEL="${arg#root=live:LABEL=}"', hook)


class TestBootCmdline(unittest.TestCase):
    """Ensure LABEL=<variant volume label> is used (not CDLABEL= or /dev/sr0).

    /dev/sr0 is optical-only and silently fails on USB flash drive boots
    (regression post-alpha2). CDLABEL= requires cdrom_id which is broken
    in the Debian-built initramfs on GnomeOS kernels. LABEL= uses blkid
    and works on any block device.
    """

    def _check_boot_root(self, path: Path):
        content = path.read_text()
        for line in content.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            self.assertNotIn(
                "CDLABEL=", stripped,
                f"{path.name}: found CDLABEL= — use LABEL= (blkid-based, works on USB): {stripped!r}",
            )
            self.assertNotIn(
                "root=live:/dev/sr0", stripped,
                f"{path.name}: found root=live:/dev/sr0 — breaks USB flash drive boots, "
                f"use root=live:LABEL=${{LABEL}}: {stripped!r}",
            )

    def _check_has_label(self, path: Path):
        content = path.read_text()
        label_lines = [
            ln for ln in content.splitlines()
            if "root=live:LABEL=${LABEL}" in ln and not ln.strip().startswith("#")
        ]
        self.assertGreaterEqual(
            len(label_lines), 2,
            f"{path.name}: expected ≥2 boot entries with root=live:LABEL=${{LABEL}} "
            f"(BLS + loopback), found {len(label_lines)}.",
        )

    def test_live_build_iso_uses_label_not_cdlabel_or_sr0(self):
        """live/src/build-iso.sh must use LABEL=, not CDLABEL= or /dev/sr0."""
        self._check_boot_root(LIVE_BUILD_ISO)

    def test_live_build_iso_contains_label_root(self):
        """live/src/build-iso.sh boot entries must use root=live:LABEL=${LABEL} (the variant label)."""
        self._check_has_label(LIVE_BUILD_ISO)


    def _check_nvidia_modeset(self, path):
        content = path.read_text()
        boot_lines = [
            ln for ln in content.splitlines()
            if ("options " in ln or "linux " in ln)
            and "root=live:" in ln
            and not ln.strip().startswith("#")
        ]
        missing = [ln for ln in boot_lines if "nvidia-drm.modeset=1" not in ln]
        self.assertEqual(
            missing, [],
            f"{path.name}: boot entries missing nvidia-drm.modeset=1 "
            "(causes black screen on NVIDIA hardware):\n"
            + "\n".join(missing),
        )

    def test_live_build_iso_has_nvidia_drm_modeset(self):
        """All live/src/build-iso.sh boot entries must include nvidia-drm.modeset=1."""
        self._check_nvidia_modeset(LIVE_BUILD_ISO)


class TestXfsprogs(unittest.TestCase):
    """Ensure mkfs.xfs is present in the live environment."""

    def test_containerfile_installs_xfsprogs_in_debian_stage(self):
        """Debian initramfs-builder stage must install xfsprogs."""
        content = CONTAINERFILE.read_text()
        # Look only at the Debian stage: comments in the final stage also
        # name xfsprogs.
        debian = content.split("AS initramfs-builder", 1)[1].split(
            "\nFROM ", 1
        )[0]
        self.assertIn(
            "xfsprogs",
            debian,
            "xfsprogs must be in the Debian apt-get install list so mkfs.xfs "
            "is available to COPY into the final image. Without it, fisherman's "
            "XFS preflight check fails on images that don't ship xfsprogs "
            "(e.g. GnomeOS/dakota after the XFS-default change).",
        )

    def test_containerfile_copies_mkfs_xfs_to_final_stage(self):
        """Final stage must COPY mkfs.xfs from the Debian builder stage."""
        content = CONTAINERFILE.read_text()
        self.assertIn(
            "mkfs.xfs",
            content,
            "The final Containerfile stage must COPY /usr/sbin/mkfs.xfs from "
            "the initramfs-builder so it is present in the live squashfs.",
        )

    def test_containerfile_copies_mkfs_xfs_shared_libs(self):
        """Final stage must COPY the Debian-specific shared library deps of mkfs.xfs.

        mkfs.xfs needs: libblkid.so.1  libuuid.so.1  libinih.so.1  liburcu.so.8

        libblkid.so.1 and libuuid.so.1 are provided by the TARGET base image
        (freedesktop-sdk for dakota, Fedora for bluefin) at the correct version.
        Do NOT copy them from Debian — the Debian bookworm version only has
        BLKID_2_21 while the system sfdisk/libfdisk requires BLKID_2_40, and
        overwriting the system copy breaks sfdisk with "version BLKID_2_40 not found".

        Only libinih.so.1 and liburcu.so.8 must be copied from Debian:
          - libinih: Fedora ships libinih.so.0, xfsprogs needs .so.1
          - liburcu: not always present in base images
        """
        content = CONTAINERFILE.read_text()
        # These two are genuinely absent/wrong-version in target base images.
        required_from_debian = [
            "libinih.so",
            "liburcu.so",
        ]
        for lib in required_from_debian:
            self.assertIn(
                lib,
                content,
                f"Containerfile final stage is missing COPY for {lib} — "
                "mkfs.xfs will fail at runtime. Add it to the COPY block.",
            )
        # libblkid and libuuid must NOT be copied from Debian — base image
        # provides a newer version; overwriting breaks sfdisk (BLKID_2_40).
        # Look at every non-comment line, so a one-line COPY and a file
        # inside a multi-line COPY block are both caught. Comment lines are
        # skipped because the Containerfile names libblkid in prose.
        code_lines = [
            line for line in content.splitlines()
            if not line.lstrip().startswith("#")
        ]
        for lib in ("libblkid.so", "libuuid.so"):
            offenders = [
                line.strip() for line in code_lines
                if f"x86_64-linux-gnu/{lib}" in line
            ]
            self.assertEqual(
                offenders,
                [],
                f"Containerfile must not copy {lib} from Debian — base image "
                "ships a newer version; overwriting it breaks sfdisk.",
            )


class TestInitramfsSelectionLogic(unittest.TestCase):
    """Verify the native-vs-Debian dracut selection logic in Containerfile."""

    def setUp(self):
        self.content = CONTAINERFILE.read_text()

    def _debian_stage(self):
        """Text of the Debian initramfs-builder stage only."""
        return self.content.split("AS initramfs-builder", 1)[1].split(
            "\nFROM ", 1
        )[0]

    def test_native_dracut_stage_exists(self):
        """Containerfile must have an initramfs-native stage."""
        self.assertIn(
            "AS initramfs-native",
            self.content,
            "Missing 'AS initramfs-native' stage. Native dracut build is "
            "required for Fedora-based images (bluefin/bluefin-lts-hwe) to get "
            "correct udev rules matching the Fedora kernel.",
        )

    def test_native_stage_tries_dnf_install(self):
        """Native stage must attempt to install dracut-live via dnf."""
        self.assertIn(
            "dracut-live",
            self.content,
            "initramfs-native stage must install dracut-live so the "
            "dmsquash-live dracut module is available on Fedora images.",
        )

    def test_native_stage_writes_dracut_status(self):
        """Native stage must write a dracut-status file for the Debian stage."""
        self.assertIn(
            "dracut-status",
            self.content,
            "initramfs-native stage must write /tmp/dracut-status ('native' or "
            "'debian') so the Debian stage knows whether to cross-build or use "
            "the natively-built initramfs.",
        )

    def test_native_stage_includes_live_filesystems(self):
        """Native dracut must include filesystems needed to mount the ISO."""
        native = self.content.split("AS initramfs-native", 1)[1].split(
            "FROM debian:", 1
        )[0]
        self.assertIn(
            '--filesystems "iso9660 squashfs"',
            native,
            "Native dracut must include iso9660 or live boot cannot mount the ISO.",
        )

    def test_initramfs_forces_iso9660_driver_early(self):
        """Live boot must load isofs before mounting the ISO."""
        force_lines = [
            line for line in self.content.splitlines() if "--force-drivers" in line
        ]
        self.assertGreaterEqual(len(force_lines), 2)
        for line in force_lines:
            self.assertIn("isofs", line)

    def test_debian_stage_reads_dracut_status(self):
        """Debian stage must check dracut-status to decide whether to cross-build."""
        # Look only at the Debian stage: the native stage writes dracut-status
        # and the final stage reads it too.
        self.assertIn(
            "if grep -q debian /tmp/dracut-status",
            self._debian_stage(),
            "initramfs-builder (Debian) stage must read dracut-status and "
            "only run the cross-build when native dracut was unavailable.",
        )

    def test_debian_stage_fallback_includes_dmsquash_live(self):
        """Debian cross-build must add the dmsquash-live dracut module."""
        add_lines = [
            line for line in self._debian_stage().splitlines()
            if '--add "' in line
        ]
        self.assertTrue(
            any("dmsquash-live" in line for line in add_lines),
            "Debian dracut cross-build must include --add 'dmsquash-live' "
            "for the live boot to work.",
        )

    def test_every_initramfs_build_adds_dakota_isofile(self):
        """Both dracut calls must build in the Ventoy/file-backed boot module.

        loopback.cfg passes rd.dakota.isofile= on the kernel command line; only
        the 95dakota-isofile module reads it. A Containerfile rewrite once
        dropped the module silently, leaving file-backed ISO boot broken.
        """
        add_lines = [
            line for line in self.content.splitlines()
            if '--add "' in line
        ]
        self.assertGreaterEqual(
            len(add_lines), 2,
            "Native and Debian initramfs builds must both declare --add modules.",
        )
        for line in add_lines:
            self.assertIn("dakota-isofile", line)

    def test_dakota_isofile_module_copied_into_each_dracut_stage(self):
        """Each stage that runs dracut must have the module in modules.d."""
        copy = (
            "COPY src/dracut/95dakota-isofile "
            "/usr/lib/dracut/modules.d/95dakota-isofile"
        )
        self.assertTrue(
            (REPO / "live" / "src" / "dracut" / "95dakota-isofile"
             / "module-setup.sh").is_file()
        )
        native = self.content.split("AS initramfs-native", 1)[1].split(
            "FROM debian:", 1
        )[0]
        debian = self.content.split("AS initramfs-builder", 1)[1].split(
            "\nFROM ", 1
        )[0]
        for name, stage in (("initramfs-native", native),
                            ("initramfs-builder", debian)):
            self.assertIn("dracut -v", stage)
            self.assertIn(copy, stage, f"{name} must COPY the dakota-isofile module")
            self.assertLess(
                stage.index(copy), stage.index("dracut -v"),
                f"{name} must COPY the module before running dracut",
            )

    def test_debian_stage_does_not_add_virtio_modules(self):
        """Debian cross-build must NOT add virtio modules (breaks GnomeOS boot).

        GnomeOS kernels have virtio_scsi/pci/blk built-in. Adding them via
        --add-drivers causes dracut to fail silently for built-in modules,
        producing a broken initramfs that can't enumerate the SCSI CD device.
        """
        # Find the Debian dracut RUN block
        in_debian_run = False
        for line in self.content.splitlines():
            if "Cross-building initramfs" in line or (
                "DRACUT_NO_XATTR" in line and "add-drivers" in line
            ):
                in_debian_run = True
            if in_debian_run:
                self.assertNotIn(
                    "virtio_scsi",
                    line,
                    "Debian dracut cross-build must NOT include virtio_scsi "
                    "in --add-drivers — it is built-in on GnomeOS kernels and "
                    "adding it breaks the initramfs module resolution.",
                )
                if line.strip().endswith(";") or line.strip() == "fi;":
                    break

    def test_initramfs_includes_iso9660_filesystem_driver(self):
        """Both initramfs paths must include Linux's isofs module."""
        driver_lines = [
            line for line in self.content.splitlines() if "--add-drivers" in line
        ]
        self.assertGreaterEqual(
            len(driver_lines),
            2,
            "Native and Debian initramfs builds must declare filesystem drivers.",
        )
        for line in driver_lines:
            self.assertIn(
                "isofs",
                line,
                "ISO9660 support requires Linux's isofs kernel module.",
            )

    def test_initramfs_forces_iso9660_driver_early(self):
        """Live boot must load isofs before mounting the ISO."""
        force_lines = [
            line for line in self.content.splitlines() if "--force-drivers" in line
        ]
        self.assertGreaterEqual(len(force_lines), 2)
        for line in force_lines:
            self.assertIn("isofs", line)


class TestStoreReadOnlyBind(unittest.TestCase):
    """The embedded store must be bind-mounted read-only at live boot.

    Fisherman's bound-store preflight requires the store on a read-only
    filesystem, but the live overlay is always writable. Without the
    read-only bind the installer refuses every offline install (proven by
    CI E2E). The unit only activates when a store is embedded, so
    non-composefs variants are unaffected.
    """

    def test_store_mount_unit_is_read_only_bind(self):
        text = CONFIGURE_LIVE.read_text()
        self.assertIn("Where=/var/lib/containers/storage", text)
        self.assertIn("What=/run/bootcmedia/var/lib/containers/storage", text)
        self.assertIn("Options=bind,ro", text)
        self.assertIn(
            "ConditionPathExists=/run/bootcmedia/var/lib/containers/storage",
            text,
        )
        self.assertIn("Before=live-media-setup.service", text)

    def test_store_lock_dir_created_via_tmpfiles(self):
        text = CONFIGURE_LIVE.read_text()
        self.assertIn("bootc-media-locks.conf", text)
        self.assertIn("d /run/bootc-installer-media-locks ", text)


class TestConfigureLiveSyntax(unittest.TestCase):
    """configure-live.sh must have valid bash syntax."""

    def test_configure_live_bash_syntax(self):
        """bash -n must pass on configure-live.sh."""
        result = subprocess.run(
            ["bash", "-n", str(CONFIGURE_LIVE)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            result.returncode, 0,
            f"configure-live.sh has bash syntax errors:\n{result.stderr}",
        )

    def test_configure_live_disables_uupd_in_live_session(self):
        """Live boots must scope uupd off so it never reports update failures.

        On live media uupd has nothing valid to update, so it fails and raises
        "Some System Updates Failed".  Both uupd.service and uupd.timer must carry
        a drop-in that only runs when rd.live.image is absent — that kernel-command-
        line marker is present on live boots and gone after install (the same
        marker var-tmp.mount uses, positively, to stay live-only).
        """
        content = CONFIGURE_LIVE.read_text()
        # The drop-ins are written in a loop over both units, so the unit name
        # appears in the loop header and the drop-in path uses the ${unit} var.
        self.assertIn(
            "for unit in uupd.service uupd.timer",
            content,
            "configure-live.sh must loop over uupd.service and uupd.timer.",
        )
        self.assertIn(
            "${unit}.d/50-dakota-live.conf",
            content,
            "configure-live.sh must write a 50-dakota-live.conf drop-in for each unit.",
        )
        # Each drop-in body runs from its heredoc start to the UUPOF terminator;
        # assert the negated marker is inside that body, not the live-on marker
        # var-tmp.mount uses elsewhere in the file.
        start = content.index("<< 'UUPOF'")
        body = content[start: content.index("\nUUPOF", start)]
        self.assertIn(
            "ConditionKernelCommandLine=!rd.live.image",
            body,
            "uupd drop-in must gate on ConditionKernelCommandLine=!rd.live.image.",
        )
        self.assertNotIn(
            "ConditionKernelCommandLine=rd.live.image",
            body,
            "uupd drop-in must use the negated marker, not the live-on marker.",
        )

    def test_configure_live_reads_variant_dir(self):
        """configure-live.sh must read config from VARIANT_DIR."""
        content = CONFIGURE_LIVE.read_text()
        self.assertIn(
            "VARIANT_DIR",
            content,
            "configure-live.sh must use VARIANT_DIR to read per-variant "
            "config (base_imgref, bootloader, composefs, etc.) so new "
            "variants can be added without modifying the script.",
        )

    def test_configure_live_does_not_hardcode_dakota_imgref(self):
        """configure-live.sh must NOT unconditionally assign dakota image refs.

        The script reads BASE_IMGREF and NVIDIA_IMGREF from VARIANT_DIR config
        files. Having hardcoded dakota values as DEFAULTS (in else branches) is
        acceptable — what must NOT happen is an unconditional assignment that
        would override the variant config for non-dakota images.
        """
        content = CONFIGURE_LIVE.read_text()
        # The VARIANT_DIR block must exist — this is the cross-distro mechanism
        self.assertIn(
            "VARIANT_DIR",
            content,
            "configure-live.sh must use VARIANT_DIR for per-variant config.",
        )
        # Unconditional (top-level) assignment of a dakota-specific ref would
        # be a bug. Look for lines that assign the dakota ref WITHOUT being
        # inside an if/else block (i.e., no leading whitespace from an if branch).
        for line in content.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            # A bare top-level assignment (no indentation) hardcoding dakota is wrong.
            # Indented assignments in else branches are fine as defaults.
            if re.match(
                r'^BASE_IMGREF=["\']ghcr\.io/projectbluefin/dakota',
                stripped,
            ) and not line.startswith(" ") and not line.startswith("\t"):
                self.fail(
                    f"configure-live.sh has an unconditional top-level assignment "
                    f"of a dakota image ref: {stripped!r}. "
                    "This overrides the variant config for non-dakota images. "
                    "Hardcoded values are only acceptable inside else branches "
                    "(indented) as default fallbacks."
                )

    def test_configure_live_handles_usr_local_symlink(self):
        """configure-live.sh must handle /usr/local as a dangling symlink.

        On Fedora Silverblue (bluefin), /usr/local is a symlink to
        /var/usrlocal which doesn't exist at container build time. The script
        must not unconditionally mkdir /usr/local/share/applications.
        """
        content = CONFIGURE_LIVE.read_text()
        # Should use /usr/share/applications instead of /usr/local/share/applications
        # for the installer desktop file
        self.assertNotIn(
            "mkdir -p /usr/local/share/applications",
            content,
            "configure-live.sh must not mkdir /usr/local/share/applications — "
            "on Fedora Silverblue /usr/local is a dangling symlink to "
            "/var/usrlocal which doesn't exist at container build time. "
            "Use /usr/share/applications/ instead.",
        )

    def test_live_session_names_the_variant_it_installs(self):
        """The Utah ISO must not offer to install Dakota."""
        content = CONFIGURE_LIVE.read_text()
        names = content[content.index('TARGET="${TARGET:-'):]
        end = 'VARIANT_NAME="${VARIANT^}"\n'
        names = names[:names.index(end) + len(end)]
        labels = [
            line for line in content.splitlines()
            if re.match(r"(Name=.* Installer|Comment=Install .*)$", line)
        ]
        self.assertEqual(len(labels), 4, labels)
        hostname = next(
            line for line in content.splitlines() if "live-hostname.conf" in line
        ).split(" > ")[0]
        script = f"{names}cat << EOF\n" + "\n".join(labels) + f"\nEOF\n{hostname}\n"

        for target, name in (
            ("", "Dakota"), ("dakota-nvidia", "Dakota"),
            ("utah", "Utah"), ("utah-nvidia-open", "Utah"),
        ):
            with self.subTest(target=target):
                result = subprocess.run(
                    ["bash", "-euc", script], env={**os.environ, "TARGET": target},
                    capture_output=True, text=True, check=True,
                )
                self.assertEqual(
                    sorted(result.stdout.splitlines()),
                    sorted([
                        *[f"Name={name} Installer"] * 3,
                        f"Comment=Install {name} to your computer",
                        f"f /etc/hostname 0644 - - - {name.lower()}-live",
                    ]),
                )

    def test_auto_launched_installer_enables_atspi_only_in_debug_builds(self):
        """Production ISOs must not receive GUI-test AT-SPI forcing."""
        content = CONFIGURE_LIVE.read_text()
        debug_guard = 'if [[ "${DEBUG:-0}" == "1" ]]; then'

        for marker in (
            "--env=GTK_MODULES=atk-bridge",
            "toolkit-accessibility=true",
            "/org/gnome/desktop/interface/toolkit-accessibility",
        ):
            self.assertEqual(
                content.count(marker),
                1,
                f"{marker!r} must occur exactly once so it cannot leak to production.",
            )
            marker_index = content.index(marker)
            guard_index = content.rfind(debug_guard, 0, marker_index)
            self.assertNotEqual(
                guard_index,
                -1,
                f"{marker!r} must be guarded by DEBUG=1.",
            )
            guard_end = content.find("\nfi", guard_index)
            self.assertGreater(
                guard_end,
                marker_index,
                f"{marker!r} must remain inside its DEBUG=1 guard.",
            )
        self.assertIn(
            "Exec=flatpak run ${INSTALLER_ATSPI_ARGS[*]} "
            "--env=BOOTC_CUSTOM_RECIPE=",
            content,
            "The debug-only ATK bridge argument must reach the auto-launch "
            "desktop entry, not only the dock shortcut.",
        )
        self.assertEqual(
            content.count(
                "Exec=flatpak run ${INSTALLER_ATSPI_ARGS[*]} "
                "--env=BOOTC_CUSTOM_RECIPE="
            ),
            2,
            "Both the auto-launch and matching dock entry must retain the "
            "debug-only ATK bridge argument.",
        )


class TestAtspiDriverRuntime(unittest.TestCase):
    """The driver must use a binding the GNOME OS live image already provides."""

    def test_driver_uses_the_gnome_os_gobject_atspi_binding(self):
        """Do not add a cross-distro pyatspi package to the final image."""
        content = (REPO / "scripts" / "atspi-installer-driver.py").read_text()
        self.assertIn(
            'gi.require_version("Atspi", "2.0")',
            content,
            "The driver must select the installed AT-SPI introspection namespace.",
        )
        self.assertIn(
            "from gi.repository import Atspi",
            content,
            "The driver must use GNOME OS's PyGObject binding.",
        )
        self.assertIn(
            "if atspi.init() not in (0, 1):",
            content,
            "The driver must initialize the AT-SPI accessibility bus before "
            "requesting the desktop tree.",
        )
        self.assertNotIn(
            "import pyatspi",
            content,
            "The driver must not rely on an unprovisioned pyatspi package.",
        )
        self.assertIn(
            "node.get_action()",
            content,
            "The driver must use the current GObject-introspection action API.",
        )
        self.assertNotIn(
            "queryAction",
            content,
            "The pyatspi-only action API is unavailable through gi.repository.Atspi.",
        )

    def test_gui_e2e_checks_the_driver_dependency_in_the_debug_iso(self):
        """The GUI test must import its AT-SPI binding in the guest before UI actions."""
        content = GUI_E2E_JUSTFILE.read_text()
        recipe_start = content.index("gui-e2e target:")
        recipe_end = content.index("\n# Boot the live ISO", recipe_start)
        gui_e2e = content[recipe_start:recipe_end]
        debug_iso_check = '[[ -f "{{output_dir}}/{{target}}-debug-live.iso" ]]'
        scratch_prepare = 'echo "Mounting scratch disk (/dev/vdb) over /var/tmp..."'
        scratch_format = "mkfs.ext4 -F /dev/vdb >/dev/null"
        scratch_unmount = "umount /var/tmp 2>/dev/null || true"
        scratch_mount = "mount /dev/vdb /var/tmp"
        dependency_check = "--check-dependencies"
        driver_run = "--timeout 2700"
        driver_status = 'DRIVER_STATUS="${PIPESTATUS[0]}"'
        installer_log_collection = '} > "${INSTALLER_LOG}"'
        driver_failure_exit = 'exit "${DRIVER_STATUS}"'
        bls_patch = 'echo "Patching BLS entries to add serial console..."'

        self.assertIn(
            debug_iso_check,
            gui_e2e,
            "gui-e2e must reject a production ISO before it starts QEMU.",
        )
        self.assertIn(
            dependency_check,
            gui_e2e,
            "gui-e2e must import the driver's AT-SPI binding in the debug guest.",
        )
        self.assertIn(
            scratch_format,
            gui_e2e,
            "gui-e2e must format its dedicated scratch disk in the debug guest.",
        )
        self.assertIn(
            scratch_unmount,
            gui_e2e,
            "gui-e2e must replace the live image's /var/tmp mount safely.",
        )
        self.assertIn(
            scratch_mount,
            gui_e2e,
            "gui-e2e must mount the formatted scratch disk over /var/tmp.",
        )
        self.assertLess(
            gui_e2e.index(scratch_prepare),
            gui_e2e.index(scratch_format),
            "gui-e2e must format /dev/vdb after identifying scratch preparation.",
        )
        self.assertLess(
            gui_e2e.index(scratch_format),
            gui_e2e.index(scratch_unmount),
            "gui-e2e must format the scratch disk before replacing /var/tmp.",
        )
        self.assertLess(
            gui_e2e.index(scratch_unmount),
            gui_e2e.index(scratch_mount),
            "gui-e2e must unmount the live /var/tmp before mounting /dev/vdb.",
        )
        self.assertLess(
            gui_e2e.index(scratch_mount),
            gui_e2e.index(dependency_check),
            "gui-e2e must prepare disk-backed /var/tmp before the AT-SPI probe.",
        )
        self.assertLess(
            gui_e2e.index(scratch_prepare),
            gui_e2e.index(driver_run),
            "gui-e2e must prepare disk-backed /var/tmp before the AT-SPI driver.",
        )
        self.assertLess(
            gui_e2e.index(dependency_check),
            gui_e2e.index(driver_run),
            "The debug ISO dependency check must run before the destructive UI driver.",
        )
        self.assertIn(
            driver_status,
            gui_e2e,
            "gui-e2e must preserve the AT-SPI driver's status from its tee pipeline.",
        )
        self.assertIn(
            installer_log_collection,
            gui_e2e,
            "gui-e2e must collect installer logs after the AT-SPI driver exits.",
        )
        self.assertIn(
            driver_failure_exit,
            gui_e2e,
            "gui-e2e must return the original driver failure after log collection.",
        )
        self.assertLess(
            gui_e2e.index("set +e"),
            gui_e2e.index(driver_run),
            "gui-e2e must temporarily disable errexit around the driver pipeline.",
        )
        self.assertLess(
            gui_e2e.index(driver_run),
            gui_e2e.index(driver_status),
            "gui-e2e must capture the driver status immediately after its pipeline.",
        )
        self.assertLess(
            gui_e2e.index(driver_status),
            gui_e2e.index(installer_log_collection),
            "gui-e2e must collect installer logs after recording driver failure.",
        )
        self.assertLess(
            gui_e2e.index(installer_log_collection),
            gui_e2e.index(driver_failure_exit),
            "gui-e2e must collect installer logs before returning driver failure.",
        )
        self.assertLess(
            gui_e2e.index(driver_failure_exit),
            gui_e2e.index(bls_patch),
            "gui-e2e must not attempt BLS or boot validation after driver failure.",
        )

    def test_configure_live_binds_var_home_while_creating_liveuser(self):
        """configure-live.sh must create liveuser in the runtime-visible home tree.

        The bind/unmount logic must be guarded to avoid unmounting a real
        directory or following symlinks when `/home` already resolves to
        `/var/home` or is already a mountpoint.
        """
        content = CONFIGURE_LIVE.read_text()
        bind_marker = "mount --bind /var/home /home"
        user_marker = "useradd --create-home --uid 1000 --user-group"

        # Ensure the EXIT trap exists so the bind is cleaned up on early exit.
        self.assertIn(
            "trap cleanup_liveuser_home_bind EXIT",
            content,
            "configure-live.sh must install an EXIT trap so /home is unmounted "
            "if liveuser creation exits early.",
        )

        # The script must use canonical path comparison to avoid binding when
        # /home already points to /var/home (symlink case).
        self.assertIn(
            "readlink -f /home",
            content,
            "configure-live.sh must compare canonical paths (readlink -f) to avoid "
            "unsafe bind mounts when /home resolves to /var/home.",
        )

        # The script should check whether /home is already a mountpoint before
        # attempting to bind, using either mountpoint(1) or /proc/mounts grep.
        has_mountpoint_check = (
            "mountpoint -q /home" in content
            or "grep -qs ' /home ' /proc/mounts" in content
        )
        self.assertTrue(
            has_mountpoint_check,
            "configure-live.sh must check whether /home is already a mountpoint "
            "(mountpoint -q /home or grep /proc/mounts) before bind-mounting.",
        )

        # If a bind is performed, both the mount and its unmount must be present
        # and the bind must occur before useradd so the created home lands in
        # the runtime-visible tree.
        self.assertIn(
            bind_marker,
            content,
            "configure-live.sh must bind /var/home onto /home before creating "
            "liveuser so the home directory lands in the runtime-visible tree.",
        )
        self.assertIn(
            "umount /home",
            content,
            "configure-live.sh must unmount the temporary /home bind mount after "
            "the liveuser setup block completes.",
        )
        self.assertLess(
            content.index(bind_marker),
            content.index(user_marker),
            "configure-live.sh must bind /var/home onto /home before useradd runs.",
        )

        # Relabeling should be performed when restorecon is available. Do NOT
        # require SELinux to be enabled on the build host — image builds on
        # non-SELinux hosts still need relabeling when restorecon exists.
        self.assertIn(
            "restorecon -RF /var/home/liveuser",
            content,
            "configure-live.sh must relabel /var/home/liveuser when restorecon is "
            "available so file contexts inside the image are correct (do not gate on selinuxenabled).",
        )


class TestReleaseSafetyInvariants(unittest.TestCase):
    """Release-only security and CI gate invariants."""

    def test_configure_live_debug_only_ssh_bits_do_not_leak_past_debug_block(self):
        """Release builds must keep SSH/password helpers inside DEBUG=1.

        The live ISO may enable SSH/password auth for local E2E, but those
        release-sensitive markers must stay inside the DEBUG guard rather than
        leaking into the always-on section below it.
        """
        content = CONFIGURE_LIVE.read_text()
        split_marker = "\n# Give liveuser passwordless sudo so the live session is fully manageable\n"
        self.assertIn(
            split_marker,
            content,
            "configure-live.sh moved the post-debug boundary comment; update this test.",
        )
        debug_section, release_section = content.split(split_marker, 1)

        debug_only_markers = [
            'echo "liveuser:live" | chpasswd',
            'echo "root:root" | chpasswd',
            'PasswordAuthentication yes',
            'PermitRootLogin yes',
            'debug-ssh-banner.service',
        ]

        for marker in debug_only_markers:
            self.assertIn(
                marker,
                debug_section,
                f"Missing expected DEBUG-only marker in guarded section: {marker!r}",
            )
            self.assertNotIn(
                marker,
                release_section,
                f"DEBUG-only marker leaked past the DEBUG guard: {marker!r}",
            )

    def test_build_iso_upload_waits_for_full_install_and_verify(self):
        """R2 upload must wait for the real plain-install and boot gates."""
        content = BUILD_ISO_WORKFLOW.read_text()
        self.assertIn(
            'steps.e2e_install.outcome == \'success\'',
            content,
            "build-iso.yml must gate R2 upload on a successful full install.",
        )
        self.assertIn(
            'steps.e2e_verify.outcome == \'success\'',
            content,
            "build-iso.yml must gate R2 upload on installed-boot verification.",
        )

        upload_block = content.split("- name: Upload ISO to Cloudflare R2", 1)[1].split(
            "\n      - name:", 1
        )[0]
        self.assertIn(
            "steps.e2e_enospc.conclusion == 'success'",
            upload_block,
            "Upload step must still require the ENOSPC export gate.",
        )
        self.assertIn(
            "steps.e2e_install.outcome == 'success'",
            upload_block,
            "Upload step must wait for full install success.",
        )
        self.assertIn(
            "steps.e2e_verify.outcome == 'success'",
            upload_block,
            "Upload step must wait for installed-boot verification.",
        )
        self.assertIn(
            "steps.boot_verify.outcome == 'success'",
            upload_block,
            "Upload step must wait for the production ISO smoke boot.",
        )
        self.assertLess(
            content.index("- name: Boot verification (UEFI + serial)"),
            content.index("- name: Upload ISO to Cloudflare R2"),
            "Dakota boot verification must run before the publish step.",
        )

    def test_dakota_readme_refresh_is_advisory_after_r2_upload(self):
        """README branch protection must not turn a published ISO run red."""
        content = BUILD_ISO_WORKFLOW.read_text()
        upload_pos = content.index("- name: Upload ISO to Cloudflare R2")
        refresh_pos = content.index("- name: Refresh README dakota table")
        refresh_block = content[refresh_pos:].split("\n      - name:", 1)[0]

        self.assertLess(
            upload_pos,
            refresh_pos,
            "README refresh must run only after the R2 upload step.",
        )
        self.assertIn(
            "continue-on-error: true",
            refresh_block,
            "README refresh must not fail an otherwise successful R2 publish.",
        )
        self.assertIn(
            "R2 publication already completed",
            refresh_block,
            "README push rejection must explain that the ISO was already published.",
        )

    def test_dakota_publish_uses_fresh_stable_payload_and_live_build(self):
        """The publish workflow must not reuse stale Dakota images or build layers."""
        content = BUILD_ISO_WORKFLOW.read_text()
        pull_block = content.split("- name: Pull offline payload images", 1)[1].split(
            "\n      - name:", 1
        )[0]
        build_block = content.split("- name: Build live container — dakota-nvidia", 1)[1].split(
            "\n      - name:", 1
        )[0]

        self.assertIn(
            'IMAGE=ghcr.io/projectbluefin/dakota-nvidia:stable',
            pull_block,
            "Dakota publish must identify the current stable NVIDIA payload.",
        )
        self.assertIn(
            'podman image exists "$IMAGE"',
            pull_block,
            "Dakota publish must detect a stale local payload tag before pulling.",
        )
        self.assertIn(
            'podman rmi "$IMAGE"',
            pull_block,
            "Dakota publish must remove a stale local payload tag before pulling.",
        )
        self.assertIn(
            'podman pull "$IMAGE"',
            pull_block,
            "Dakota publish must pull the current stable NVIDIA payload.",
        )
        self.assertIn(
            "--pull=always",
            build_block,
            "Dakota live-container builds must refresh their base image.",
        )
        self.assertIn(
            "--no-cache",
            build_block,
            "Dakota live-container builds must not reuse stale build layers.",
        )

    def test_build_iso_utah_upload_waits_for_boot_verification(self):
        """Utah uploads require real media preflight, installation and installed boot."""
        content = BUILD_ISO_UTAH_WORKFLOW.read_text()
        upload_block = content.split("- name: Upload ISO to Cloudflare R2", 1)[1].split(
            "\n      - name:", 1
        )[0]
        self.assertIn(
            "steps.boot_verify.outcome == 'success'",
            upload_block,
            "build-iso-utah.yml must gate R2 upload on successful boot verification.",
        )
        for gate in ("e2e_enospc", "e2e_install", "e2e_verify"):
            self.assertIn(f"steps.{gate}.outcome == 'success'", upload_block)
        self.assertIn(
            "- name: Boot verification status",
            content,
            "build-iso-utah.yml must restore a red CI status when boot verification fails.",
        )
        self.assertIn(
            "steps.boot_verify.outcome == 'failure'",
            content,
            "build-iso-utah.yml must explicitly fail the job when boot verification fails.",
        )

    def test_publish_workflows_define_concurrency(self):
        """Monthly publishers must not race each other on latest pointers."""
        for workflow in [BUILD_ISO_WORKFLOW, BUILD_ISO_UTAH_WORKFLOW]:
            content = workflow.read_text()
            self.assertIn(
                "\nconcurrency:\n",
                content,
                f"{workflow.name} must define workflow-level concurrency.",
            )

    def test_e2e_workflows_define_push_concurrency(self):
        """Expensive post-merge E2E runs must cancel superseded runs on push."""
        for workflow in [TEST_LUKS_WORKFLOW, TEST_PLAIN_WORKFLOW]:
            content = workflow.read_text()
            self.assertIn(
                "\nconcurrency:\n",
                content,
                f"{workflow.name} must define concurrency.",
            )
            self.assertIn(
                "cancel-in-progress: ${{ github.event_name == 'push' }}",
                content,
                f"{workflow.name} must cancel in-progress runs on push events.",
            )
            self.assertIn(
                "paths-ignore:",
                content,
                f"{workflow.name} should ignore doc-only pushes.",
            )
    def test_build_iso_rotates_and_prunes_dakota_backups(self):
        """Dakota publisher must maintain exactly 3 backup ISO slots."""
        content = BUILD_ISO_WORKFLOW.read_text()
        self.assertIn(
            "dakota-live-backup-1.iso",
            content,
            "build-iso.yml must rotate latest into dakota-live-backup-1.iso before overwrite.",
        )
        self.assertIn(
            "dakota-live-backup-2.iso",
            content,
            "build-iso.yml must keep a second backup slot for rollback safety.",
        )
        self.assertIn(
            "dakota-live-backup-3.iso",
            content,
            "build-iso.yml must keep a third backup slot for rollback safety.",
        )
        self.assertIn(
            "Delete backup slots beyond 3",
            content,
            "build-iso.yml must explicitly prune backup slots older than the most recent 3.",
        )

    def test_build_iso_utah_rotates_and_prunes_backups(self):
        """Utah live publisher must maintain exactly 3 backup slots per iso_name."""
        content = BUILD_ISO_UTAH_WORKFLOW.read_text()
        self.assertIn(
            "BASE=\"${{ matrix.iso_name }}\"",
            content,
            "build-iso-utah.yml must derive a base name from matrix.iso_name.",
        )
        self.assertIn(
            "${BASE}-backup-1.iso",
            content,
            "build-iso-utah.yml must rotate latest into backup-1 before overwrite.",
        )
        self.assertIn(
            "${BASE}-backup-2.iso",
            content,
            "build-iso-utah.yml must keep a second backup slot per iso_name.",
        )
        self.assertIn(
            "${BASE}-backup-3.iso",
            content,
            "build-iso-utah.yml must keep a third backup slot per iso_name.",
        )
        self.assertIn(
            "Delete backup slots beyond 3",
            content,
            "build-iso-utah.yml must explicitly prune backup slots older than 3.",
        )

    def test_publish_workflows_have_timeout_headroom_for_zstd19_and_e2e(self):
        """Publish jobs need timeout headroom above E2E budgets for zstd-19 + R2 (#570)."""
        import yaml

        for workflow in (BUILD_ISO_WORKFLOW, BUILD_ISO_UTAH_WORKFLOW):
            data = yaml.safe_load(workflow.read_text())
            job = data["jobs"]["build-and-publish"]
            job_timeout = int(job["timeout-minutes"])
            step_timeout_sum = sum(
                int(step["timeout-minutes"])
                for step in job["steps"]
                if "timeout-minutes" in step
            )
            self.assertGreaterEqual(
                job_timeout,
                180,
                f"{workflow.name} timeout-minutes ({job_timeout}) must be at least 180 "
                "for zstd-19 squashfs + E2E + R2 rotation on slower runners (#570).",
            )
            self.assertGreaterEqual(
                job_timeout,
                step_timeout_sum + 60,
                f"{workflow.name} timeout-minutes ({job_timeout}) leaves less than 60m "
                f"beyond step timeouts ({step_timeout_sum}m) for build + R2 upload.",
            )

    def test_publish_workflows_rotate_r2_backups_with_copyto_not_moveto(self):
        """Backup rotation must use copyto (never moveto) so latest/backups never 404 (#570)."""
        import os
        import tempfile
        import yaml

        cases = (
            (
                BUILD_ISO_WORKFLOW,
                "dakota-live",
                {
                    "${{ steps.iso.outputs.path }}": "output/dakota-live.iso",
                    "${{ steps.iso.outputs.latest_name }}": "dakota-live-latest.iso",
                    "${{ steps.checksum.outputs.latest_path }}": "output/dakota-live-latest.iso-CHECKSUM",
                },
                # A backup without its signature files cannot be verified.
                ("", "-CHECKSUM", "-CHECKSUM.sigstore.json", "-CHECKSUM.sig", "-CHECKSUM.pem"),
            ),
            (
                BUILD_ISO_UTAH_WORKFLOW,
                "utah-live",
                {
                    "${{ steps.iso.outputs.path }}": "output/utah-live.iso",
                    "${{ steps.iso.outputs.latest_name }}": "utah-live-latest.iso",
                    "${{ steps.checksum.outputs.latest_path }}": "output/utah-live-latest.iso-CHECKSUM",
                    "${{ matrix.iso_name }}": "utah-live",
                },
                ("", "-CHECKSUM"),
            ),
        )

        for workflow, base, substitutions, suffixes in cases:
            data = yaml.safe_load(workflow.read_text())
            upload_step = next(
                s for s in data["jobs"]["build-and-publish"]["steps"]
                if s.get("name") == "Upload ISO to Cloudflare R2"
            )
            script = upload_step["run"]
            self.assertNotIn(
                "rclone moveto",
                script,
                f"{workflow.name} must not use rclone moveto for backup rotation; "
                "deleting latest or backup slots before overwrite causes 404s (#570).",
            )
            for placeholder, value in substitutions.items():
                script = script.replace(placeholder, value)

            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                fake_bin = tmp / "bin"
                fake_bin.mkdir()
                rclone_log = tmp / "rclone.log"
                stale_files = [
                    f"{base}-backup-4.iso",
                    *(f"{base}-backup-12.iso{s}" for s in suffixes if s),
                ]
                bucket_files = "\n".join([
                    *(
                        f"{base}-{slot}.iso{s}"
                        for slot in ("latest", "backup-1", "backup-2", "backup-3")
                        for s in suffixes
                    ),
                    *stale_files,
                    f"{base}-alpha5.iso",
                ])

                sudo_stub = fake_bin / "sudo"
                sudo_stub.write_text("#!/bin/sh\nexit 0\n")
                sudo_stub.chmod(0o755)

                rclone_stub = fake_bin / "rclone"
                rclone_stub.write_text(
                    "#!/bin/sh\n"
                    'if [ "$1" = "lsf" ]; then\n'
                    '  printf "%s\\n" "$FAKE_BUCKET_FILES"\n'
                    "  exit 0\n"
                    "fi\n"
                    'echo "$*" >> "$RCLONE_LOG"\n'
                )
                rclone_stub.chmod(0o755)

                env = os.environ.copy()
                env["PATH"] = f"{fake_bin}:{env.get('PATH', '/usr/bin:/bin')}"
                env["FAKE_BUCKET_FILES"] = bucket_files
                env["RCLONE_LOG"] = str(rclone_log)

                res = subprocess.run(
                    ["bash", "-e", "-c", script],
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=30,
                )
                self.assertEqual(
                    res.returncode,
                    0,
                    f"{workflow.name} upload script failed against stub rclone:\n{res.stderr}",
                )

                calls = rclone_log.read_text().splitlines()
                self.assertFalse(
                    any(c.startswith("moveto ") for c in calls),
                    f"{workflow.name} must never invoke rclone moveto: {calls}",
                )
                self.assertFalse(
                    any(
                        c.startswith("deletefile ")
                        and any(
                            slot in c
                            for slot in (
                                f"{base}-latest.iso",
                                f"{base}-backup-1.iso",
                                f"{base}-backup-2.iso",
                                f"{base}-backup-3.iso",
                            )
                        )
                        for c in calls
                    ),
                    f"{workflow.name} must not delete latest or backup slots 1-3: {calls}",
                )

                expected_rotation = [
                    f"copyto --log-level INFO --s3-no-check-bucket R2:testing/{base}-{src}.iso{s} R2:testing/{base}-{dst}.iso{s}"
                    for src, dst in (("backup-2", "backup-3"), ("backup-1", "backup-2"), ("latest", "backup-1"))
                    for s in suffixes
                ]
                self.assertEqual(
                    calls[: len(expected_rotation)],
                    expected_rotation,
                    f"{workflow.name} rotation sequence mismatch: {calls}",
                )
                # Slots beyond 3 are pruned; named releases are never touched.
                expected_prune = [
                    f"deletefile --log-level INFO --s3-no-check-bucket R2:testing/{f}" for f in stale_files
                ]
                self.assertEqual(
                    [c for c in calls if c.startswith("deletefile ")],
                    expected_prune,
                    f"{workflow.name} must prune exactly the backup slots beyond 3: {calls}",
                )
                # Without its signature files the published checksum cannot be verified.
                latest = f"{base}-latest.iso"
                expected_publish = [
                    f"copyto --log-level INFO --s3-no-check-bucket output/{base}.iso R2:testing/{latest}",
                    *(
                        f"copyto --log-level INFO --s3-no-check-bucket output/{latest}{s} R2:testing/{latest}{s}"
                        for s in ("-CHECKSUM", "-CHECKSUM.sigstore.json", "-CHECKSUM.sig", "-CHECKSUM.pem")
                    ),
                ]
                self.assertEqual(
                    calls[len(expected_rotation) + len(expected_prune):],
                    expected_publish,
                    f"{workflow.name} must publish the new ISO and its signed checksum to latest after rotation: {calls}",
                )

    def test_readme_points_to_current_dakota_download(self):
        """README must point Dakota downloads to projectbluefin/dakota, not a daily build here (#623)."""
        content = README.read_text()
        top_section = content.split("\n## Variants", 1)[0]
        self.assertIn(
            "https://projectbluefin.dev/bluefin-stable-x86_64.iso",
            top_section,
            "README top section must link to the current Dakota stable ISO.",
        )
        self.assertIn(
            "https://github.com/projectbluefin/dakota",
            top_section,
            "README top section must link to projectbluefin/dakota.",
        )
        self.assertNotIn(
            "https://projectbluefin.dev/dakota-live-latest.iso",
            top_section,
            "README top section must not advertise legacy dakota-live-latest.iso as the current download.",
        )
        self.assertNotIn(
            "built, tested, and published daily",
            content.lower(),
            "README must not claim the Dakota ISO here is built, tested, and published daily.",
        )

    def test_docs_do_not_promise_daily_dakota_build_here(self):
        """Key docs must not promise a daily Dakota publish from this repository (#623)."""
        for rel in (
            "README.md",
            "CONTRIBUTING.md",
            ".github/copilot-instructions.md",
        ):
            text = (REPO / rel).read_text().lower()
            self.assertNotIn(
                "published daily",
                text,
                f"{rel} must not claim the Dakota ISO here is published daily.",
            )
            self.assertNotIn(
                "daily at 03:00 utc",
                text,
                f"{rel} must not claim Dakota runs daily at 03:00 UTC here.",
            )

    def test_readme_bluefin_rows_link_last_three_builds(self):
        """README bluefin/bluefin-lts-hwe rows must link backup slots 1..3."""
        content = README.read_text()
        top_table_section = content.split("\n## Variants", 1)[0]

        for prefix, iso_base in (
            ("`bluefin`", "bluefin-live"),
            ("`bluefin-lts-hwe`", "bluefin-lts-hwe-live"),
        ):
            row = next(
                (ln for ln in top_table_section.splitlines() if ln.startswith(f"| {prefix} |")),
                None,
            )
            if row is None:
                continue  # variant row may not exist yet
            for n in (1, 2, 3):
                backup_name = f"{iso_base}-backup-{n}.iso"
                self.assertIn(
                    backup_name,
                    row,
                    f"{prefix} row must link {backup_name}.",
                )

    def test_e2e_workflows_wait_for_unit_tests(self):
        """Expensive QEMU E2E jobs should not run after cheap test failures."""
        self.assertIn(
            "\n  plain-e2e:\n    needs: unit-tests\n",
            TEST_PLAIN_WORKFLOW.read_text(),
            "test-plain-install.yml must gate plain-e2e on unit-tests.",
        )
        self.assertIn(
            "\n  luks-e2e:\n    needs: unit-tests\n",
            TEST_LUKS_WORKFLOW.read_text(),
            "test-luks-install.yml must gate luks-e2e on unit-tests.",
        )

class TestVariantConfig(unittest.TestCase):
    """Variant directories must be complete and consistent."""

    def test_known_variants_have_required_files(self):
        """Each known variant directory must contain all required config files."""
        for variant in KNOWN_VARIANTS:
            variant_dir = REPO / variant
            for filename in VARIANT_REQUIRED_FILES:
                path = variant_dir / filename
                self.assertTrue(
                    path.exists(),
                    f"Variant '{variant}' is missing required config file: "
                    f"{filename}\nExpected at: {path}",
                )
                content = path.read_text().strip()
                self.assertTrue(
                    content,
                    f"Variant '{variant}/{filename}' is empty.",
                )

    def test_non_dakota_variants_have_live_src_config(self):
        """bluefin and bluefin-lts-hwe must have live/src/<variant>/ config dirs."""
        for variant in ["bluefin", "bluefin-lts-hwe"]:
            live_src_dir = REPO / "live" / "src" / variant
            for filename in LIVE_SRC_VARIANT_FILES:
                path = live_src_dir / filename
                self.assertTrue(
                    path.exists(),
                    f"live/src/{variant}/ is missing: {filename}\n"
                    f"Expected at: {path}\n"
                    "This file tells configure-live.sh how to build the live "
                    f"environment for the {variant} variant.",
                )

    def test_live_src_holds_no_namespace_a_or_unread_keys(self):
        """live/src/<variant>/ holds only keys configure-live.sh reads."""
        live_src = REPO / "live" / "src"
        for variant_dir in sorted(p for p in live_src.iterdir() if p.is_dir()):
            for filename in NAMESPACE_A_ONLY_FILES + UNREAD_LIVE_SRC_FILES:
                path = variant_dir / filename
                self.assertFalse(
                    path.exists(),
                    f"{path.relative_to(REPO)} is never read: namespace-A keys "
                    "come from <variant>/ via scripts/variant-config.sh, and "
                    "flatpak_var_path comes from images.json. Delete this copy.",
                )

    def test_dakota_variant_uses_gnomeos_composefs(self):
        """dakota must use composefs=true and systemd bootloader."""
        composefs = (REPO / "live" / "src" / "dakota" / "composefs").read_text().strip() \
            if (REPO / "live" / "src" / "dakota" / "composefs").exists() \
            else "true"  # dakota is the default, no override file needed
        # For dakota, the recipe.json hardcodes composefs=true
        recipe = (REPO / "live" / "src" / "etc" / "bootc-installer" / "recipe.json").read_text()
        self.assertIn(
            '"composeFsBackend": true',
            recipe,
            "dakota recipe.json must set composeFsBackend=true.",
        )

    def test_fedora_variants_use_grub_bootloader(self):
        """bluefin and bluefin-lts-hwe must specify bootloader=grub."""
        for variant in ["bluefin", "bluefin-lts-hwe"]:
            bootloader_file = REPO / "live" / "src" / variant / "bootloader"
            if bootloader_file.exists():
                bootloader = bootloader_file.read_text().strip()
                self.assertEqual(
                    bootloader,
                    "grub",
                    f"live/src/{variant}/bootloader must be 'grub'. "
                    "Fedora-based images use GRUB, not systemd-boot.",
                )

    def test_fedora_variants_disable_composefs(self):
        """bluefin and bluefin-lts-hwe must set composefs=false."""
        for variant in ["bluefin", "bluefin-lts-hwe"]:
            composefs_file = REPO / "live" / "src" / variant / "composefs"
            if composefs_file.exists():
                composefs = composefs_file.read_text().strip()
                self.assertEqual(
                    composefs,
                    "false",
                    f"live/src/{variant}/composefs must be 'false'. "
                    "Fedora Silverblue uses ostree, not composefs-native.",
                )

    def test_variant_tags_are_valid(self):
        """All variant tag files must contain a valid tag string."""
        valid_tags = {"stable", "lts", "testing", "latest"}
        for variant in KNOWN_VARIANTS:
            tag_file = REPO / variant / "tag"
            if tag_file.exists():
                tag = tag_file.read_text().strip()
                self.assertIn(
                    tag,
                    valid_tags,
                    f"Variant '{variant}/tag' contains unexpected tag: {tag!r}. "
                    f"Valid tags: {valid_tags}",
                )

    def test_payload_refs_are_ghcr_urls(self):
        """All payload_ref files must be ghcr.io image URLs."""
        for variant in KNOWN_VARIANTS:
            payload_file = REPO / variant / "payload_ref"
            if payload_file.exists():
                payload = payload_file.read_text().strip()
                self.assertTrue(
                    payload.startswith("ghcr.io/"),
                    f"Variant '{variant}/payload_ref' must be a ghcr.io URL, "
                    f"got: {payload!r}",
                )


    def test_workflow_payload_matches_offline_nvidia_imgref(self):
        """For active non-composefs variants, build-iso-utah.yml payload_image must match live/src/<variant>/nvidia_imgref."""
        content = strip_yaml_comments(BUILD_ISO_UTAH_WORKFLOW.read_text())
        active = active_matrix_variants(BUILD_ISO_UTAH_WORKFLOW.read_text())
        self.assertIn(
            "utah",
            active,
            f"{BUILD_ISO_UTAH_WORKFLOW.name} must still build the utah variant; "
            "if every matrix entry is retired this invariant checks nothing.",
        )
        for variant in ["bluefin", "bluefin-lts-hwe", "utah"]:
            if variant not in active:
                # Retired from the build matrix; live/src config is kept for revival.
                continue
            nvidia_file = REPO / "live" / "src" / variant / "nvidia_imgref"
            if nvidia_file.exists():
                nvidia_ref = nvidia_file.read_text().strip()
                # Find the matrix payload_image for this variant
                m = re.search(
                    rf"- variant:\s*{re.escape(variant)}\s+payload_image:\s*([^\s]+)",
                    content,
                )
                self.assertIsNotNone(
                    m, f"Could not find variant {variant} payload_image in {BUILD_ISO_UTAH_WORKFLOW.name}"
                )
                payload_image = m.group(1).strip()
                self.assertEqual(
                    payload_image,
                    nvidia_ref,
                    f"Variant {variant} payload_image ({payload_image}) in {BUILD_ISO_UTAH_WORKFLOW.name} "
                    f"must match live/src/{variant}/nvidia_imgref ({nvidia_ref}) so offline installs find the image in local store.",
                )

class TestBuildIsoScript(unittest.TestCase):
    """Static analysis of build-iso.sh for correctness invariants."""

    def _check_script(self, path: Path):
        return path.read_text()

    def test_live_build_iso_bash_syntax(self):
        result = subprocess.run(
            ["bash", "-n", str(LIVE_BUILD_ISO)],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0,
                         f"live/src/build-iso.sh syntax error:\n{result.stderr}")


class TestLiveBrewSetupMasked(unittest.TestCase):
    """Homebrew must not unpack into the RAM-backed live overlay (#322, #323)."""

    def test_brew_setup_is_masked_in_live_root(self):
        content = CONFIGURE_LIVE.read_text()
        self.assertIn(
            "ln -sfn /dev/null /etc/systemd/system/brew-setup.service", content
        )


if __name__ == "__main__":
    unittest.main()


class TestBuildLiveSquashfs(unittest.TestCase):
    """Invariants for scripts/build-live-squashfs.sh."""

    def test_composefs_detection_no_broken_python_quoting(self):
        """build-live-squashfs.sh must NOT use Python open() inside sh -c for composeFsBackend.

        The broken pattern is:
          sh -c 'python3 -c "... open("/etc/bootc-installer/recipe.json") ..."'
        The '/' path separators and inner '"' break the sh quoting, causing the
        Python -c argument to be truncated.  The result is that the detection
        silently fails and COMPOSEFS_BACKEND is always set to false — which
        makes the compositor embed the payload into the overlay store instead of
        the VFS store, so 'podman image exists' returns false in the live VM
        and fisherman falls back to a network pull (ENOSPC with 4 GiB RAM).

        Use grep or cat+python (piped, no path quoting) instead.
        """
        content = BUILD_LIVE_SQUASHFS.read_text()
        self.assertNotIn(
            'open("/etc/bootc-installer/recipe.json")',
            content,
            "build-live-squashfs.sh contains broken Python quoting for "
            "composeFsBackend detection: open() path inside sh -c single-quotes "
            "breaks the -c argument. Use grep or pipe to python instead.",
        )

    def test_payload_injects_only_bootc_install_config(self):
        """The payload Containerfile copies exactly one file: the bootc install config."""
        helper = PAYLOAD_OCI.read_text()
        self.assertIn('PAYLOAD_ROOT_MOUNT_DEST="/usr/lib/bootc/install/00-defaults.toml"', helper)
        copies = re.findall(r"COPY [^']*", helper)
        self.assertEqual(copies, ["COPY bootc-root-mount.toml %s\\n"], copies)

    def test_payload_build_never_uses_create_commit(self):
        """The payload is prepared with `podman build`, never create+commit or buildah.

        `podman create --entrypoint ... && podman commit` rewrites the image
        Entrypoint and breaks `bootc install` (docs/build.md). A FROM-only
        Containerfile inherits the base config instead. buildah is not
        installable on bootc image-mode hosts, so it must not come back either.
        """
        for path in (BUILD_LIVE_SQUASHFS, ISO_SD_BOOT, PAYLOAD_OCI):
            code = [l for l in path.read_text().splitlines() if not l.lstrip().startswith("#")]
            for line in code:
                self.assertNotRegex(line, r"\bbuildah\b", f"{path.name}: {line.strip()!r}")
                self.assertNotRegex(line, r"\bpodman (create|commit)\b", f"{path.name}: {line.strip()!r}")

    def test_build_live_squashfs_rejects_missing_positional_args(self):
        """Positional mode must fail fast when image/output paths are absent.

        The script relies on `${N:?...}` expansions so a missing <image>,
        <output-squashfs> or <output-boot-tar> aborts with the usage message
        instead of silently producing an empty or misplaced artifact.
        """
        content = BUILD_LIVE_SQUASHFS.read_text()
        for var in ("${1:?", "${2:?", "${3:?"):
            self.assertIn(
                var,
                content,
                f"build-live-squashfs.sh must enforce positional argument via {var}...}} "
                "so missing arguments fail with the usage message.",
            )
        self.assertIn(
            "Usage: build-live-squashfs.sh",
            content,
            "build-live-squashfs.sh must print a usage string when positional args are missing",
        )

    def test_build_live_squashfs_target_mode_enforces_output_dir(self):
        """Target mode (--target) must abort when --output-dir is not supplied.

        Without the guard the script would default the output path and write
        artifacts where the caller (justfile / CI) does not look for them.
        """
        content = BUILD_LIVE_SQUASHFS.read_text()
        self.assertRegex(
            content,
            r'-z\s+"\$\{OUTPUT_DIR\}"\s*\]\]\s*&&\s*\{[^}]*--target requires --output-dir[^}]*exit 1',
            "build-live-squashfs.sh must exit 1 with 'ERROR: --target requires --output-dir' "
            "when --target is used without --output-dir",
        )

    def test_lts_images_json_defaults_to_btrfs(self):
        """live/src/bluefin-lts-hwe/images.json must default to btrfs.

        LTS (bluefin-lts-hwe) uses btrfs as its default filesystem to avoid boot timeouts.
        """
        import json
        images_json = REPO / "live" / "src" / "bluefin-lts-hwe" / "images.json"
        self.assertTrue(images_json.exists(), f"{images_json} not found")
        data = json.loads(images_json.read_text())
        for img in data.get("images", []):
            self.assertEqual(
                img.get("filesystem"),
                "btrfs",
                f"bluefin-lts-hwe/images.json image '{img.get('name')}' must "
                "default to filesystem=btrfs. "
                f"Got: {img.get('filesystem')!r}",
            )

    def test_composefs_images_do_not_offer_xfs(self):
        """No images.json entry with composefs=true may offer xfs.

        fisherman rejects composeFsBackend on XFS (it needs fs-verity, which
        XFS lacks), so offering xfs next to composefs fails at install time.
        """
        import json
        for images_json in sorted((REPO / "live" / "src").rglob("images.json")):
            data = json.loads(images_json.read_text())
            for img in data.get("images", []):
                if not img.get("composefs"):
                    continue
                offered = [img.get("filesystem"), *img.get("filesystems", [])]
                self.assertNotIn(
                    "xfs",
                    offered,
                    f"{images_json.relative_to(REPO)} image '{img.get('name')}' "
                    "sets composefs=true but offers xfs; fisherman rejects "
                    "composefs on XFS. Offer btrfs or ext4 instead.",
                )

    def test_justfile_lts_filesystem_is_btrfs(self):
        """justfile _filesystem_for must return btrfs for all targets."""
        justfile = REPO / "justfile"
        content = justfile.read_text()
        self.assertIn(
            '_filesystem_for target:\n    @echo "btrfs"',
            content,
            "justfile _filesystem_for must return btrfs for all targets",
        )

    def test_justfile_socat_uses_prefix(self):
        """All socat UNIX-CONNECT calls in justfile must use $SOCAT_PREFIX.

        When QEMU is run with sudo for KVM access, the UNIX sockets are owned by
        root and cannot be accessed by the unprivileged user. Using $SOCAT_PREFIX
        (conditionally set to 'sudo' if the socket is not writable) prevents
        silent connection/powerdown/screendump failures.
        """
        justfile = REPO / "justfile"
        content = justfile.read_text()
        # Find all lines containing socat and UNIX-CONNECT
        for line in content.splitlines():
            if "socat" in line and "UNIX-CONNECT:" in line:
                self.assertIn(
                    "$SOCAT_PREFIX socat",
                    line,
                    f"Line in justfile uses raw 'socat' with UNIX-CONNECT: {line!r}. "
                    "Must use '$SOCAT_PREFIX socat' to support root-owned sockets "
                    "when QEMU runs with sudo."
                )

    def test_justfile_chunkify_does_not_unconditionally_disable_tls_verify(self):
        """justfile chunkify must not push with unconditional --tls-verify=false."""
        justfile = REPO / "justfile"
        content = justfile.read_text()
        self.assertNotIn(
            "podman push --tls-verify=false",
            content,
            "justfile chunkify must not unconditionally disable TLS verification on push",
        )

    # Destination refs that must / must not get --tls-verify=false from
    # `just chunkify`. A plaintext push is only safe to a genuinely local
    # or RFC1918 registry; anything a resolver could point elsewhere —
    # including a dotted suffix on a local name and an out-of-range octet
    # that is therefore a DNS name, not an address — must keep TLS on.
    CHUNKIFY_TLS_ALLOW = (
        "localhost/dakota:chunked",
        "localhost:5000/dakota:chunked",
        "127.0.0.1/x:y",
        "[::1]:5000/dakota:chunked",
        "192.168.122.1:5000/dakota:chunked",
        "10.255.255.254/x:y",
        "172.31.255.255:5000/x:y",
        "192.168.0.1/x:y",
    )
    CHUNKIFY_TLS_DENY = (
        "10.999.999.999/x:y",
        "192.168.999.1:5000/x:y",
        "172.16.300.1/x:y",
        "256.1.1.1/x:y",
        "localhost.evil.com/x:y",
        "192.168.evil.com/x:y",
        "10.0.0.5.evil.com:5000/x:y",
        "192.168.1.1.evil.com/x:y",
        "172.32.0.1/x:y",
        "172.15.0.1/x:y",
        "ghcr.io/projectbluefin/dakota:chunked",
        "myhost/localhost:tag",
        "host.local/x:y",
    )

    def _chunkify_tls_decisions(self, destinations):
        """Run the justfile's own push-TLS `case` block against each ref.

        The block is lifted verbatim out of the recipe so this test cannot
        drift from what `just chunkify` actually executes. It runs one ref
        per shell: `shopt -s extglob` only affects patterns parsed after
        it, so the block must stay at the top level of the script.
        """
        content = (REPO / "justfile").read_text()
        match = re.search(
            r"^    PUSH_TLS_ARGS=\(\)\n(?:.*\n)*?^    esac$",
            content,
            re.MULTILINE,
        )
        self.assertIsNotNone(
            match, "chunkify push-TLS case block not found in justfile"
        )
        block = re.sub(r"^    ", "", match.group(0), flags=re.MULTILINE)
        script = (
            'dst="$1"\n'
            + block.replace("{{dst}}", "${dst}")
            + '\nprintf "%s\\n" "${PUSH_TLS_ARGS[*]}"\n'
        )
        decisions = {}
        for dst in destinations:
            res = subprocess.run(
                ["bash", "-c", script, "bash", dst],
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                res.returncode, 0, f"case block failed for {dst}:\n{res.stderr}"
            )
            decisions[dst] = res.stdout.strip()
        return decisions

    def test_justfile_chunkify_disables_tls_only_for_local_registries(self):
        """Only local/RFC1918 push targets may skip TLS verification."""
        destinations = self.CHUNKIFY_TLS_ALLOW + self.CHUNKIFY_TLS_DENY
        decisions = self._chunkify_tls_decisions(destinations)
        for dst in self.CHUNKIFY_TLS_ALLOW:
            with self.subTest(dst=dst, expected="--tls-verify=false"):
                self.assertEqual(
                    decisions[dst],
                    "--tls-verify=false",
                    f"{dst} is a local registry; chunkify must push it with "
                    "--tls-verify=false",
                )
        for dst in self.CHUNKIFY_TLS_DENY:
            with self.subTest(dst=dst, expected=""):
                self.assertEqual(
                    decisions[dst],
                    "",
                    f"{dst} is not a local registry; chunkify must keep TLS "
                    "verification enabled when pushing to it",
                )

    def test_justfile_third_party_images_are_digest_pinned(self):
        """Third-party container images in justfile recipes must be digest-pinned.

        Prevents supply-chain tampering where mutable tags (e.g. :latest)
        execute attacker-controlled code with elevated privileges.
        """
        justfile = REPO / "justfile"
        content = justfile.read_text()
        self.assertRegex(
            content,
            r"ghcr\.io/tuna-os/chunkah:latest@sha256:[0-9a-f]{64}",
            "chunkah image in justfile must be pinned with sha256 digest",
        )
        self.assertRegex(
            content,
            r"ghcr\.io/qemus/qemu:7\.50@sha256:[0-9a-f]{64}",
            "qemus/qemu image in justfile must be pinned with version tag and sha256 digest",
        )


class TestPayloadPristine(unittest.TestCase):
    """The embedded payload image must ship the same content the registry serves.

    The payload OCI image embedded in the ISO is what bootc deploys — every
    file baked into it at ISO build time ends up on the installed system.
    Injecting a `driver = "vfs"` /etc/containers/storage.conf into the payload
    (once done so podman could read the embedded VFS store) made every
    installed system run podman with VFS storage: no overlay, massive disk
    usage, and broken update-staging pulls. The live environment gets its own
    storage.conf from configure-live.sh, the store-embed step passes one via
    CONTAINERS_STORAGE_CONF, and fisherman bind-mounts one into the install
    container when needed — the payload itself never needs it.

    Only the bootc install config (/usr/lib/bootc/install/00-defaults.toml)
    may be injected into the payload.
    """

    PAYLOAD_SCRIPTS = {
        "scripts/iso-sd-boot.sh": ISO_SD_BOOT,
        "scripts/build-live-squashfs.sh": BUILD_LIVE_SQUASHFS,
        "scripts/payload-oci.sh": PAYLOAD_OCI,
    }

    def test_no_storage_conf_injected_into_payload(self):
        """No build script may copy a storage.conf into the payload."""
        pattern = re.compile(
            r"(?:buildah copy|COPY).*(?:/etc/containers/storage\.conf|storage\.conf.*/etc/containers)"
        )
        for name, path in self.PAYLOAD_SCRIPTS.items():
            for line in path.read_text().splitlines():
                self.assertIsNone(
                    pattern.search(line),
                    f"{name} injects a storage.conf into the payload image: "
                    f"{line.strip()!r}. The installed system inherits payload "
                    "content verbatim — it would run podman with VFS storage. "
                    "Configure storage for the live env (configure-live.sh), "
                    "the embed step (CONTAINERS_STORAGE_CONF), or the install "
                    "container (fisherman bind-mount) instead.",
                )


class TestSkillCatalogUpToDate(unittest.TestCase):
    """The generated docs/skills/index.json and index.md must be up to date."""

    def test_skill_catalog_is_fresh(self):
        script = REPO / "scripts" / "generate_skill_index.py"
        self.assertTrue(script.exists(), f"Missing {script}")
        res = subprocess.run(
            [sys.executable, str(script), "--check"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            res.returncode,
            0,
            f"Skill catalog check failed:\n{res.stderr}\n"
            "Run `python3 scripts/generate_skill_index.py --write` to update.",
        )


class TestActionPinsResolve(unittest.TestCase):
    """Every SHA-pinned GitHub Action must point at a commit that exists.

    Regression guard for the pin that killed both E2E gates: both install
    workflows referenced ``actions/setup-go@f111f37a573bc6312437e3d1d36d22ef1492b453``,
    which is not a real commit (the true v5.3.0 SHA is
    ``f111f3307d8850f501ac008e886eec1fd1932a34`` — same ``f111f3`` prefix, then
    divergent). Such a pin is well-formed, so shape checks and actionlint pass;
    the job instead dies in *Set up job* with "unable to find version", producing
    a red check with no build log that is easy to dismiss as a flake.
    """

    PIN_RE = re.compile(
        r"^\s*(?:-\s*)?uses:\s*['\"]?"
        r"(?P<repo>[\w.-]+/[\w.-]+)(?P<path>(?:/[\w.-]+)*)"
        r"@(?P<sha>[0-9a-f]{40})",
        re.MULTILINE,
    )

    @staticmethod
    def _collect_pins():
        """Return {(owner/repo, sha): sorted list of workflow file names}."""
        pins = {}
        workflow_dir = REPO / ".github" / "workflows"
        for path in sorted(workflow_dir.glob("*.y*ml")):
            text = path.read_text(encoding="utf-8")
            for match in TestActionPinsResolve.PIN_RE.finditer(text):
                key = (match.group("repo"), match.group("sha"))
                pins.setdefault(key, set()).add(path.name)
        return {key: sorted(names) for key, names in pins.items()}

    @staticmethod
    def _resolve(repo, sha):
        """Resolve a commit via the GitHub API.

        Returns ``(True, None)`` when the commit exists, ``(False, reason)`` when
        the API says it does not, and ``(None, reason)`` when the check could not
        be performed (offline, unauthenticated, rate limited) so the caller can
        skip rather than fail.
        """
        import json
        import os
        import urllib.error
        import urllib.request

        request = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/commits/{sha}",
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "dakota-iso-tests",
            },
        )
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if token:
            request.add_header("Authorization", f"Bearer {token}")

        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return json.load(response).get("sha") is not None, None
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 422):
                return False, f"HTTP {exc.code} — no such commit"
            # 401/403 are auth or rate-limit problems, not a bad pin.
            return None, f"HTTP {exc.code} — cannot verify"
        except Exception as exc:  # offline, DNS failure, timeout
            return None, f"{type(exc).__name__}: {exc}"

    def test_pins_are_found(self):
        """The collector must actually find pins, or the check is vacuous."""
        pins = self._collect_pins()
        self.assertGreater(
            len(pins), 0,
            "No SHA-pinned actions found in .github/workflows — the pin regex is "
            "probably stale, which would make the resolution test pass vacuously.",
        )

    def test_every_pinned_action_sha_exists(self):
        pins = self._collect_pins()
        self.assertGreater(len(pins), 0, "no SHA-pinned actions found")

        bad = []
        unverified = []
        for (repo, sha), files in sorted(pins.items()):
            ok, reason = self._resolve(repo, sha)
            if ok is None:
                unverified.append(f"{repo}@{sha} ({reason})")
            elif not ok:
                bad.append(f"{repo}@{sha} in {', '.join(files)} — {reason}")

        if bad:
            self.fail(
                "Unresolvable action pin(s) — these jobs will die in 'Set up job' "
                "with no build log:\n  " + "\n  ".join(bad)
                + "\n\nResolve the intended tag instead of hand-writing a SHA:\n"
                "  gh api repos/<owner>/<repo>/commits/<tag> -q .sha"
            )
        if unverified and len(unverified) == len(pins):
            self.skipTest(
                "GitHub API unreachable or unauthenticated; could not verify "
                f"{len(unverified)} action pin(s). Set GITHUB_TOKEN to enable."
            )
class TestInstallerChannelURLs(unittest.TestCase):
    """The dev channel must not point at the dead `latest-dev` release tag.

    bootc-installer's publishing workflow used to delete the `latest-dev` release
    and re-create it on every dev push. Under the immutable-release ruleset that
    is a one-way door: a tag that has carried a release can never be created
    again, so on 2026-08-01 the delete succeeded, the re-create failed, and the
    tag became permanently unusable.

    The failure mode is silent and dangerous — `install-flatpaks.sh` falls back
    to the upstream `tuna-os` bundle on a 404, so the live ISO ships a different
    project's installer instead of failing the build.

    The bundle the build ships is also pinned: `installer-bundle.lock` names
    the exact release tag and the SHA-256 of both bundles, and the script
    refuses anything else (projectbluefin/dakota-iso#192).
    """

    INSTALL_FLATPAKS = REPO / "live" / "src" / "install-flatpaks.sh"
    INSTALLER_LOCK = REPO / "live" / "src" / "installer-bundle.lock"
    INSTALLER_REPO_PATH = "${INSTALLER_REPO}"
    DEAD_TAGS = ("latest-dev", "latest-stable", "dev-rolling")

    def test_installer_urls_avoid_dead_release_tags(self):
        text = self.INSTALL_FLATPAKS.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped.startswith(("PRIMARY_URL=", "FALLBACK_URL=")):
                continue
            for dead in self.DEAD_TAGS:
                self.assertNotIn(
                    f"/download/{dead}/",
                    stripped,
                    f"{self.INSTALL_FLATPAKS.name}:{line_no} points at the dead "
                    f"release tag {dead!r}. That tag can never be re-created, so the "
                    "download 404s and the script silently falls back to the upstream "
                    "tuna-os bundle.",
                )

    def test_both_channels_download_from_the_locked_release_tag(self):
        """Only a release created together with its assets survives immutability.

        A published release accepts no new assets, and deleting one to start
        over permanently burns the tag name, so no rolling tag can be kept
        current. Both channels therefore download from the exact versioned
        release pinned in installer-bundle.lock and differ only in filename;
        the moving /releases/latest/ redirect is never consulted at build time.
        """
        text = self.INSTALL_FLATPAKS.read_text(encoding="utf-8")
        primary = [
            ln.strip() for ln in text.splitlines() if ln.strip().startswith("PRIMARY_URL=")
        ]
        self.assertTrue(primary, "no PRIMARY_URL assignments found")
        for line in primary:
            self.assertIn(
                f"/{self.INSTALLER_REPO_PATH}/releases/download/${{INSTALLER_TAG}}/",
                line,
                f"{line} must download from the release tag pinned in installer-bundle.lock",
            )
            self.assertNotIn("/releases/latest/", line, f"{line} floats on the latest redirect")

    def test_download_is_checked_against_the_lock_digest(self):
        text = self.INSTALL_FLATPAKS.read_text(encoding="utf-8")
        self.assertIn("installer-bundle.lock", text)
        self.assertRegex(
            text,
            r'"\$\{INSTALLER_SHA256\}  /tmp/tuna-installer\.flatpak" \| sha256sum --check',
            "the downloaded bundle must be verified against INSTALLER_SHA256 from the lock",
        )

    def test_lock_pins_an_exact_tag_and_both_bundle_digests(self):
        """The lock is the single reviewed source of the installer's identity."""
        entries = {}
        for line_no, line in enumerate(self.INSTALLER_LOCK.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            self.assertIn("=", stripped, f"installer-bundle.lock:{line_no} is not key=value")
            key, value = stripped.split("=", 1)
            self.assertNotIn(key, entries, f"installer-bundle.lock:{line_no} repeats {key}")
            entries[key] = value
        tag = entries.get("tag", "")
        self.assertRegex(tag, r"^v?[0-9][\w.+-]*$", "tag= must be an exact versioned release tag")
        self.assertNotIn(tag, self.DEAD_TAGS + ("latest",))
        for bundle in (
            "org.bootcinstaller.Installer.flatpak",
            "org.bootcinstaller.Installer.Devel.flatpak",
        ):
            self.assertRegex(
                entries.get(bundle, ""),
                r"^[0-9a-f]{64}$",
                f"installer-bundle.lock must carry the SHA-256 of {bundle}",
            )
        self.assertEqual(
            set(entries), {"tag", "org.bootcinstaller.Installer.flatpak", "org.bootcinstaller.Installer.Devel.flatpak"}
        )


class TestFishermanEnospcReport(unittest.TestCase):
    """fisherman-install.sh must report ENOSPC on every failure path (#432).

    Before #432 the ENOSPC report (df -h plus du of the RAM-backed live mounts)
    was printed only in the non-retry failure branch. When the partition-table
    busy retry was the run that failed, the script exited without the report, so
    an out-of-space failure on the retry gave no clue which mount filled. The
    report was moved into a function and called on both failure exits.
    """

    def test_fisherman_install_bash_syntax(self):
        """bash -n must pass on fisherman-install.sh."""
        result = subprocess.run(
            ["bash", "-n", str(FISHERMAN_INSTALL)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(
            result.returncode, 0,
            f"fisherman-install.sh has bash syntax errors:\n{result.stderr}",
        )

    def test_enospc_report_is_a_function(self):
        """The ENOSPC report must live in report_enospc(), not inline."""
        content = FISHERMAN_INSTALL.read_text(encoding="utf-8")
        self.assertIn(
            "report_enospc() {",
            content,
            "fisherman-install.sh must define a report_enospc() function so "
            "every failure path can print the ENOSPC report once.",
        )

    def test_enospc_report_called_on_both_failure_paths(self):
        """report_enospc() must run before each ENOSPC exit (#432)."""
        content = FISHERMAN_INSTALL.read_text(encoding="utf-8")
        lines = content.splitlines()

        # The report is defined once and must be called once per failure exit:
        # the partition-busy retry failure and the non-retry failure. A call
        # site is a bare "report_enospc" (the definition carries the "(").
        call_sites = [ln for ln in lines if ln.strip() == "report_enospc"]
        self.assertEqual(
            len(call_sites), 2,
            "report_enospc() must be called exactly twice — once on the "
            "partition-busy retry failure and once on the non-retry failure, so "
            "an out-of-space failure on either path prints the report.",
        )

        # Each exit "$FISH_RC" in the failure handler must be preceded by the
        # call, so the report prints before the script propagates the failure.
        for idx, line in enumerate(lines):
            if line.strip() == 'exit "$FISH_RC"':
                prev = lines[idx - 1].strip() if idx > 0 else ""
                self.assertEqual(
                    prev, "report_enospc",
                    f'exit at line {idx + 1} must be preceded by a '
                    "report_enospc() call so the ENOSPC report prints on this "
                    f"failure path; found {prev!r} instead.",
                )

    def test_enospc_report_body_unchanged(self):
        """The report itself still prints df -h and du of each RAM mount."""
        content = FISHERMAN_INSTALL.read_text(encoding="utf-8")
        for needle in (
            "df -h",
            'du -xah --max-depth=4 "$mnt"',
            "for mnt in /run /tmp /var/tmp /dev/shm",
            'grep -qi "no space left on device" "$FISH_LOG"',
        ):
            self.assertIn(
                needle, content,
                f"The ENOSPC report must still contain {needle!r} so the CI log "
                f"shows which RAM-backed mount filled.",
            )


class TestImageBuilderCloneIsPinned(unittest.TestCase):
    """The pinned-fetches allowlist silences the image-builder-cli clone, so the
    commit pin that makes that clone safe is asserted here instead."""

    def test_every_clone_is_reset_to_a_full_commit(self):
        lines = (REPO / "justfile").read_text(encoding="utf-8").splitlines()
        clones = [
            i for i, line in enumerate(lines)
            if re.match(r"\s*git clone\b.*image-builder-cli", line)
        ]
        self.assertTrue(clones, "expected an image-builder-cli clone in the justfile")

        for i in clones:
            branch = []
            for line in lines[i + 1:]:
                if re.match(r"\s*(else|elif|fi)\b", line):
                    break
                branch.append(line.strip())
            self.assertTrue(
                any(re.fullmatch(r"git reset --hard [0-9a-f]{40}", ln) for ln in branch),
                f"justfile line {i + 1}: clone must be followed by "
                "'git reset --hard <40-hex commit>' before the branch ends",
            )
