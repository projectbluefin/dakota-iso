#!/usr/bin/env bash
# Probe strict fs-verity on a btrfs mount (seed qualification, issue #395).
# Run INSIDE the booted guest, once on the seed and once after migration:
#   scripts/btrfs-verity-probe.sh <dir-on-btrfs>
# Never disables verity: any failure exits non-zero.
set -euo pipefail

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
# Compressible data larger than one folio.
head -c 8388608 /dev/zero | tr "\0" "A" > "$f"
sync
mark=$(dmesg | grep -c 'FILE CORRUPTED' || true)

fsverity enable --hash-alg=sha256 "$f" || { echo "FAIL: fsverity enable" >&2; exit 1; }
digest=$(fsverity measure "$f")
echo "measure: $digest"
# Drop caches so the read goes through verification, then read it all.
echo 3 > /proc/sys/vm/drop_caches 2>/dev/null || echo "WARN: cannot drop caches (not root)" >&2
cat "$f" > /dev/null

after=$(dmesg | grep -c 'FILE CORRUPTED' || true)
if (( after > mark )); then
    echo "FAIL: kernel logged fs-verity 'FILE CORRUPTED' during read (kernel lacks 254e15591ee4?)" >&2
    exit 1
fi
echo "PASS: fs-verity enabled and read back clean on $fstype"
