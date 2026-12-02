#!/usr/bin/env bash
# Probe strict fs-verity on a btrfs mount (seed qualification, issue #395).
# Run INSIDE the booted guest, once on the seed and once after migration:
#   scripts/btrfs-verity-probe.sh <dir-on-btrfs>
# Never disables verity: any failure exits non-zero.
set -euo pipefail

DROP_CACHES="${DROP_CACHES:-/proc/sys/vm/drop_caches}"
# Dakota ships no fsverity binary; the ioctl helper next to this script stands in.
if command -v fsverity >/dev/null; then
    fsverity=(fsverity)
else
    fsverity=(python3 "$(dirname "${BASH_SOURCE[0]}")/fsverity.py")
fi

corruption_count() {
    local log
    log=$(dmesg) || { echo "FAIL: cannot read the kernel log; run as root" >&2; return 1; }
    grep -c 'FILE CORRUPTED' <<<"$log" || true
}

dir="${1:-}"
[[ -n "$dir" && -d "$dir" ]] || { echo "usage: $0 <dir-on-btrfs>" >&2; exit 2; }

fstype=$(findmnt -n -o FSTYPE --target "$dir")
opts=$(findmnt -n -o OPTIONS --target "$dir")
echo "kernel: $(uname -r)"
echo "fstype: $fstype"
echo "options: $opts"
[[ "$fstype" == btrfs ]] || { echo "FAIL: $dir is not on btrfs" >&2; exit 1; }
# Compressed extents are what trigger the btrfs verity bug fixed by
# Linux 254e15591ee4, so the probe must exercise them.
[[ "$opts" == *compress* ]] || echo "WARN: mount has no compress option; the compressed-extent path is not exercised" >&2

work=$(mktemp -d "$dir/.verity-probe.XXXXXX")
trap 'rm -rf "$work"' EXIT
f="$work/probe.bin"
# Compressible, but no two 4 KiB blocks are identical: with uniform data a stale
# page can hash to the expected value and hide the bug. 8 bytes x 1048576 = 8 MiB.
seq -w 1 1048576 > "$f"
sync
mark=$(corruption_count) || exit 1

"${fsverity[@]}" enable --hash-alg=sha256 "$f" || { echo "FAIL: fsverity enable" >&2; exit 1; }
digest=$("${fsverity[@]}" measure "$f")
echo "measure: $digest"
# Drop caches so the read goes through verification, then read it all.
# Without this the read is served from the page cache and verifies nothing.
# The kernel rate-limits fs-verity messages (10 per 5 s): wait out a window
# an earlier read may have opened, so this read's first error is logged.
sleep "${VERITY_LOG_WAIT:-6}"
{ echo 3 > "$DROP_CACHES"; } 2>/dev/null || { echo "FAIL: cannot drop caches; run as root" >&2; exit 1; }
# Read in 4 KiB blocks: large reads can hide the bug. On Dakota's 7.3.7 kernel
# `cat` and `dd bs=1M` logged nothing while `dd bs=4k` and sha256sum logged errors.
dd if="$f" of=/dev/null bs=4k status=none || { echo "FAIL: read error on the fs-verity file" >&2; exit 1; }

after=$(corruption_count) || exit 1
if (( after > mark )); then
    echo "FAIL: kernel logged fs-verity 'FILE CORRUPTED' during read (kernel lacks 254e15591ee4?)" >&2
    exit 1
fi
echo "PASS: fs-verity enabled and read back clean on $fstype"
