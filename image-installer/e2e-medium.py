#!/usr/bin/env python3
"""End-to-end test of the Dakota gnome-setup medium: live boot, install, installed boot.

usage: e2e-medium.py --iso MEDIUM.iso --work DIR [--boot-as usb|cdrom] [--flatpaks N]

Stage 1 boots the medium in QEMU (UEFI, Secure Boot off, swtpm TPM 2.0, no
network) with an empty target disk, and runs in the guest what gnome-setup's
installer, recovery key and done pages run, in order:

  * io.systemd.SysInstall.Run over /run/dakota-live/sysinstall.sock with the
    definitions dakota-live-definitions wrote at boot (/run/dakota-live/repart.d),
    erase=true: the medium's ESP block-copied, the root into LUKS2 bound to
    the TPM (for an EROFS medium: a new btrfs filled with CopyFiles=);
  * dakota-sysinstall-post@<target>.service (stage the installed entry);
  * systemd-cryptenroll --recovery-key, wiping the empty passphrase slot
    systemd-repart enrolled (gnome-setup's recovery key page);
  * dakota-sysinstall-post@<target>.service again (publish the entry).

The steps reach the guest as a unit handed to systemd as a credential
(systemd.extra-unit.*), so the medium is not changed and needs no SSH. They
report on the serial port.

Stage 2 boots the target disk alone, with the same TPM and firmware
variables. It passes when the root is btrfs on dm-crypt unlocked by the TPM
(no prompt), the kernel command line carries a strict composefs digest and
every composefs object has fs-verity, the baked Flatpaks are there (at least
--flatpaks apps), the display manager is up, and no live leftovers remain.

Needs qemu-system-x86_64, KVM, OVMF (edk2) and swtpm.
"""
from __future__ import annotations

import argparse
import base64
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FIRMWARE = [
    ("/usr/share/OVMF/OVMF_CODE_4M.fd", "/usr/share/OVMF/OVMF_VARS_4M.fd"),
    ("/usr/share/edk2/ovmf/OVMF_CODE.fd", "/usr/share/edk2/ovmf/OVMF_VARS.fd"),
    ("/usr/share/OVMF/OVMF_CODE.fd", "/usr/share/OVMF/OVMF_VARS.fd"),
]
TARGET_SERIAL = "e2e-target"
FIRMWARE_NO_BOOT = "No bootable option or device was found"

INSTALL_SCRIPT = r"""#!/usr/bin/bash
set -euo pipefail
say() { echo "E2E: $*"; }
trap 'echo "E2E_INSTALL_FAILED line $LINENO"; journalctl -b --no-pager -o cat | grep -iE "repart|sysinstall|dakota" | tail -n 80' ERR
trap 'rc=$?; (( rc == 0 )) || echo "E2E_INSTALL_FAILED exit ${rc}"' EXIT
target="$(realpath /dev/disk/by-id/virtio-%(serial)s)"
# gnome-setup names the confirmed disk by its sequence number, and the
# Dakota repart rejects any other spelling of the target.
node="/dev/disk/by-diskseq/$(cat "/sys/class/block/${target#/dev/}/diskseq")"
say "target ${target} (${node})"
for _ in $(seq 120); do [[ -S /run/dakota-live/sysinstall.sock ]] && break; sleep 1; done
say "definitions:"; for f in /run/dakota-live/repart.d/*.conf; do say "$f: $(tr '\n' ' ' <"$f")"; done
say "medium root: $(findmnt -nro SOURCE,FSTYPE /sysroot)"
# What gnome-setup's disk page asks first: the disks it may offer. The GUI E2E
# saw "No Usable Disks Detected" with this 64 GB blank target.
say "candidate devices:"
varlinkctl call --more --timeout=300 /run/dakota-live/sysinstall.sock io.systemd.SysInstall.ListCandidateDevices \
    '{"definitions":["/run/dakota-live/repart.d"]}' 2>&1 | tr -d '\n' | sed 's/}{/}\n{/g; s/$/\n/' | sed 's/^/E2E: candidate /' || true
journalctl -b --no-pager -o cat --since=-60s | grep -iE "repart|sysinstall|candidate|eligible" | tail -n 20 | sed 's/^/E2E: list: /' || true
start=$(date +%%s)
# Every two minutes: what the installer is doing (its journal, its processes, the target).
(
    while sleep 120; do
        say "progress at $(( $(date +%%s) - start )) s:"
        journalctl -b --no-pager -o short-monotonic --since=-125s | grep -iE "repart|sysinstall|cryptsetup|btrfs|dm-" | tail -n 15
        ps -eo pid,etime,stat,wchan:24,args | grep -E "systemd-(repart|sysinstall)|mkfs|cryptsetup" | grep -v grep
        lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINTS "${target}" | sed 's/^/  /'
    done
) &
watcher=$!
varlinkctl call --more --timeout=infinity /run/dakota-live/sysinstall.sock io.systemd.SysInstall.Run \
    "{\"node\":\"${node}\",\"definitions\":[\"/run/dakota-live/repart.d\"],\"erase\":true}" \
    | tr -d '\n' | sed 's/}{/}\n{/g; s/$/\n/' | awk '{ n++; if (n %% 25 == 1) print "E2E: reply " $0; last = $0 } END { print "E2E: last reply " last }'
kill "${watcher}" 2>/dev/null || true
say "sysinstall done in $(( $(date +%%s) - start )) s"
unit="dakota-sysinstall-post@$(systemd-escape --path "${target}").service"
systemctl start "${unit}" || { journalctl -u "${unit}" --no-pager | tail -n 60; exit 1; }
cryptenroll=/usr/libexec/dakota-sysinstall/systemd-cryptenroll
[[ -x "${cryptenroll}" ]] || cryptenroll=systemd-cryptenroll
dev="$(lsblk -rnpo NAME,FSTYPE "${target}" | awk '$2 == "crypto_LUKS" {print $1}')"
empty="$("${cryptenroll}" "${dev}" | awk '$2 == "password" {print $1}')"
key="$("${cryptenroll}" --unlock-key-file=/dev/null --recovery-key --wipe-slot="${empty}" "${dev}" 2>/dev/null | grep -Eo '([a-z]{8}-){7}[a-z]{8}' | tail -n 1)"
[[ -n "${key}" ]] || { say "no recovery key"; exit 1; }
say "recovery key enrolled"
"${cryptenroll}" "${dev}"
systemctl restart "${unit}" || { journalctl -u "${unit}" --no-pager | tail -n 60; exit 1; }
say "install took $(( $(date +%%s) - start )) s"
lsblk -o NAME,SIZE,TYPE,FSTYPE,PARTLABEL "${target}"
echo E2E_INSTALL_OK
sleep 3  # let the serial copy drain
systemctl poweroff --no-block
"""

CHECK_SCRIPT = r"""#!/usr/bin/bash
set -uo pipefail
say() { echo "E2E: $*"; }
fail=0
check() { if eval "$2" >/dev/null 2>&1; then say "ok: $1"; else say "FAIL: $1"; fail=1; fi; }
for _ in $(seq 300); do systemctl is-active -q display-manager.service && break; sleep 1; done
say "cmdline: $(cat /proc/cmdline)"
say "sysroot: $(findmnt -nro SOURCE,FSTYPE /sysroot)"
check "display manager running" "systemctl is-active -q display-manager.service"
check "root is btrfs" "[[ \$(findmnt -nro FSTYPE /sysroot) == btrfs ]]"
check "root is on dm-crypt" "[[ \$(lsblk -nro TYPE \$(findmnt -nro SOURCE /sysroot | sed 's/\[.*//') ) == crypt ]]"
check "strict composefs digest" "grep -Eq 'composefs(\.digest)?=[^? ]' /proc/cmdline && ! grep -Eq 'composefs(\.digest)?=\?' /proc/cmdline"
check "every object has fs-verity" "bootc internals cfs --repo /sysroot/composefs --require-verity fsck"
check "no live entry or live initrd" "! ls /boot/loader/entries/dakota-live.conf /efi/loader/entries/dakota-live.conf /boot/dakota-live-initrd.img /efi/dakota-live-initrd.img"
check "not a live boot" "! grep -qw dakota.live /proc/cmdline"
apps=$(flatpak list --system --app --columns=application 2>/dev/null | wc -l)
say "flatpak apps: ${apps}"
check "at least %(flatpaks)d Flatpak apps" "(( apps >= %(flatpaks)d ))"
bootc status 2>&1 | head -n 20
systemctl --failed --no-legend --plain | sed 's/^/E2E: failed unit: /'
if (( fail == 0 )); then echo E2E_INSTALLED_OK; else echo E2E_INSTALLED_FAILED; fi
sleep 3  # let the serial copy drain
systemctl poweroff --no-block
"""


# Prepended to every guest script: each output line also goes to the serial
# port, reopened per line. Not a tty fd held open (StandardOutput=tty):
# serial-getty's vhangup() on ttyS0 cuts off every earlier opener, which
# silently killed the install script mid-install. Not the console either: an
# installed system's command line has no console=ttyS0.
TO_SERIAL = (
    'exec > >(while IFS= read -r line; do printf "%s\\n" "$line"; '
    'printf "%s\\n" "$line" >/dev/ttyS0 2>/dev/null; done) 2>&1\n'
)


def unit_for(script: str, name: str, after: str) -> str:
    head, _, body = script.partition("\n")
    script = f"{head}\n{TO_SERIAL}{body}" if head.startswith("#!") else TO_SERIAL + script
    encoded = base64.b64encode(script.encode()).decode()
    return (
        "[Unit]\n"
        f"Description=E2E {name}\n"
        f"After={after}\n"
        "[Service]\n"
        "Type=oneshot\n"
        "StandardOutput=journal\nStandardError=journal\n"
        f"ExecStart=/usr/bin/bash -c 'echo {encoded} | base64 -d > /run/e2e-{name}.sh && exec bash /run/e2e-{name}.sh'\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )


def credential(name: str, value: str) -> list[str]:
    data = base64.b64encode(value.encode()).decode()
    return ["-smbios", f"type=11,value=io.systemd.credential.binary:{name}={data}"]


EMERGENCY_UNIT = (
    "[Unit]\nDescription=E2E emergency report\nDefaultDependencies=no\n"
    "[Service]\nType=oneshot\nStandardOutput=journal+console\n"
    "ExecStart=/usr/bin/bash -c '{ echo E2E_EMERGENCY; systemctl --failed --no-legend; "
    "journalctl -b -p err --no-pager | tail -n 40; } > /dev/ttyS0 2>&1'\n"
)


def unit_credentials(name: str, unit: str, target: str) -> list[str]:
    """A unit for the guest, and what starts it: systemd-debug-generator writes
    credential units but ignores their [Install] sections, so a drop-in on the
    target pulls it in (as projectbluefin/dakota scripts/iso_smoke_boot.py does)."""
    return [
        *credential(f"systemd.extra-unit.{name}.service", unit),
        *credential(f"systemd.unit-dropin.{target}", f"[Unit]\nWants={name}.service\n"),
        *credential("systemd.extra-unit.e2e-emergency.service", EMERGENCY_UNIT),
        *credential("systemd.unit-dropin.emergency.target", "[Unit]\nWants=e2e-emergency.service\n"),
    ]


def firmware() -> tuple[str, str]:
    for code, varstore in FIRMWARE:
        if Path(code).exists() and Path(varstore).exists():
            return code, varstore
    raise SystemExit("no OVMF firmware found")


def wait_for(log: Path, proc: subprocess.Popen, markers: dict[str, bool], timeout: int) -> bool:
    deadline = time.time() + timeout
    seen = 0
    while time.time() < deadline:
        text = log.read_text(errors="replace") if log.exists() else ""
        for line in text[seen:].splitlines():
            if "E2E" in line or "DAKOTA_LIVE_READY" in line:
                print("  " + line.strip(), flush=True)
        seen = len(text)
        for marker, result in markers.items():
            if marker in text:
                return result
        if proc.poll() is not None:
            print(f"  QEMU exited ({proc.returncode})", flush=True)
            return False
        time.sleep(2)
    print("  timed out", flush=True)
    return False


def qemu(args, work: Path, drives: list[str], creds: list[str], log: Path, tpm_sock: Path) -> subprocess.Popen:
    code, _ = firmware()
    command = [
        "qemu-system-x86_64", "-machine", f"q35,accel={args.accel}",
        *(["-cpu", "host"] if args.accel == "kvm" else ["-cpu", "max", "-accel", "tcg,thread=multi"]),
        "-smp", str(args.cpus),
        "-m", str(args.ram), "-display", "none", "-vga", "virtio", "-nic", "none", "-no-reboot",
        "-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={code}",
        "-drive", f"if=pflash,unit=1,format=raw,file={work / 'vars.fd'}",
        "-chardev", f"socket,id=tpm,path={tpm_sock}", "-tpmdev", "emulator,id=tpm0,chardev=tpm",
        "-device", "tpm-tis,tpmdev=tpm0",
        "-serial", f"file:{log}", *drives, *creds,
    ]
    print("+ " + " ".join(command), flush=True)
    return subprocess.Popen(command)


def swtpm(work: Path) -> tuple[subprocess.Popen, Path]:
    state = work / "tpm"
    state.mkdir(exist_ok=True)
    sock = work / "tpm.sock"
    sock.unlink(missing_ok=True)
    proc = subprocess.Popen(["swtpm", "socket", "--tpm2", "--tpmstate", f"dir={state}",
                             "--ctrl", f"type=unixio,path={sock}", "--flags", "startup-clear"])
    for _ in range(50):
        if sock.exists():
            break
        time.sleep(0.1)
    return proc, sock


def stop(proc: subprocess.Popen, timeout: int = 120) -> None:
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--iso", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--boot-as", choices=("usb", "cdrom"), default="usb")
    parser.add_argument("--flatpaks", type=int, default=1, help="minimum Flatpak apps on the installed system")
    parser.add_argument("--target-size", default="40G")
    parser.add_argument("--ram", type=int, default=8192)
    parser.add_argument("--cpus", type=int, default=4)
    parser.add_argument("--accel", choices=("kvm", "tcg"), default="kvm", help="tcg: no KVM, very slow")
    parser.add_argument("--live-only", action="store_true", help="stop once the live session is ready")
    parser.add_argument("--live-timeout", type=int, default=2400)
    parser.add_argument("--installed-timeout", type=int, default=900)
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    _, varstore = firmware()
    shutil.copy(varstore, work / "vars.fd")
    target = work / "target.raw"
    target.unlink(missing_ok=True)
    subprocess.run(["truncate", "-s", args.target_size, str(target)], check=True)
    results: dict[str, str] = {}

    tpm, sock = swtpm(work)
    try:
        if args.boot_as == "usb":
            medium = ["-device", "qemu-xhci,id=xhci",
                      "-drive", f"if=none,id=medium,format=raw,readonly=on,file={args.iso.resolve()}",
                      "-device", "usb-storage,bus=xhci.0,drive=medium,removable=on,bootindex=1"]
        else:
            medium = ["-drive", f"if=none,id=medium,format=raw,readonly=on,media=cdrom,file={args.iso.resolve()}",
                      "-device", "ide-cd,drive=medium,bootindex=1"]
        disk = ["-drive", f"if=none,id=target,format=raw,file={target}",
                "-device", f"virtio-blk-pci,drive=target,serial={TARGET_SERIAL}"]
        log = work / "live-serial.log"
        log.unlink(missing_ok=True)
        unit = unit_for(INSTALL_SCRIPT % {"serial": TARGET_SERIAL}, "install", "dakota-live-ready.service")
        if args.live_only:
            unit = unit_for("#!/usr/bin/bash\nfindmnt /sysroot; cat /run/dakota-live/repart.d/*.conf\n"
                            "echo E2E_INSTALL_OK\nsystemctl poweroff --no-block\n", "live", "dakota-live-ready.service")
        print(f"=== Stage 1: live boot from {args.boot_as} and install", flush=True)
        start = time.time()
        vm = qemu(args, work, medium + disk, unit_credentials("e2e-install", unit, "multi-user.target"), log, sock)
        ok = wait_for(log, vm, {"E2E_INSTALL_OK": True, "E2E_INSTALL_FAILED": False,
                                "E2E_EMERGENCY": False, "Kernel panic": False, FIRMWARE_NO_BOOT: False},
                      args.live_timeout)
        stop(vm)
        if not ok and FIRMWARE_NO_BOOT in log.read_text(errors="replace"):
            # OVMF now and then fails to start from the USB stick ("Not Found") and
            # waits at its prompt; the same medium boots on a second power-on.
            print("  firmware found no bootable medium; powering on once more", flush=True)
            log.unlink(missing_ok=True)
            vm = qemu(args, work, medium + disk, unit_credentials("e2e-install", unit, "multi-user.target"), log, sock)
            ok = wait_for(log, vm, {"E2E_INSTALL_OK": True, "E2E_INSTALL_FAILED": False,
                                    "E2E_EMERGENCY": False, "Kernel panic": False, FIRMWARE_NO_BOOT: False},
                          args.live_timeout)
            stop(vm)
        results["install"] = f"{'pass' if ok else 'fail'} ({int(time.time() - start)} s)"
        if not ok or args.live_only:
            return report(work, results, 0 if ok else 1)
    finally:
        tpm.terminate()

    tpm, sock = swtpm(work)
    try:
        log = work / "installed-serial.log"
        log.unlink(missing_ok=True)
        unit = unit_for(CHECK_SCRIPT % {"flatpaks": args.flatpaks}, "check", "graphical.target")
        print("=== Stage 2: boot the installed disk alone", flush=True)
        start = time.time()
        disk = ["-drive", f"if=none,id=target,format=raw,file={target}",
                "-device", f"virtio-blk-pci,drive=target,serial={TARGET_SERIAL},bootindex=1"]
        vm = qemu(args, work, disk, unit_credentials("e2e-check", unit, "graphical.target"), log, sock)
        ok = wait_for(log, vm, {"E2E_INSTALLED_OK": True, "E2E_INSTALLED_FAILED": False,
                                "E2E_EMERGENCY": False, "Kernel panic": False, FIRMWARE_NO_BOOT: False},
                      args.installed_timeout)
        stop(vm)
        results["installed-boot"] = f"{'pass' if ok else 'fail'} ({int(time.time() - start)} s)"
        return report(work, results, 0 if ok else 1)
    finally:
        tpm.terminate()


def report(work: Path, results: dict[str, str], status: int) -> int:
    (work / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    print(json.dumps(results, indent=2), flush=True)
    return status


if __name__ == "__main__":
    sys.exit(main())
