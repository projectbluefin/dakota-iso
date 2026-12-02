#!/usr/bin/bash
# Boot the kernel of a Dakota image in QEMU and run btrfs-seed-verity-check.sh
# on it: fs-verity on a btrfs seed, its sprout and after migration (issue #395).
#
#   scripts/btrfs-seed-verity-qemu.sh <image-ref> [<out-dir>]
#   scripts/btrfs-seed-verity-qemu.sh --verdict <serial.log>
#
# The guest is the image itself, with no bootloader and no initrd: its vmlinuz,
# its filesystem as a read-only virtio-9p root, and the check script as PID 1.
# The seed, sprout and target are loop files and zram in guest RAM: nothing is
# written to a disk and nothing is published. Pass the digest-pinned ref that
# scripts/verify-image-signature.sh prints (the just recipe and the workflow do),
# so the kernel under test is the signed one. Runs as root, or rootless through
# podman unshare. The serial log goes to <out-dir>/serial.log.
#
# Exit: 0 qualified, 1 not qualified (an fs-verity failure or a failed seed or
# migration step), 2 usage, 3 no verdict (the guest did not finish).
set -euo pipefail

MARK='BTRFS_SEED_VERITY: '
GUEST_DIR=btrfs-seed-verity

# verdict <serial log>: the guest's verdict, checked against the kernel's own messages.
verdict() {
    local log=$1 line
    line=$(grep -ao "${MARK}[A-Z].*" "$log" | tail -n 1 | tr -d '\r') || true
    if [[ -z "$line" ]]; then
        echo "NO VERDICT: the guest did not finish (see $log)"
        return 3
    fi
    echo "$line"
    # The guest counts these itself; the serial log is the second witness.
    if grep -aqE 'fs-verity \(.*\): FILE CORRUPTED' "$log"; then
        echo "NOT QUALIFIED: the kernel logged fs-verity FILE CORRUPTED"
        return 1
    fi
    if [[ "$line" == "${MARK}PASS"* ]]; then
        echo "QUALIFIED"
        return 0
    fi
    echo "NOT QUALIFIED"
    return 1
}

if [[ "${1:-}" == --verdict ]]; then
    [[ $# -eq 2 ]] || { echo "usage: $0 --verdict <serial.log>" >&2; exit 2; }
    rc=0
    verdict "$2" || rc=$?
    exit "$rc"
fi
[[ $# -ge 1 && $# -le 2 ]] || { echo "usage: $0 <image-ref> [<out-dir>]" >&2; exit 2; }
# podman mount needs root; a rootless store gets it inside podman unshare.
(( EUID == 0 )) || exec podman unshare "$(readlink -f "$0")" "$@"

ref=$1
out=${2:-output/btrfs-seed-verity}
here=$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")
mkdir -p "$out"
log="$(readlink -f "$out")/serial.log"

podman image exists "$ref" || podman pull -q "$ref" >/dev/null
ctr=$(podman create --entrypoint /usr/bin/true "$ref")
mounted=false
cleanup() {
    if $mounted; then podman umount "$ctr" >/dev/null || true; fi
    podman rm -f "$ctr" >/dev/null || true
}
trap cleanup EXIT
mnt=$(podman mount "$ctr")
mounted=true
# The container's own writable layer: the image's files stay as published.
install -d "$mnt/$GUEST_DIR"
install -m 0755 "$here/btrfs-seed-verity-check.sh" "$here/btrfs-verity-probe.sh" "$here/fsverity.py" "$mnt/$GUEST_DIR/"

shopt -s nullglob
kernels=("$mnt"/usr/lib/modules/*/vmlinuz)
if (( ${#kernels[@]} != 1 )); then
    echo "ERROR: expected one kernel under /usr/lib/modules in $ref, found ${#kernels[@]}" >&2
    exit 3
fi
if [[ -w /dev/kvm ]]; then
    accel=(-accel kvm -cpu host)
else
    echo "WARN: /dev/kvm is not writable; falling back to TCG emulation (slow)" >&2
    accel=(-accel tcg -cpu max)
fi

echo "==> Booting kernel $(basename "$(dirname "${kernels[0]}")") of $ref"
timeout "${BTRFS_SEED_VERITY_TIMEOUT:-1200}" qemu-system-x86_64 -machine q35 "${accel[@]}" -smp 2 -m 3072 \
    -display none -monitor none -serial stdio -no-reboot \
    -kernel "${kernels[0]}" \
    -append "root=dakota rootfstype=9p rootflags=trans=virtio,version=9p2000.L,msize=1048576,cache=loose ro console=ttyS0 panic=-1 init=/$GUEST_DIR/btrfs-seed-verity-check.sh" \
    -virtfs "local,path=$mnt,mount_tag=dakota,security_model=none,readonly=on,multidevs=remap" \
    </dev/null 2>&1 | tee "$log" || true

rc=0
verdict "$log" || rc=$?
exit "$rc"
