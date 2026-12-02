#!/usr/bin/bash
# build-erofs-medium.sh — turn the raw gnome-setup medium into the release ISO.
#
# Usage (root): build-erofs-medium.sh RAW VAR_TREE|- OUT_ISO [INSTALLER_IMAGE]
#
# build-raw-image.sh writes a bootc composefs install on ext4: every byte of
# it uncompressed, which is why a block-copy medium is larger than the
# squashfs ISO. The live session never writes to that root (ro, composefs
# transient root, systemd.volatile=state), so it can be any read-only
# filesystem the initramfs mounts. This packs it as EROFS with LZMA (1 MiB
# physical clusters, fragments, inode-level fragment dedupe: Fedora's live
# media settings) and lays the result out as:
#
#   ESP   the medium's ESP, live entry pointed at the EROFS root
#   root  the EROFS image (GPT root type, a new filesystem UUID)
#   + an El Torito boot catalog for the ESP (systemd-repart --el-torito), so
#     the same file boots as a USB disk and as an optical disc.
#
# The installer cannot block-copy a read-only root into a writable system, so
# dakota-live-definitions gives the root Format=btrfs and CopyFiles=/sysroot:/
# when the medium root is EROFS, and dakota-sysinstall-post turns fs-verity
# on in the copy (EROFS has none, so the live entry's composefs digest is
# optional, "?", as on dakota's own btrfs seed ISO).
#
# VAR_TREE, unless "-", is copied (hard links kept) into the deployment's
# shared /var before packing: a prepared lib/flatpak, so the live session and
# the installed system have the apps offline.
#
# INSTALLER_IMAGE (default localhost/dakota-gnome-setup-live) supplies
# systemd-repart; mkfs.erofs comes from $MKFS_EROFS or a Fedora container.
set -euo pipefail

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
[[ ${EUID} -eq 0 ]] || die "must run as root"
[[ $# -ge 3 && $# -le 4 ]] || die "usage: build-erofs-medium.sh RAW VAR_TREE|- OUT_ISO [INSTALLER_IMAGE]"
RAW="$(realpath -e -- "$1")"
VAR_TREE="$2"
OUT="$(realpath -m -- "$3")"
IMAGE="${4:-localhost/dakota-gnome-setup-live}"
EPOCH="${SOURCE_DATE_EPOCH:-1321009871}"
ESP_TYPE=c12a7328-f81f-11d2-ba4b-00a0c93ec93b
FEDORA_IMAGE="${FEDORA_IMAGE:-registry.fedoraproject.org/fedora:43@sha256:a19e8544313a675e6529d3242f74f0015beebdd1834d0bf9b132e669f734f2bf}"
# shellcheck disable=SC2054 # commas belong to the mkfs.erofs options
EROFS_OPTIONS=(-zlzma,level=6,dictsize=8388608 -C1048576 -Eall-fragments,fragdedupe=inode)
[[ "${VAR_TREE}" == - || -d "${VAR_TREE}" ]] || die "VAR_TREE must be a directory or -"
[[ ! -e "${OUT}" ]] || die "output already exists: ${OUT}"
mkdir -p -- "$(dirname -- "${OUT}")"

work="$(mktemp -d -- "$(dirname -- "${OUT}")/.erofs-medium.XXXXXXXX")"
loop=""
cleanup() {
    set +e
    findmnt -rno TARGET | grep -F "${work}/" | sort -r | while read -r m; do umount -- "$m"; done
    [[ -n "${loop}" ]] && losetup -d "${loop}"
    rm -rf --one-file-system -- "${work}"
}
trap cleanup EXIT

loop="$(losetup --find --show --partscan -- "${RAW}")"
udevadm settle
esp="" root=""
for part in "${loop}"p*; do
    ptype="$(blkid -p -s PART_ENTRY_TYPE -o value -- "${part}" | tr '[:upper:]' '[:lower:]')"
    fstype="$(blkid -p -s TYPE -o value -- "${part}" || true)"
    if [[ "${ptype}" == "${ESP_TYPE}" && "${fstype}" == vfat ]]; then
        [[ -z "${esp}" ]] || die "more than one ESP"
        esp="${part}"
    elif [[ "${fstype}" == ext4 ]]; then
        [[ -z "${root}" ]] || die "more than one ext4 root"
        root="${part}"
    fi
done
[[ -n "${esp}" && -n "${root}" ]] || die "expected a vfat ESP and an ext4 root in ${RAW}"
esp_label="$(blkid -p -s PART_ENTRY_NAME -o value -- "${esp}" || true)"
old_root_uuid="$(blkid -p -s UUID -o value -- "${root}")"

mkdir -p -- "${work}/root" "${work}/esp-src" "${work}/esp" "${work}/repart.d"
mount -t ext4 -- "${root}" "${work}/root"
mount -t vfat -o ro -- "${esp}" "${work}/esp-src"

echo ">>> Baking /var content"
shared_var="${work}/root/state/os/default/var"
[[ -d "${shared_var}" ]] || die "no composefs shared /var at state/os/default/var"
if [[ "${VAR_TREE}" != - ]]; then
    # cp -a keeps hard links within one invocation: flatpak's repo/objects
    # and the deployed files are the same inodes.
    cp -a -- "${VAR_TREE}/." "${shared_var}/"
fi
rm -rf -- "${work}/root/lost+found"

echo ">>> Live entry: EROFS root, optional composefs digest"
cp -a -- "${work}/esp-src/." "${work}/esp/"
umount -- "${work}/esp-src"
live="${work}/esp/loader/entries/dakota-live.conf"
[[ -f "${live}" ]] || die "no live entry on the medium ESP"
uuid="$(cat /proc/sys/kernel/random/uuid)"
python3 - "${live}" "${old_root_uuid}" "${uuid}" <<'PY'
import sys
path, old, new = sys.argv[1:]
lines = open(path).read().splitlines()
out = []
for line in lines:
    if line.split()[:1] == ["options"]:
        args = []
        for arg in line.split()[1:]:
            if arg == f"root=UUID={old}":
                arg = f"root=UUID={new}"
            elif arg.startswith(("rootfstype=", "rootflags=")):
                continue
            elif arg.startswith("composefs.digest=") and not arg.startswith("composefs.digest=?"):
                arg = "composefs.digest=?" + arg.split("=", 1)[1]
            elif arg.startswith("composefs=") and not arg.startswith("composefs=?"):
                arg = "composefs=?" + arg.split("=", 1)[1]
            args.append(arg)
        if f"root=UUID={new}" not in args:
            sys.exit(f"live entry has no root=UUID={old}")
        if not any(a.startswith(("composefs=?", "composefs.digest=?")) for a in args):
            sys.exit("live entry names no composefs digest")
        line = "options " + " ".join(args + ["rootfstype=erofs"])
    out.append(line)
open(path, "w").write("\n".join(out) + "\n")
PY
cat -- "${live}"

echo ">>> Packing the root as EROFS"
erofs_start=$(date +%s)
if [[ -n "${MKFS_EROFS:-}" ]]; then
    "${MKFS_EROFS}" "${EROFS_OPTIONS[@]}" -U "${uuid}" -T "${EPOCH}" "${work}/root.erofs" "${work}/root"
else
    podman run --rm --network=host -v "${work}:/work" "${FEDORA_IMAGE}" bash -c \
        "dnf -q -y install erofs-utils >/dev/null && mkfs.erofs ${EROFS_OPTIONS[*]} -U ${uuid} -T ${EPOCH} /work/root.erofs /work/root"
fi
echo "EROFS: $(( $(stat -c %s "${work}/root.erofs") / 1048576 )) MiB in $(( $(date +%s) - erofs_start )) s"
umount -- "${work}/root"
losetup -d "${loop}"
loop=""

# The medium's ESP holds only its files (bootc gives an install 2 GiB, which
# an uncompressed ISO would carry as zeros): the content plus a tenth and
# 32 MiB for vfat's own structures, in whole MiB. The installed ESP is sized
# separately (dakota-live-definitions.py INSTALLED_ESP_BYTES).
esp_kib="$(du -sk --apparent-size -- "${work}/esp" | cut -f1)"
esp_bytes=$(( (esp_kib * 11 / 10 / 1024 + 32) * 1024 * 1024 ))
echo "ESP: ${esp_kib} KiB of files, partition $(( esp_bytes / 1048576 )) MiB"

echo ">>> Laying out the hybrid medium"
cat >"${work}/repart.d/10-esp.conf" <<EOF
[Partition]
Type=esp
Label=${esp_label:-ESP}
Format=vfat
CopyFiles=/work/esp:/
SizeMinBytes=${esp_bytes}
SizeMaxBytes=${esp_bytes}
EOF
cat >"${work}/repart.d/20-root.conf" <<EOF
[Partition]
Type=root
Label=dakota-live
CopyBlocks=/work/root.erofs
EOF
# --empty=create makes the file; outside a booted system repart logs only
# with SYSTEMD_LOG_TARGET=console. --offline=no: the vfat is filled through a
# loop mount, as the image has no mtools for an offline copy.
podman run --rm --privileged --network=none -v /dev:/dev -v "${work}:/work" \
    -e "SOURCE_DATE_EPOCH=${EPOCH}" -e SYSTEMD_LOG_TARGET=console \
    --entrypoint /usr/bin/systemd-repart "${IMAGE}" \
    --empty=create --size=auto --dry-run=no --offline=no \
    --definitions=/work/repart.d --el-torito=yes --el-torito-volume=DAKOTA_LIVE \
    --json=pretty /work/medium.iso >"${work}/repart.json"
mv -T -- "${work}/medium.iso" "${OUT}"
ls -l -- "${OUT}"
