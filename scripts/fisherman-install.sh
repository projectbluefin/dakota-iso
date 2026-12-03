#!/usr/bin/bash
# fisherman-install.sh — run fisherman with composefs hostname-write workaround.
#
# fisherman exits non-zero on composefs sysroots when writing hostname because
# it calls `ostree admin --print-current-dir` (against the running system, not the
# target) AFTER unmounting the target disk.  On a composefs/bootc deployment that
# uses ostree/bootc/ instead of ostree/deploy/default/, the command returns exit 1.
# The OS install itself is complete; only this post-unmount hostname step fails.
#
# This wrapper detects that specific failure, re-mounts the installed root
# (unlocking LUKS first when needed), locates /etc in the deployment directory
# tree, and writes the hostname directly.
#
# Upstream bug: https://github.com/tuna-os/fisherman/issues
#
# Usage: fisherman-install.sh <recipe.json> [--enable-debug-ssh]
#   recipe.json must contain a "hostname" key (and "encryption.passphrase" for
#   LUKS installs) whose values are used when patching on failure.
#
#   --enable-debug-ssh mounts the freshly-installed deployment and drops a
#   root:root / sshd-enable override directly onto disk (mirroring the live
#   ISO's DEBUG=1 convention in live/src/configure-live.sh) so a developer can
#   SSH into the *installed* system after its first boot. Local debugging
#   only (E2E_DEBUG_SSH=1): the E2E post-boot assertions (projectbluefin/dakota#651)
#   reach the installed system over AF_VSOCK with a per-run key instead
#   (scripts/guest-vsock.sh, #380), so CI tests the disk as users get it.
#   Never part of the shipped image.

set -euo pipefail

RECIPE="${1:-/tmp/plain-recipe.json}"
FISHERMAN_BIN="${FISHERMAN_BIN:-/usr/local/bin/fisherman}"
ENABLE_DEBUG_SSH=0
[[ "${2:-}" == "--enable-debug-ssh" ]] && ENABLE_DEBUG_SSH=1

# Keep per-run logs and temporary mountpoints under TMPDIR (default /tmp) in a
# private directory so concurrent runs and unit tests never collide on fixed
# /tmp paths or fail when another user owns /tmp/fish.log (#446).
TMP_BASE="${TMPDIR:-/tmp}"
TMP_BASE="${TMP_BASE%/}"
LOG_DIR=$(mktemp -d "${TMP_BASE}/fisherman-install-XXXXXX")
trap 'rm -rf "$LOG_DIR"' EXIT
FISH_LOG="$LOG_DIR/fish.log"
CRYPTSETUP_ERR_LOG="$LOG_DIR/cryptsetup-err.log"

# When fisherman exits "No space left on device", print which RAM-backed live
# mount filled before the script exits. Defined once and called on every
# ENOSPC failure path so the retry and the non-retry exit both report it.
report_enospc() {
    # ENOSPC names no filesystem, and the RAM-backed live mounts (/run,
    # /tmp, /var/tmp, the overlay root) share one memory budget (#322).
    # Report what each one holds so the CI log shows which one filled.
    if grep -qi "no space left on device" "$FISH_LOG"; then
        echo "==> ENOSPC: filesystem usage at failure"
        df -h 2>&1 || true
        # One du per mount: du counts each inode once across all of its
        # arguments, and "/" is the overlay over the multi-GB read-only
        # squashfs, so measuring "/" first hid what filled /run (#323).
        # The overlay's writable upper layer lives under /run, so this
        # also shows what was written to the live root.
        for mnt in /run /tmp /var/tmp /dev/shm; do
            echo "==> ENOSPC: largest entries under $mnt"
            du -xah --max-depth=4 "$mnt" 2>/dev/null |
                sort -rh | head -15 || true
        done
    fi
}

FISH_RC=1
for attempt in 1 2 3; do
    "$FISHERMAN_BIN" "$RECIPE" >"$FISH_LOG" 2>&1 && {
        FISH_RC=0
        break
    }
    FISH_RC=$?
    if ! grep -Eiq "device or resource busy|re-reading the partition table|partition table.*busy" "$FISH_LOG" ||
       [[ "$attempt" -eq 3 ]]; then
        break
    fi
    echo "==> transient partition-table contention — settling udev before retry $((attempt + 1))/3"
    udevadm settle 2>/dev/null || true
    sleep 10
done
cat "$FISH_LOG"

PATCH_HOSTNAME=0

if [[ $FISH_RC -ne 0 ]]; then
    # Non-zero exit — check whether only the hostname write failed.
    # Match two patterns:
    # 1. Old fisherman: exits via ostree admin --print-current-dir on composefs sysroots
    # 2. New fisherman: exits with "reading composefs deploy base" when state/deploy not found
    if grep -q "writing hostname" "$FISH_LOG" && \
       { grep -q "ostree admin --print-current-dir" "$FISH_LOG" || \
         grep -q "composefs deploy\|state/deploy\|no such file or directory" "$FISH_LOG"; }; then
        echo "==> fisherman hostname write failed (composefs/ostree compat bug) — patching manually"
        PATCH_HOSTNAME=1
    elif grep -q "Device or resource busy" \
          < <(grep -A5 "Re-reading the partition table failed" "$FISH_LOG"); then
        echo "==> partition table still busy — waiting for udev and retrying fisherman"
        sync
        udevadm settle
        sleep 3
        FISH_RC=0
        "$FISHERMAN_BIN" "$RECIPE" >"$FISH_LOG" 2>&1 || FISH_RC=$?
        cat "$FISH_LOG"
        if [[ $FISH_RC -ne 0 ]]; then
            echo "==> fisherman retry failed (rc=$FISH_RC) — propagating"
            report_enospc
            exit "$FISH_RC"
        fi
    else
        echo "==> fisherman failed for a non-hostname reason (rc=$FISH_RC) — propagating"
        report_enospc
        exit "$FISH_RC"
    fi
else
    echo "==> fisherman succeeded — applying post-install overrides directly"
fi

# Detect whether this is a LUKS install (crypto_LUKS partition on /dev/vda)
# or a plain btrfs install.
# Use -r (raw) to suppress lsblk tree characters (├─/└─) in the NAME field.
LUKS_DEV=$(lsblk -nrpo NAME,FSTYPE /dev/vda \
           | awk '$2=="crypto_LUKS"{print $1;exit}')
ROOT_DEV=$(lsblk -nrpo NAME,FSTYPE /dev/vda \
           | awk '$2=="btrfs"||$2=="xfs"{print $1;exit}')

MNT=$(mktemp -d "${TMP_BASE}/post-install-fix-XXXX")
MAPPER="post-install-fix-$$"
MOUNTED=0

# fisherman unlocks the target as "fisherman-root" and closes it on teardown,
# but that close can lose a race ("Device fisherman-root is still in use").
# The partition then stays held and our own luksOpen fails with "Cannot use
# device ... which is in use", skipping every patch below (#314).  Close the
# leftover mapping first, settling udev between attempts; if it stays busy,
# mount through it instead of opening the partition a second time.
FISHERMAN_MAPPER="fisherman-root"
LUKS_CLOSE_ATTEMPTS="${LUKS_CLOSE_ATTEMPTS:-5}"

if [[ -n "$LUKS_DEV" ]]; then
    # LUKS install: extract passphrase from recipe JSON and unlock the container.
    PASSPHRASE=$(python3 -c "
import json, sys
d = json.load(open(sys.argv[1]))
print(d.get('encryption', {}).get('passphrase', ''))
" "$RECIPE" 2>/dev/null || echo "")
    if [[ -n "$PASSPHRASE" ]] && cryptsetup status "$FISHERMAN_MAPPER" >/dev/null 2>&1; then
        echo "==> fisherman left /dev/mapper/$FISHERMAN_MAPPER mapped — closing it before unlocking $LUKS_DEV"
        for attempt in $(seq 1 "$LUKS_CLOSE_ATTEMPTS"); do
            udevadm settle 2>/dev/null || true
            if cryptsetup close "$FISHERMAN_MAPPER"; then
                echo "==> closed leftover $FISHERMAN_MAPPER (attempt $attempt/$LUKS_CLOSE_ATTEMPTS)"
                break
            fi
            sleep 2
        done
        if cryptsetup status "$FISHERMAN_MAPPER" >/dev/null 2>&1; then
            echo "==> $FISHERMAN_MAPPER still in use after $LUKS_CLOSE_ATTEMPTS close attempts — reusing that mapping"
            MAPPER="$FISHERMAN_MAPPER"
        fi
    fi
    if [[ -z "$PASSPHRASE" ]]; then
        echo "ERROR: could not extract LUKS passphrase from recipe — post-install patch not applied"
    elif [[ "$MAPPER" == "$FISHERMAN_MAPPER" ]] ||
         printf '%s' "$PASSPHRASE" | cryptsetup luksOpen --key-file=- --batch-mode "$LUKS_DEV" "$MAPPER" 2>"$CRYPTSETUP_ERR_LOG"; then
        if mount "/dev/mapper/$MAPPER" "$MNT"; then
            MOUNTED=1
        else
            echo "ERROR: mount /dev/mapper/$MAPPER failed — post-install patch not applied"
            cat "$CRYPTSETUP_ERR_LOG" 2>/dev/null || true
            cryptsetup luksClose "$MAPPER" || true
        fi
    else
        echo "ERROR: cryptsetup luksOpen $LUKS_DEV failed — post-install patch not applied"
        cat "$CRYPTSETUP_ERR_LOG" 2>/dev/null || true
    fi
elif [[ -n "$ROOT_DEV" ]]; then
    # Plain btrfs/xfs install: mount directly. No subvol=@ since we no longer
    # use btrfs subvolumes — the OS is at the btrfs root.
    if mount "$ROOT_DEV" "$MNT"; then
        MOUNTED=1
    else
        echo "ERROR: mount $ROOT_DEV failed — post-install patch not applied"
    fi
else
    echo "ERROR: no btrfs, xfs, or crypto_LUKS partition found on /dev/vda — post-install patch not applied"
fi

if [[ $MOUNTED -eq 1 ]]; then
    # Locate /etc in the deployment.
    #   composefs-native layout: state/deploy/<composefs-hash>/etc
    #     (bind-mounted at /etc on boot — the same path fisherman's
    #     DefaultComposeFsDeployEtcDir writes the hostname to).  Checked first:
    #     composefs-native installs also create an ostree/ directory.
    #   composefs/bootc layout:  ostree/bootc/deploy/<stateroot>/<checksum>/etc
    #   classic ostree layout:   ostree/deploy/<stateroot>/deploy/<checksum>/etc
    DEPLOY_ETC=""
    echo "==> deployment etc candidates under $MNT/state/deploy:"
    find "$MNT/state/deploy" -mindepth 2 -maxdepth 2 -name etc 2>/dev/null | sort || true
    DEPLOY_ETC=$(find "$MNT/state/deploy" -mindepth 2 -maxdepth 2 -name etc -type d 2>/dev/null | sort | head -1) \
        || true
    echo "==> selected DEPLOY_ETC=$DEPLOY_ETC"
    if [[ -z "$DEPLOY_ETC" ]]; then
        DEPLOY_ETC=$(find "$MNT/ostree/bootc/deploy" -maxdepth 3 -name etc -type d 2>/dev/null | head -1) \
            || true
    fi
    if [[ -z "$DEPLOY_ETC" ]]; then
        DEPLOY_ETC=$(find "$MNT/ostree/deploy" -maxdepth 4 -name etc -type d 2>/dev/null | head -1) \
            || true
    fi

    if [[ -n "$DEPLOY_ETC" ]]; then
        # 1. Patch hostname if needed.
        if [[ $PATCH_HOSTNAME -eq 1 ]]; then
            # Extract hostname from the recipe JSON.
            HOSTNAME=$(grep -o '"hostname"[[:space:]]*:[[:space:]]*"[^"]*"' "$RECIPE" \
                       | grep -o '"[^"]*"$' | tr -d '"' || echo "dakota")
            echo "$HOSTNAME" > "$DEPLOY_ETC/hostname"
            echo "==> hostname '$HOSTNAME' written to $DEPLOY_ETC/hostname"
        fi

        # 2. Write systemd override to break the rechunker ordering cycle deadlock.
        # This occurs on some Universal Blue base images (LTS/stable).
        echo "==> Writing systemd override to break rechunker-group-fix.service ordering cycle"
        mkdir -p "$DEPLOY_ETC/systemd/system/rechunker-group-fix.service.d"
        cat <<EOF > "$DEPLOY_ETC/systemd/system/rechunker-group-fix.service.d/override.conf"
[Unit]
DefaultDependencies=no
EOF
        echo "==> systemd override written successfully to $DEPLOY_ETC/systemd/system/rechunker-group-fix.service.d/override.conf"

        # 3. Enable debug SSH on the installed system (local debugging, opt-in).
        # Mirrors live/src/configure-live.sh's DEBUG=1 convention: known
        # root:root password + PermitRootLogin/PasswordAuthentication yes +
        # a system-preset plus a multi-user.target.wants symlink forcing sshd
        # on (presets are only applied by PID1 on first boot, so the symlink
        # is what guarantees sshd starts if /etc/machine-id is already
        # populated).  This lets a developer SSH into the *installed and
        # booted* system over TCP. The E2E post-boot assertions do not need
        # it: they use AF_VSOCK with a per-run key (scripts/guest-vsock.sh).
        if [[ "$ENABLE_DEBUG_SSH" -eq 1 ]]; then
            echo "==> Enabling debug SSH on installed system (local debugging)"
            ROOT_HASH=$(openssl passwd -6 root 2>/dev/null || echo "")
            if [[ -n "$ROOT_HASH" && -f "$DEPLOY_ETC/shadow" ]]; then
                echo "==> shadow root field before patch: $(grep -o '^root:[^:]*:' "$DEPLOY_ETC/shadow" | head -1)"
                sed -i "s|^root:[^:]*:|root:${ROOT_HASH}:|" "$DEPLOY_ETC/shadow"
                # A missing root: line would make sed a silent no-op and waste
                # 5 minutes on unreachable SSH — fail fast instead.
                if grep -qF "root:${ROOT_HASH}:" "$DEPLOY_ETC/shadow"; then
                    echo "==> root password set on installed system (shadow patched)"
                else
                    echo "ERROR: root password replacement did not land in $DEPLOY_ETC/shadow — debug SSH would be unreachable"
                    exit 1
                fi
            else
                echo "ERROR: could not set root password (openssl missing or no $DEPLOY_ETC/shadow) — debug SSH would be unreachable"
                exit 1
            fi
            # Compare the patched entry with the booted system without logging
            # password hashes. This diagnostic is confined to debug installs.
            mkdir -p "$DEPLOY_ETC/e2e-debug" "$DEPLOY_ETC/systemd/system/multi-user.target.wants"
            grep '^root:' "$DEPLOY_ETC/shadow" | sha256sum | cut -d ' ' -f1 > "$DEPLOY_ETC/e2e-debug/root-shadow.sha256"
            cat > "$DEPLOY_ETC/e2e-debug/check-root-shadow.sh" <<'DIAGEOF'
#!/bin/sh
shadow="${1:-/etc/shadow}"
expected="${2:-/etc/e2e-debug/root-shadow.sha256}"
actual=$(grep '^root:' "$shadow" | sha256sum | cut -d ' ' -f1)
if [ "$actual" = "$(cat "$expected")" ]; then
    echo "E2E root shadow entry unchanged since install"
else
    echo "E2E root shadow entry changed since install"
fi
DIAGEOF
            cat > "$DEPLOY_ETC/systemd/system/e2e-root-shadow-diagnostic.service" <<'UNITEOF'
[Unit]
Description=Compare E2E root shadow entry after boot
After=sshd.service

[Service]
Type=oneshot
ExecStart=/bin/sh /etc/e2e-debug/check-root-shadow.sh
StandardOutput=journal+console
StandardError=journal+console

[Install]
WantedBy=multi-user.target
UNITEOF
            ln -sf ../e2e-root-shadow-diagnostic.service \
                "$DEPLOY_ETC/systemd/system/multi-user.target.wants/e2e-root-shadow-diagnostic.service"
            # sshd keeps the FIRST value per keyword and reads sshd_config.d
            # drop-ins in name order, so use 00- to sort before any image
            # drop-in (e.g. 50-*.conf with PasswordAuthentication no), and
            # append to an existing sshd_config too — mirrors live/src/configure-live.sh.
            mkdir -p "$DEPLOY_ETC/ssh/sshd_config.d"
            if [[ -f "$DEPLOY_ETC/ssh/sshd_config" ]]; then
                cat <<'SSHEOF' >> "$DEPLOY_ETC/ssh/sshd_config"
PermitEmptyPasswords no
PasswordAuthentication yes
PermitRootLogin yes
SSHEOF
            fi
            cat <<'SSHEOF' > "$DEPLOY_ETC/ssh/sshd_config.d/00-e2e-debug.conf"
PermitEmptyPasswords no
PasswordAuthentication yes
PermitRootLogin yes
SSHEOF
            # Debian-based images ship ssh.service (sshd.service is only an
            # alias); pick whichever unit the deployment actually has.
            SSH_UNIT="sshd.service"
            DEPLOY_ROOT="$(dirname "$DEPLOY_ETC")"
            [[ ! -f "$DEPLOY_ROOT/usr/lib/systemd/system/sshd.service" && -f "$DEPLOY_ROOT/usr/lib/systemd/system/ssh.service" ]] \
                && SSH_UNIT="ssh.service"
            mkdir -p "$DEPLOY_ETC/systemd/system-preset"
            echo "enable ${SSH_UNIT}" > "$DEPLOY_ETC/systemd/system-preset/90-e2e-debug.preset"
            mkdir -p "$DEPLOY_ETC/systemd/system/multi-user.target.wants"
            ln -sf "/usr/lib/systemd/system/${SSH_UNIT}" \
                "$DEPLOY_ETC/systemd/system/multi-user.target.wants/${SSH_UNIT}"
            mkdir -p "$DEPLOY_ETC/firewalld/zones"
            cat <<'FWEOF' > "$DEPLOY_ETC/firewalld/zones/public.xml"
<?xml version="1.0" encoding="utf-8"?>
<zone>
  <short>Public</short>
  <service name="ssh"/>
</zone>
FWEOF
            echo "==> debug SSH override written (${SSH_UNIT} preset + wants symlink + PermitRootLogin + firewalld ssh zone)"
        fi
    else
        echo "WARNING: deployment etc/ not found under $MNT/state/deploy or $MNT/ostree — post-install patches not applied"
        # Show what the installed filesystem does contain so the next layout
        # change is diagnosable from the CI log alone.
        echo "==> etc/ directories on the installed root (maxdepth 4):"
        find "$MNT" -maxdepth 4 -name etc -type d 2>/dev/null || true
        echo "==> top-level entries on the installed root:"
        ls -la "$MNT" 2>/dev/null || true
    fi

    # Flush the patches before the harness powers the live VM off (#317).
    # fisherman lazily unmounts (umount -Rl) its own mount of the same
    # partition, so on a plain install that filesystem can still be alive and
    # our umount below does not write it back. Without this, files written
    # above (shadow, sshd drop-in, firewalld zone) can boot empty.
    sync
    umount -R "$MNT" || true
    if [[ -n "$LUKS_DEV" ]]; then
        cryptsetup luksClose "$MAPPER" || true
    fi
fi

rmdir "$MNT" || true
if [[ $MOUNTED -ne 1 ]]; then
    # Carrying on would only fail minutes later at the post-boot SSH gate with
    # a misleading "unreachable" error; fail here with the real cause above.
    echo "ERROR: installed root could not be opened — failing the install step"
    exit 1
fi
echo "==> post-install patch complete"
