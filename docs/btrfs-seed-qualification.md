# Btrfs seed/migrate installer: qualification gates (#395)

Status: **prototype qualification only. No production cutover.** Fisherman stays
the production installer. The opt-in GNOME Setup ext4 block-copy prototype
(#394) is separate.

## Gates, in order

| # | Gate | Status |
|---|---|---|
| 1 | Strict composefs fs-verity on a btrfs seed, then after migration, on the exact signed Dakota kernel | **not qualified** on Dakota's 7.3.7 kernel (2026-12-02): fs-verity errors at every stage, see [Gate 1 in QEMU](#gate-1-in-qemu). Re-run when Dakota ships a kernel with `254e15591ee4` |
| 2 | Design agreement with Dakota and Utah maintainers on the migration backend and GUI contract | **open, blocks any migration code** |
| 3 | Explicit erase confirmation and stable target identity | not started |
| 4 | Live session survives migration; target boots without the source | not started |
| 5 | TPM2 and recovery key each unlock the target | not started |
| 6 | `bootc` update and rollback work on the migrated system | not started |
| 7 | Non-publishing QEMU CI for 1-6 | gate 1 runs in `btrfs-seed-verity.yml` (dispatch only); 3-6 not started |
| 8 | Physical Secure Boot enrollment | separate qualification, out of scope for CI |

## Gate 1 in QEMU

    just btrfs-seed-verity-qemu                                    # dakota:testing
    just btrfs-seed-verity-qemu ghcr.io/projectbluefin/dakota:stable

or dispatch `btrfs-seed-verity.yml` with an `image_ref`. Both verify the image's
cosign signature, pin its digest, and run `scripts/btrfs-seed-verity-qemu.sh`, which
boots that image's own `vmlinuz` in QEMU with no bootloader and no initrd: the image
is the read-only root over virtio-9p (the Dakota kernel has 9p and virtio-pci built
in) and `scripts/btrfs-seed-verity-check.sh` is PID 1. It uses loop files and a
hot-added zram device in guest RAM; nothing is written to a disk. It takes about 2
minutes under TCG, less with KVM, and needs root or rootless podman.

Each stage drops caches, reads every fs-verity file back in 4 KiB blocks, and
compares contents and digests with what was written. The files stand in for
composefs objects: sha512 like bootc's, one sha256, compressible and incompressible,
an unaligned tail and a small file, written with `compress=zstd:1`.

| Stage | State |
|---|---|
| `written` | fresh btrfs, before seeding |
| `seed` | `btrfstune -S 1`, mounted read-only |
| `sprout` | zram added, remounted read-write (the proposed live root); also runs the probe |
| `migrated` | target added, then zram and seed removed (Dakota #1920's migration); also the probe |
| `target` | target mounted alone, seed detached; also the probe |

The verdict line is `BTRFS_SEED_VERITY: PASS|FAIL|ERROR`; the host script also fails
if the serial log holds a kernel `FILE CORRUPTED` line. Exit 0 qualified, 1 not
qualified, 3 no verdict (the guest did not finish).

It checks btrfs's fs-verity read path and the seed and migration steps on the real
kernel. It does not mount composefs with `verity=require` (Dakota ships no
`mkcomposefs` or `cfsctl`), boot an installed system, or run the real live initrd:
those belong to gates 4 and 7, after gate 2.

### Result on 2026-12-02: not qualified

`just btrfs-seed-verity-qemu` on the signed `dakota:testing`
(`sha256:966ee7f3…`) and `dakota:stable` (`sha256:648cb3bc…`), both kernel 7.3.7,
under TCG. The two gave the same result:

| Stage | fs-verity errors logged | Read | Contents | Digests | Probe |
|---|---|---|---|---|---|
| `written` | 10 | ok | ok | ok | — |
| `seed` | 10 | ok | ok | ok | — |
| `sprout` | 10 | ok | ok | ok | FAIL |
| `migrated` | 10 | ok | ok | ok | FAIL |
| `target` | 10 | ok | ok | ok | FAIL |

Counts stop at 10 because the kernel rate-limits the message. Every read returned
the right data and every seed and migration step worked; the failure is the kernel
bug alone.

### Is the fix in Dakota's kernel?

No, as of 2026-12-02. Dakota stable `20261201` (dakota `a55e147`) and testing
(`f4cbfca`) build `elements/core/linux-fdsdk.bst` from linux-stable `v7.3.7`
(`c75c928bb4af`), the head of `linux-7.3.y`. Its `btrfs_verify_folio()` in
`fs/btrfs/extent_io.c` still calls `fsverity_verify_folio(vi, folio)`, which
`254e15591ee4` replaces with `fsverity_verify_blocks()`, and `patches/linux/`
carries no backport. The gaming variants' OGC `v7.3.6-ogc2` has the same code.
`254e15591ee4` first shipped in v7.4-rc2; a 7.3.y backport has been requested
(Dakota #1832). Do not turn verity off to pass this gate.

## Gate 1 by hand: the probe

`scripts/btrfs-verity-probe.sh <dir-on-btrfs>` runs inside a booted guest, as
root. Dakota ships no `fsverity` binary, so copy `scripts/fsverity.py` next to the
probe; it falls back to it. The probe enables sha256 fs-verity on an 8 MiB
compressible file, reads it back in 4 KiB blocks, and fails if the kernel logs
`FILE CORRUPTED` during the read. It never turns verity off. It warns when the
mount has no `compress` option, because then it does not cover the compressed path.

The probe checks newly written data only. On an installed system, also cold-read
the existing objects:

    sudo sh -c 'echo 3 > /proc/sys/vm/drop_caches'
    sudo find /sysroot/composefs/objects -type f -exec dd of=/dev/null bs=4k status=none if={} \;
    sudo dmesg | grep 'FILE CORRUPTED'   # must print nothing
    sudo bootc internals fsck            # must be clean

Why compression matters: the btrfs bug fixed by Linux `254e15591ee4`
("btrfs: fix the fsverity callback where unexpected range is verified") hits
compressed extents under large folios on v7.2+ kernels; the read still succeeds, so
only the kernel log reveals it (see Dakota #1832).

## Lessons

### Large reads and the log rate limit hide the btrfs fs-verity bug (2026-12-02)

The first probe (#486) read its file with `cat` and passed on the unfixed 7.3.7
kernel. On that kernel, `cat` and `dd bs=1M` logged no error on a file where
`dd bs=4k` and `sha256sum` logged ten. The kernel also rate-limits fs-verity
messages (10 per 5 s, then `fsverity_msg: N callbacks suppressed`), so a read right
after another burst can log nothing. Read in 4 KiB blocks, wait 6 s
(`VERITY_LOG_WAIT`) before counting, and treat the counts as lower bounds.

## Open design questions (gate 2)

Proposed in Dakota #1920: btrfs seed live root, `btrfs device add` the target then
remove the zram and seed devices, TPM2 PCR 7 sealing with a recovery key, a shared
daemon for Dakota and Utah. The GUI contract and the daemon owner are undecided.
