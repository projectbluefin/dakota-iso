# Btrfs seed/migrate installer: qualification gates (#395)

Status: **prototype qualification only. No production cutover.** Fisherman stays
the production installer. The opt-in GNOME Setup ext4 block-copy prototype
(#394) is separate.

## Gates, in order

| # | Gate | Status |
|---|---|---|
| 1 | Strict composefs fs-verity on a btrfs seed, then after migration, on the exact signed Dakota kernel | probe script exists; **not yet run on a real guest** |
| 2 | Design agreement with Dakota and Utah maintainers on the migration backend and GUI contract | **open, blocks any migration code** |
| 3 | Explicit erase confirmation and stable target identity | not started |
| 4 | Live session survives migration; target boots without the source | not started |
| 5 | TPM2 and recovery key each unlock the target | not started |
| 6 | `bootc` update and rollback work on the migrated system | not started |
| 7 | Non-publishing QEMU CI for 1-6 | not started |
| 8 | Physical Secure Boot enrollment | separate qualification, out of scope for CI |

## Gate 1: running the probe

`scripts/btrfs-verity-probe.sh <dir-on-btrfs>` runs inside the booted guest. Run it
on the seed and again after migration, and record both outputs.

The probe checks the kernel path on newly written data only: it does not read seed
extents, migrated data, or composefs objects. Gate 1 also needs a cold read of the
existing objects, before and after migration:

    sudo sh -c 'echo 3 > /proc/sys/vm/drop_caches'
    sudo find /sysroot/composefs/objects -type f -exec cat {} + > /dev/null
    sudo dmesg | grep 'FILE CORRUPTED'   # must print nothing
    sudo bootc internals fsck            # must be clean

It enables sha256 fs-verity on an 8 MiB compressible file, reads it back, and fails
if the kernel logs `FILE CORRUPTED` during the read. It never turns verity off.

Why compression matters: the btrfs bug fixed by Linux `254e15591ee4`
("btrfs: fix the fsverity callback where unexpected range is verified") hits
compressed extents under large folios on v7.2+ kernels; the read still succeeds, so
only the kernel log reveals it (see Dakota #1832). The probe warns when the mount
has no `compress` option, because then it does not cover that path.

The kernel under test is the exact signed Dakota kernel (the prototype image had
7.3.1). `254e15591ee4` first shipped in v7.4-rc2 and stable linux-7.3.y still lacks it
(Dakota #1832), so a 7.3 kernel without a Dakota backport is expected to fail. The
probe has not been run on the signed kernel and its patch set is unchecked.

## Open design questions (gate 2)

Proposed in Dakota #1920: btrfs seed live root, `btrfs device add` the target then
remove the zram and seed devices, TPM2 PCR 7 sealing with a recovery key, a shared
daemon for Dakota and Utah. The GUI contract and the daemon owner are undecided.
