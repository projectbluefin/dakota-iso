#!/usr/bin/bash
# fs-verity on a btrfs seed, its sprout and after migration (issue #395, gate 1).
#
# Runs as root on the kernel under test, on loop files and a hot-added zram
# device only; it never touches a real disk:
#   - as PID 1 of the guest scripts/btrfs-seed-verity-qemu.sh boots, or
#   - by hand on a booted system: sudo scripts/btrfs-seed-verity-check.sh
#
# Stages, each a cold read of every fs-verity file plus a digest check:
#   written   files on a fresh btrfs mounted compress=zstd:1, before seeding
#   seed      the same filesystem made a seed (btrfstune -S 1), mounted read-only
#   sprout    a zram device added and the filesystem remounted read-write, as
#             the proposed installer's live root (Dakota #1920)
#   migrated  a target device added, then the zram device and the seed removed
#   target    the target mounted alone, with the seed detached
# sprout, migrated and target also run btrfs-verity-probe.sh on new data.
#
# The last line is the verdict: "BTRFS_SEED_VERITY: PASS|FAIL|ERROR ...".
# FAIL: an fs-verity error, unreadable data or a changed digest. ERROR: a seed
# or migration step itself failed. Verity is never turned off.
set -uo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

here=$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")
pid1=false
if (( $$ == 1 )); then
    pid1=true
    mount -t proc proc /proc
    mount -t sysfs sysfs /sys
    mount -t devtmpfs devtmpfs /dev
    mount -t tmpfs tmpfs /run
    mount -t tmpfs tmpfs /tmp
fi

# Dakota ships no fsverity binary; the ioctl helper next to this script stands in.
if command -v fsverity >/dev/null; then fsverity=(fsverity); else fsverity=(python3 "$here/fsverity.py"); fi
kernel=$(uname -r)
work=""
mnt=""
seed_dev=""
target_dev=""
zram_id=""
failed=()

cleanup() {
    [[ -n "$mnt" ]] && mountpoint -q "$mnt" && umount "$mnt"
    [[ -n "$seed_dev" ]] && losetup -d "$seed_dev" 2>/dev/null
    [[ -n "$target_dev" ]] && losetup -d "$target_dev" 2>/dev/null
    if [[ -n "$zram_id" ]]; then
        echo 1 > "/sys/block/zram$zram_id/reset"
        echo "$zram_id" > /sys/class/zram-control/hot_remove
    fi
    [[ -n "$work" ]] && rm -rf "$work"
}

# finish <exit code> <verdict>: print the verdict last; as PID 1, power off.
finish() {
    cleanup 2>/dev/null
    echo "BTRFS_SEED_VERITY: $2 kernel=$kernel"
    if $pid1; then
        sync
        echo o > /proc/sysrq-trigger
        sleep 30
        # Still here (no sysrq): PID 1 exiting panics; panic=-1 and QEMU -no-reboot end the VM.
    fi
    exit "$1"
}

# step <command...>: a seed or migration step; its failure ends the run as ERROR.
step() {
    echo "+ $*"
    "$@" || finish 1 "ERROR step failed: $*"
}

# corruptions: how many fs-verity "FILE CORRUPTED" lines the kernel log holds.
# Runs in a command substitution, so the caller turns its failure into ERROR.
corruptions() {
    local log
    log=$(dmesg) || return 1
    grep -c 'FILE CORRUPTED' <<<"$log" || true
}

# check <stage>: drop caches, read every file back cold, compare contents and digests.
# The kernel rate-limits fs-verity messages (10 per 5 s, then "callbacks
# suppressed"), so the counts are lower bounds; waiting out the window first
# makes sure this stage's first error is logged, not swallowed by the last one's.
# The cold read uses 4 KiB blocks: on 7.3.7 large reads (cat, dd bs=1M) hid the
# bug that 4 KiB reads and sha256sum showed.
check() {
    local stage=$1 mark after f readable=ok content=ok digests=ok
    mark=$(corruptions) || finish 1 "ERROR cannot read the kernel log; run as root"
    sleep "${VERITY_LOG_WAIT:-6}"
    sync
    echo 3 > /proc/sys/vm/drop_caches || finish 1 "ERROR cannot drop caches; run as root"
    for f in "$mnt"/objects/*; do
        dd if="$f" of=/dev/null bs=4k status=none || readable=FAILED
    done
    (cd "$mnt/objects" && sha256sum --quiet -c "$work/sums") || content=FAILED
    if ! "${fsverity[@]}" measure "$mnt"/objects/* > "$work/digests.$stage" \
        || ! cmp -s "$work/digests" "$work/digests.$stage"; then
        digests=CHANGED
    fi
    after=$(corruptions) || finish 1 "ERROR cannot read the kernel log; run as root"
    echo "STAGE $stage: fs-verity errors logged=$((after - mark)) read=$readable contents=$content digests=$digests"
    if (( after > mark )) || [[ "$readable" != ok || "$content" != ok || "$digests" != ok ]]; then
        failed+=("$stage")
    fi
}

probe() {
    bash "$here/btrfs-verity-probe.sh" "$mnt" || failed+=("$1-probe")
}

(( EUID == 0 )) || { echo "usage: run as root (or as PID 1 of the QEMU guest)" >&2; exit 2; }
echo "kernel: $(cat /proc/version)"
echo "btrfs-progs: $(btrfs --version)"
modprobe btrfs 2>/dev/null
modprobe zram 2>/dev/null
work=$(mktemp -d "${TMPDIR:-/tmp}/btrfs-seed-verity.XXXXXX") || finish 1 "ERROR mktemp"
mnt="$work/mnt"
mkdir "$mnt"
step truncate -s 1G "$work/seed.img" "$work/target.img"
seed_dev=$(losetup -f --show "$work/seed.img") || finish 1 "ERROR losetup seed"
target_dev=$(losetup -f --show "$work/target.img") || finish 1 "ERROR losetup target"

# The corpus stands in for composefs objects (sha512, like bootc's), plus a sha256
# file, an unaligned tail, a small file and an incompressible one. Every 4 KiB
# block of the compressible files is distinct, so a block verified before it was
# read cannot happen to hash right.
step mkfs.btrfs -q -f -L btrfs-seed-verity "$seed_dev"
step mount -o compress=zstd:1 "$seed_dev" "$mnt"
write_corpus() {
    local d="$mnt/objects"
    mkdir "$d" &&
        seq -w 1 1048576 > "$d/seq-8m" &&
        seq 1 500000 > "$d/seq-unaligned" &&
        seq -f 'object line %.0f' 1 300000 > "$d/seq-sha256" &&
        seq 1 300 > "$d/small" &&
        head -c 4194404 /dev/urandom > "$d/random" &&
        sync
}
write_corpus || finish 1 "ERROR writing the corpus"
for f in "$mnt"/objects/*; do
    alg=sha512
    [[ "$f" == */seq-sha256 ]] && alg=sha256
    step "${fsverity[@]}" enable --hash-alg="$alg" "$f"
done
(cd "$mnt/objects" && sha256sum ./*) > "$work/sums" || finish 1 "ERROR sha256sum"
"${fsverity[@]}" measure "$mnt"/objects/* > "$work/digests" || finish 1 "ERROR fsverity measure"
cat "$work/digests"
check written
step umount "$mnt"

step btrfstune -S 1 "$seed_dev"
step mount -o ro "$seed_dev" "$mnt"
check seed

zram_id=$(cat /sys/class/zram-control/hot_add) || finish 1 "ERROR no zram device"
step sh -c "echo 512M > /sys/block/zram$zram_id/disksize"
step btrfs device add -f "/dev/zram$zram_id" "$mnt"
step mount -o remount,rw,compress=zstd:1 "$mnt"
check sprout
probe sprout

step btrfs device add -f "$target_dev" "$mnt"
step btrfs device remove "/dev/zram$zram_id" "$mnt"
step btrfs device remove "$seed_dev" "$mnt"
step btrfs filesystem show "$mnt"
check migrated
probe migrated

step umount "$mnt"
step losetup -d "$seed_dev"
seed_dev=""
step sh -c "echo 1 > /sys/block/zram$zram_id/reset; echo $zram_id > /sys/class/zram-control/hot_remove"
zram_id=""
step btrfs device scan --forget
step mount -o compress=zstd:1 "$target_dev" "$mnt"
check target
probe target

dmesg | grep 'FILE CORRUPTED' | head -n 5
if (( ${#failed[@]} )); then
    finish 1 "FAIL stages=$(IFS=,; echo "${failed[*]}")"
fi
finish 0 PASS
