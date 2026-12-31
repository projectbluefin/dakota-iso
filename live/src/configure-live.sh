#!/usr/bin/bash
# Live-environment setup for the Dakota ISO installer image.
#
# Runs inside the final Dakota container stage with:
#   --cap-add sys_admin --security-opt label=disable
#
# At this point the initramfs has already been replaced (by the Debian
# initramfs-builder stage) with a dmsquash-live capable one.  This script
# handles the runtime live-environment: user, GDM autologin, installer
# configuration + autostart, and Flatpak pre-installation.
#
# TARGET (set via ARG/ENV in the Containerfile) selects which Dakota variant
# is being built: "dakota" (stock) or "dakota-nvidia".  It controls the
# imgref (day-2 updates) and local_imgref (bound offline payload identity)
# written into the live recipe.

set -exo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Unified storage is not supported by the read-only live image and can
# repeatedly restart while blocking the graphical target during E2E boots.
# This mask is unconditional because it applies to every live ISO: the unit
# can never succeed on live media, and the mask lives only in the live root,
# so systems installed from this ISO keep bootc-unified-storage enabled.
mkdir -p /etc/systemd/system
ln -sfn /dev/null /etc/systemd/system/bootc-unified-storage.service

# brew-setup.service unpacks ~400-500 MiB of Homebrew into /var/home/linuxbrew
# on first boot. In the live session /var is the RAM-backed overlay upper
# layer, so on a 4 GiB VM that alone fills most of the 40%-of-RAM /run tmpfs
# and the offline install then fails with ENOSPC (#322, #323). Nothing in the
# installer needs brew; installed systems keep it enabled because the mask
# lives only in the live root.
ln -sfn /dev/null /etc/systemd/system/brew-setup.service

cleanup_liveuser_home_bind() {
    if [[ "${LIVEUSER_HOME_BIND_ACTIVE:-0}" == "1" ]]; then
        # Only attempt to umount if /home is a mountpoint to avoid unmounting a
        # real directory or following symlinks when /home -> /var/home.
        if command -v mountpoint >/dev/null 2>&1; then
            if mountpoint -q /home; then
                umount /home || true
            fi
        else
            if grep -qs ' /home ' /proc/mounts; then
                umount /home || true
            fi
        fi
        LIVEUSER_HOME_BIND_ACTIVE=0
    fi
}

# ── VERSION_ID ────────────────────────────────────────────────────────────────
# GNOME OS omits VERSION_ID from os-release; image-builder and bootc tooling
# require it.  Replace if present, append if missing.
if grep -q '^VERSION_ID=' /usr/lib/os-release 2>/dev/null; then
    sed -i 's/^VERSION_ID=.*/VERSION_ID=latest/' /usr/lib/os-release
else
    echo 'VERSION_ID=latest' >> /usr/lib/os-release
fi

# ── Live user ─────────────────────────────────────────────────────────────────
# GNOME OS binds /home to /var/home at runtime. Mirror that layout while
# creating the live user so its home stays visible after first boot.
mkdir -p /var/home
# Create /home if it doesn't exist, but don't follow or overwrite an existing
# symlink (e.g. /home -> /var/home on some hosts). If /home is a symlink to
# /var/home we must not bind-mount onto the same target.
if [[ ! -e /home ]]; then
    mkdir -p /home
fi

LIVEUSER_HOME_BIND_ACTIVE=0
trap cleanup_liveuser_home_bind EXIT
# Only bind-mount if /home is not already the same path as /var/home and it's
# not already a mountpoint. Use readlink -f to compare canonical paths.
if [ "$(readlink -f /home)" != "$(readlink -f /var/home)" ]; then
    if command -v mountpoint >/dev/null 2>&1; then
        if ! mountpoint -q /home; then
            mount --bind /var/home /home
            LIVEUSER_HOME_BIND_ACTIVE=1
        fi
    else
        if ! grep -qs ' /home ' /proc/mounts; then
            mount --bind /var/home /home
            LIVEUSER_HOME_BIND_ACTIVE=1
        fi
    fi
fi

# GNOME OS has no livesys-scripts; create a passwordless live user manually.
useradd --create-home --uid 1000 --user-group \
    --comment "Live User" liveuser || true
passwd --delete liveuser
# liveuser has no password by design. Dakota's PAM accepts an empty password
# only while a password change is enforced (pam_unix nullresetok), so allow it
# again on the live image only, or logging back in after a logout fails.
# Installed systems come from the payload image and keep the stricter setting.
# Only touches files that use nullresetok (authselect symlinks elsewhere stay).
for pam_file in /etc/pam.d/system-auth /etc/pam.d/password-auth; do
    if grep -Eq '^auth[[:space:]]+sufficient[[:space:]]+pam_unix\.so.*[[:space:]]nullresetok([[:space:]]|$)' "$pam_file" 2>/dev/null; then
        sed -i --follow-symlinks -E '/^auth[[:space:]]+sufficient[[:space:]]+pam_unix\.so/ s/(^|[[:space:]])nullresetok($|[[:space:]])/\1nullok\2/' "$pam_file"
    fi
done

# Debug builds only: enable SSH so the live session is reachable for testing.
# Never enabled in production ISOs.
if [[ "${DEBUG:-0}" == "1" ]]; then
    echo "liveuser:live" | chpasswd
    # livesys-scripts (shipped in Bluefin bases, absent in GNOME OS) runs
    # `passwd -d liveuser`/`passwd -d root` at every boot, wiping the debug
    # passwords set here at build time. Re-assert them at boot, after livesys
    # has run, so the debug logins work on those variants.
    cat > /usr/lib/systemd/system/live-debug-passwords.service << 'PWUNIT'
[Unit]
Description=Re-assert live debug passwords (livesys wipes them at boot)
After=livesys.service livesys-late.service

[Service]
Type=oneshot
ExecStart=/usr/bin/bash -c "echo 'liveuser:live' | /usr/sbin/chpasswd; passwd --unlock root 2>/dev/null || true; echo 'root:root' | /usr/sbin/chpasswd"

[Install]
WantedBy=multi-user.target
PWUNIT
    mkdir -p /etc/systemd/system/multi-user.target.wants
    ln -sf /usr/lib/systemd/system/live-debug-passwords.service \
        /etc/systemd/system/multi-user.target.wants/live-debug-passwords.service
    # The preset policy on these bases disables units it does not list, and
    # `systemctl preset-all` at first boot would drop the wants symlink above.
    # A preset file in /etc/systemd/system-preset/ takes priority over
    # /usr/lib and forces the unit on. The sshd block below appends to this
    # same file, so create it here and append there.
    mkdir -p /etc/systemd/system-preset
    echo "enable live-debug-passwords.service" \
        > /etc/systemd/system-preset/90-live-debug.preset

    # Enable root login with a known password so hotfixes can be applied
    # directly via `ssh root@<ip>` or `su -` without going through sudo.
    passwd --unlock root
    echo "root:root" | chpasswd

    # Grant passwordless sudo via sudoers drop-in (usermod -aG wheel doesn't
    # persist reliably through the squashfs overlay at runtime).

    # Enable sshd: the Dakota/Bluefin preset marks sshd disabled, so a plain
    # wants symlink gets overridden at first boot.  A preset file in
    # /etc/systemd/system-preset/ takes priority over /usr/lib and forces it on.
    # Debian-based images ship the unit as ssh.service (sshd.service is only
    # an alias), so pick whichever unit file actually exists.
    SSH_UNIT="sshd.service"
    [[ ! -f /usr/lib/systemd/system/sshd.service && -f /usr/lib/systemd/system/ssh.service ]] && SSH_UNIT="ssh.service"
    mkdir -p /etc/systemd/system-preset
    echo "enable ${SSH_UNIT}" >> /etc/systemd/system-preset/90-live-debug.preset
    mkdir -p /etc/systemd/system/multi-user.target.wants
    ln -sf "/usr/lib/systemd/system/${SSH_UNIT}" \
        "/etc/systemd/system/multi-user.target.wants/${SSH_UNIT}"

    mkdir -p /etc/ssh /etc/ssh/sshd_config.d
    cat >> /etc/ssh/sshd_config << 'SSHEOF'
PermitEmptyPasswords no
PasswordAuthentication yes
PermitRootLogin yes
SSHEOF
    cat > /etc/ssh/sshd_config.d/00-live-debug.conf << 'SSHEOF'
PermitEmptyPasswords no
PasswordAuthentication yes
PermitRootLogin yes
SSHEOF

    # Open SSH through firewalld so port 22 is reachable from the host
    mkdir -p /etc/firewalld/zones
    cat > /etc/firewalld/zones/public.xml << 'FWEOF'
<?xml version="1.0" encoding="utf-8"?>
<zone>
  <short>Public</short>
  <service name="ssh"/>
  <service name="mdns"/>
  <service name="dhcpv6-client"/>
</zone>
FWEOF

    # Print SSH connection info to the serial console once the network is up.
    # This makes it trivial to find the guest IP from `virsh console` or raw
    # QEMU serial output without manual guesswork.
    cat > /usr/lib/systemd/system/debug-ssh-banner.service << 'BANNEREOF'
[Unit]
Description=Print SSH connection info to serial console
After=sshd.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/bin/bash -c '\
  IP=$(hostname -I | awk "{print \\$1}"); \
  echo ""; \
  echo "========================================"; \
  echo " DEBUG SSH READY"; \
  echo " ssh liveuser@${IP:-<no-ip>}  (password: live)"; \
  echo " ssh root@${IP:-<no-ip>}      (password: root)"; \
  echo "========================================"; \
  echo ""'
StandardOutput=journal+console

[Install]
WantedBy=multi-user.target
BANNEREOF
    systemctl enable debug-ssh-banner.service
fi

# Give liveuser passwordless sudo so the live session is fully manageable
# (polkit rules alone aren't enough — some tools like virsh and manual patches
# require a real sudo session).
echo 'liveuser ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/liveuser
chmod 0440 /etc/sudoers.d/liveuser

# Skip gnome-initial-setup in the live session so GNOME Shell starts directly
mkdir -p /home/liveuser/.config
touch /home/liveuser/.config/gnome-initial-setup-done
chown -R liveuser:liveuser /home/liveuser/.config
if command -v restorecon >/dev/null 2>&1; then
    # If restorecon is available, run it to ensure SELinux contexts inside the
    # image are correct. Do not gate on selinuxenabled — image builds may run on
    # non-SELinux hosts but still need files inside the image relabelled.
    restorecon -RF /var/home/liveuser || true
fi
cleanup_liveuser_home_bind
trap - EXIT

# Remove gnome-tour desktop file so GNOME Shell can never launch it on the
# live ISO regardless of dconf state.  This is belt-and-suspenders alongside
# the welcome-dialog-last-shown-version=999 key below.
rm -f /usr/share/applications/org.gnome.Tour.desktop

TARGET="${TARGET:-dakota-nvidia}"

# Derive variant name by stripping the -nvidia/-nvidia-open suffix
VARIANT=$(echo "$TARGET" | sed 's/-nvidia-open$//;s/-nvidia$//')
# Name shown to the user in the live session ("Dakota", "Utah"). Not the
# recipe's distro_name, which is "Bluefin" for Dakota.
VARIANT_NAME="${VARIANT^}"

# App ID differs between stable and dev channel builds.  Define early so it
# can be used in the desktop override and autostart sections below.
INSTALLER_APP_ID="org.bootcinstaller.Installer"
[[ "${INSTALLER_CHANNEL:-stable}" == "dev" ]] && INSTALLER_APP_ID="org.bootcinstaller.Installer.Devel"

# Override the installer flatpak's desktop entry so it appears as
# "<variant> Installer" with the dakota icon instead of "bootc Installer".
# /usr/share/applications/ takes precedence over flatpak exports in XDG_DATA_DIRS.
# Use /usr/share instead of /usr/local to avoid issues with /usr/local being a
# dangling symlink on Fedora Silverblue-based images (e.g. bluefin) where
# /usr/local -> /var/usrlocal and /var/usrlocal doesn't exist at build time.
mkdir -p /usr/share/applications
INSTALLER_DESKTOP_ID="${INSTALLER_APP_ID}.desktop"
INSTALLER_ATSPI_ARGS=()
if [[ "${DEBUG:-0}" == "1" ]]; then
    INSTALLER_ATSPI_ARGS=(--env=GTK_MODULES=atk-bridge)
fi
cat > "/usr/share/applications/${INSTALLER_DESKTOP_ID}" << DESKTOPEOF
[Desktop Entry]
Name=${VARIANT_NAME} Installer
Exec=/usr/bin/flatpak run ${INSTALLER_ATSPI_ARGS[*]} --branch=master --arch=x86_64 --command=bootc-installer ${INSTALLER_APP_ID}
Icon=dakota
Terminal=false
Type=Application
Categories=GTK;System;Settings;
StartupNotify=true
X-Flatpak=${INSTALLER_APP_ID}
DESKTOPEOF

# Suppress the GNOME Tour / "Welcome to Bluefin" dialog on first login.
# GNOME Shell shows it whenever welcome-dialog-last-shown-version < current
# shell version.  Setting it to 999 via a system dconf policy ensures it is
# never shown in the live session for any user.
#
# The base image profile already references system-db:distro; write our
# overrides into distro.d/ so the existing profile picks them up without
# modification (replacing the profile would lose Bluefin's own settings).
mkdir -p /etc/dconf/db/distro.d /etc/dconf/db/distro.d/locks
cat > /etc/dconf/db/distro.d/50-live-iso << 'DCONFEOF'
[org/gnome/shell]
welcome-dialog-last-shown-version='999'
favorite-apps=['dakota-installer.desktop', 'org.mozilla.firefox.desktop', 'org.gnome.Nautilus.desktop', 'org.gnome.Console.desktop']

[org/gnome/desktop/screensaver]
lock-enabled=false
idle-activation-enabled=false

[org/gnome/desktop/session]
idle-delay=uint32 0

[org/gnome/settings-daemon/plugins/power]
sleep-inactive-ac-type='nothing'
sleep-inactive-battery-type='nothing'
sleep-inactive-ac-timeout=0
sleep-inactive-battery-timeout=0
power-button-action='nothing'
DCONFEOF

cat > /etc/dconf/db/distro.d/locks/50-live-iso << 'LOCKSEOF'
/org/gnome/desktop/screensaver/lock-enabled
/org/gnome/desktop/screensaver/idle-activation-enabled
/org/gnome/desktop/session/idle-delay
/org/gnome/shell/favorite-apps
/org/gnome/settings-daemon/plugins/power/sleep-inactive-ac-type
/org/gnome/settings-daemon/plugins/power/sleep-inactive-battery-type
/org/gnome/settings-daemon/plugins/power/sleep-inactive-ac-timeout
/org/gnome/settings-daemon/plugins/power/sleep-inactive-battery-timeout
LOCKSEOF

if [[ "${DEBUG:-0}" == "1" ]]; then
    cat >> /etc/dconf/db/distro.d/50-live-iso << 'DCONFEOF'

[org/gnome/desktop/interface]
toolkit-accessibility=true
DCONFEOF

    cat >> /etc/dconf/db/distro.d/locks/50-live-iso << 'LOCKSEOF'
/org/gnome/desktop/interface/toolkit-accessibility
LOCKSEOF
fi

dconf update || echo 'Warning: dconf update failed (will compile on first boot)'

# Mask systemd sleep/suspend targets so the kernel never suspends regardless
# of what any userspace tool requests — belt-and-suspenders for the install.
systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target || true

# ── Disable uupd in the live session ─────────────────────────────────────────
# The live session runs dakota's uupd updater, which has nothing valid to
# update on live media and fails, raising "Some System Updates Failed".  Scope
# it off for live boots only, using the same kernel-command-line marker the ISO
# boots with (rd.live.image), so an installed system still runs uupd normally.
#
# This mirrors projectbluefin/utah, which ships 50-utah-live.conf drop-ins on
# uupd.service and uupd.timer gated on ConditionKernelCommandLine=!utah.live.
for unit in uupd.service uupd.timer; do
    mkdir -p "/usr/lib/systemd/system/${unit}.d"
    cat > "/usr/lib/systemd/system/${unit}.d/50-dakota-live.conf" << 'UUPOF'
[Unit]
ConditionKernelCommandLine=!rd.live.image
UUPOF
done

# ── GDM autologin ─────────────────────────────────────────────────────────────
mkdir -p /etc/gdm
cat > /etc/gdm/custom.conf << 'GDMEOF'
[daemon]
AutomaticLoginEnable=True
AutomaticLogin=liveuser
GDMEOF

# Debian-based images (gdm3) read /etc/gdm3/daemon.conf instead.  Only write
# it when the image does not already configure autologin (some images ship
# their own live-session autologin).
if [[ -d /etc/gdm3 ]] && ! grep -qs '^AutomaticLoginEnable' /etc/gdm3/daemon.conf; then
    cat >> /etc/gdm3/daemon.conf << 'GDMEOF'
[daemon]
AutomaticLoginEnable=True
AutomaticLogin=liveuser
GDMEOF
fi

# ── /var/tmp tmpfs ────────────────────────────────────────────────────────────
# The live overlayfs puts /var on a small RAM overlay.  During install skopeo
# writes intermediate blob temp files to /var/tmp regardless of TMPDIR.  With
# the squashed 9 GB dakota-nvidia image the uncompressed blob exceeds 8 GB, so
# use 80% of total RAM so it scales with the machine (min system requirement
# for the nvidia image is 16 GB, giving ~13 GB here).
# ConditionKernelCommandLine=rd.live.image scopes the unit to live boots so an
# 80%-of-RAM tmpfs on /var/tmp can never activate in a non-live boot of this
# root filesystem.
cat > /usr/lib/systemd/system/var-tmp.mount << 'UNITEOF'
[Unit]
Description=Large tmpfs for /var/tmp in the live environment
ConditionKernelCommandLine=rd.live.image

[Mount]
What=tmpfs
Where=/var/tmp
Type=tmpfs
Options=size=80%,nr_inodes=1m

[Install]
WantedBy=local-fs.target
UNITEOF
systemctl enable var-tmp.mount || true

cat > /usr/lib/systemd/system/run-bootcmedia.mount << 'UNITEOF'
[Unit]
Description=Read-only installer media

[Mount]
What=/run/initramfs/live/LiveOS/squashfs.img
Where=/run/bootcmedia
Type=squashfs
Options=ro,loop
UNITEOF

# Fisherman's bound-store preflight requires the store on a read-only
# filesystem, but the live overlay is always writable. Bind the embedded
# store from the read-only squashfs over the placeholder; lockfiles inside
# the store are symlinks to /run (see payload_export_store), so reads work
# while image bytes stay immutable. Skipped when no store is embedded
# (non-composefs variants) via the path condition.
cat > /usr/lib/systemd/system/var-lib-containers-storage.mount << 'UNITEOF'
[Unit]
Description=Read-only bound offline image store
Requires=run-bootcmedia.mount
After=run-bootcmedia.mount
Before=live-media-setup.service display-manager.service live-ready.service
ConditionPathExists=/run/bootcmedia/var/lib/containers/storage

[Mount]
What=/run/bootcmedia/var/lib/containers/storage
Where=/var/lib/containers/storage
Type=none
Options=bind,ro

[Install]
WantedBy=multi-user.target
UNITEOF
systemctl enable var-lib-containers-storage.mount
# Writable home for the store's redirected lockfiles (see payload_export_store).
mkdir -p /usr/lib/tmpfiles.d
cat > /usr/lib/tmpfiles.d/bootc-media-locks.conf << 'UNITEOF'
d /run/bootc-installer-media-locks 0755 root root -
UNITEOF

# Resolve the GUI's hardware-dependent update target before installation.
install -Dm755 "$SCRIPT_DIR/bind-media-target.py" /usr/libexec/bind-media-target
cat > /usr/lib/systemd/system/live-media-setup.service << 'UNITEOF'
[Unit]
Description=Bind offline media update target
Requires=run-bootcmedia.mount
After=systemd-udev-settle.service run-bootcmedia.mount
Before=display-manager.service live-ready.service

[Service]
Type=oneshot
ExecStart=/usr/libexec/bind-media-target
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
UNITEOF
systemctl enable live-media-setup.service
mkdir -p /etc/systemd/system/display-manager.service.d
cat > /etc/systemd/system/display-manager.service.d/media.conf << 'UNITEOF'
[Unit]
Requires=live-media-setup.service
After=live-media-setup.service
UNITEOF

# ── Live-ready marker service ─────────────────────────────────────────────────
# Prints DAKOTA_LIVE_READY to the serial console after display-manager.service
# starts.  CI boot verification greps for this token in the serial log.
#
# StandardOutput=tty + TTYPath=/dev/ttyS0 ensures the echo goes to the serial
# device directly.  StandardOutput=journal+console routes to /dev/console which
# is NOT the serial device in headless QEMU (-display none, -serial file:...).
#
# WantedBy=multi-user.target (not display-manager.service) ensures reliable
# enablement; After=display-manager.service provides ordering only.
cat > /usr/lib/systemd/system/live-ready.service << 'LREOF'
[Unit]
Description=Live environment ready marker
After=display-manager.service
Requires=display-manager.service
Requires=live-media-setup.service
After=live-media-setup.service

[Service]
Type=oneshot
ExecStart=/bin/echo DAKOTA_LIVE_READY
StandardOutput=tty
TTYPath=/dev/ttyS0

[Install]
WantedBy=multi-user.target
LREOF
# live-ready.service ships in every build, not just DEBUG ones, so its preset
# lives in its own file rather than the DEBUG-only 90-live-debug.preset.  The
# preset policy on these bases disables units it does not list, and
# `systemctl preset-all` at first boot would otherwise drop the enable below.
mkdir -p /etc/systemd/system-preset
printf 'enable live-ready.service\nenable live-media-setup.service\n' > /etc/systemd/system-preset/90-live.preset
systemctl enable live-ready.service || true

# fisherman (tuna-installer backend) creates /var/fisherman-tmp and bind-mounts
# it to /var/tmp.  Pre-create the directory so it exists at boot time.
mkdir -p /var/fisherman-tmp

# ── Dakota icon ───────────────────────────────────────────────────────────────
# Install icon in hicolor theme hierarchy for desktop integration
mkdir -p /usr/share/icons/hicolor/{16x16,24x24,32x32,48x48,64x64,128x128,256x256,512x512}/apps
for size in 16 24 32 48 64 128 256 512; do
  install -Dm644 "$SCRIPT_DIR/icons/hicolor/${size}x${size}/apps/dakota.png" \
    "/usr/share/icons/hicolor/${size}x${size}/apps/dakota.png"
done
# Symlink 512×512 to pixmaps for compatibility
install -Dm644 "$SCRIPT_DIR/icons/hicolor/512x512/apps/dakota.png" /usr/share/pixmaps/dakota.png
gtk-update-icon-cache /usr/share/icons/hicolor/

# ── Installer tour images ─────────────────────────────────────────────────────
# The tuna-installer Flatpak has --filesystem=host so absolute paths are visible.
mkdir -p /usr/share/bootc-installer/images
install -Dm644 "$SCRIPT_DIR/images/dakotaraptor.png" /usr/share/bootc-installer/images/dakotaraptor.png

# ── Installer configuration ───────────────────────────────────────────────────
# The bootc-installer reads both overrides from /etc/bootc-installer/:
#   images.json — the full catalog of installable images (both variants)
#   recipe.json — distro branding, tour slides, install steps, and the
#                 local_imgref for offline installation
#
# TARGET identifies the single OCI layout embedded at ISO assembly time.
# The live environment is always the NVIDIA variant (safe for all hardware).
#
# Per-variant config is read from /tmp/src/<TARGET>/ (bind-mounted from the
# build context at container build time) when present, with sensible defaults
# for dakota.  Each variant directory may contain:
#   base_imgref      — base (non-nvidia) image ref written as imgref
#   nvidia_imgref    — nvidia image ref used as local_imgref offline store
#   bootloader       — "systemd" (default) or "grub"
#   composefs        — "true" (default) or "false"
#   images_json      — variant-specific images.json (optional, overrides live/src/etc/bootc-installer/images.json)
VARIANT_DIR="/tmp/src/${VARIANT}"

# read_variant_config <key> <default> — trimmed contents of
# $VARIANT_DIR/<key>, or <default> when the file is absent or blank.
# Mirrors _vc_read in scripts/variant-config.sh, which cannot be sourced here
# because it is not copied into the live container build context.
read_variant_config() {
    local path="$VARIANT_DIR/$1" default="$2" value
    if [[ -f "$path" ]]; then
        value=$(tr -d '[:space:]' < "$path")
        if [[ -n "$value" ]]; then
            printf '%s' "$value"
            return 0
        fi
    fi
    printf '%s' "$default"
}

# Read per-variant config with defaults
BASE_IMGREF=$(read_variant_config base_imgref "ghcr.io/projectbluefin/dakota:stable")
NVIDIA_IMGREF=$(read_variant_config nvidia_imgref "ghcr.io/projectbluefin/dakota-nvidia:stable")
BOOTLOADER=$(read_variant_config bootloader "systemd")
COMPOSEFS=$(read_variant_config composefs "true")

mkdir -p /etc/bootc-installer
# Use variant-specific images.json if present, otherwise use the shared one.
if [[ -f "$VARIANT_DIR/images.json" ]]; then
    cp "$VARIANT_DIR/images.json" /etc/bootc-installer/images.json
else
    cp "$SCRIPT_DIR/etc/bootc-installer/images.json" /etc/bootc-installer/images.json
fi

# Generate recipe.json with the correct imgref/local_imgref for this variant.
# A variant-specific recipe.json (branding, tour, steps) may be provided in
# the variant directory, mirroring the images.json override above; otherwise
# all variants share the stock recipe.
RECIPE_SRC="$SCRIPT_DIR/etc/bootc-installer/recipe.json"
if [[ -f "$VARIANT_DIR/recipe.json" ]]; then
    RECIPE_SRC="$VARIANT_DIR/recipe.json"
fi
python3 - << PYEOF
import json, sys

with open("$RECIPE_SRC") as f:
    recipe = json.load(f)

# The receipt binds this registry identity to a verified read-only OCI layout.
recipe["image"] = "$NVIDIA_IMGREF"
recipe["local_imgref"] = "$NVIDIA_IMGREF"
recipe["targetImgref"] = "$BASE_IMGREF"
recipe["imgref"] = "$BASE_IMGREF"
# All variants default to btrfs. XFS is a UI option only, and only for
# non-composefs variants (composefs needs fs-verity, which XFS lacks).
recipe["filesystem"] = "btrfs"
# Variant-specific bootloader and composefs backend
# Normalise "grub" → "grub2": the bootloader file uses the short form but
# fisherman's recipe validator requires "grub2" or "systemd".
bootloader = "$BOOTLOADER"
if bootloader == "grub":
    bootloader = "grub2"
recipe["bootloader"] = bootloader
recipe["composeFsBackend"] = $([ "$COMPOSEFS" = "true" ] && echo "True" || echo "False")

with open("/etc/bootc-installer/recipe.json", "w") as f:
    json.dump(recipe, f, indent=2)
    f.write("\n")
PYEOF

# Flag file read by the installer to activate live ISO mode even when running
# inside a Flatpak sandbox.
touch /etc/bootc-installer/live-iso-mode

# Prevent bluefin-remove-installer.service from running in the live env.
# The service is designed for installed systems to remove the installer on first
# boot.  In the live ISO the installer must remain available.  The condition
# ConditionPathExists=!/etc/bootc-installer/live-iso-mode ensures:
#   live ISO  → live-iso-mode EXISTS  → service is skipped ✓
#   installed → live-iso-mode ABSENT  → service runs normally ✓
mkdir -p /usr/lib/systemd/system/bluefin-remove-installer.service.d
cat > /usr/lib/systemd/system/bluefin-remove-installer.service.d/live-skip.conf << 'SKIPCEOF'
[Unit]
ConditionPathExists=!/etc/bootc-installer/live-iso-mode
SKIPCEOF

# ── Installer autostart ───────────────────────────────────────────────────────

mkdir -p /etc/xdg/autostart
# BOOTC_CUSTOM_RECIPE (bootc-installer): inside the Flatpak sandbox /etc is
# reserved; the host /etc is at /run/host/etc.  Pass the recipe via env var
# at the /run/host path so the installer finds it.
cat > /etc/xdg/autostart/tuna-installer.desktop << DTEOF
[Desktop Entry]
Name=${VARIANT_NAME} Installer
Exec=flatpak run ${INSTALLER_ATSPI_ARGS[*]} --env=BOOTC_CUSTOM_RECIPE=/run/host/etc/bootc-installer/recipe.json ${INSTALLER_APP_ID}
Icon=dakota
Type=Application
X-GNOME-Autostart-enabled=true
DTEOF

# A matching entry in /usr/share/applications/ lets GNOME Shell reference this
# app in the dock via favorite-apps. The autostart file auto-launches it; this
# entry makes it visible and pinnable as 'dakota-installer.desktop'.
mkdir -p /usr/share/applications
cat > /usr/share/applications/dakota-installer.desktop << DTEOF
[Desktop Entry]
Name=${VARIANT_NAME} Installer
Comment=Install ${VARIANT_NAME} to your computer
Exec=flatpak run ${INSTALLER_ATSPI_ARGS[*]} --env=BOOTC_CUSTOM_RECIPE=/run/host/etc/bootc-installer/recipe.json ${INSTALLER_APP_ID}
Icon=dakota
Type=Application
Categories=System;
NoDisplay=false
DTEOF

# ── Polkit rules for live installer (tuna-os/tuna-installer#25) ───────────────
# The installer's polkit action (org.tunaos.Installer.install) defaults to
# auth_admin.  On the live ISO we want liveuser to install without any password
# prompt.  Two complementary mechanisms are used for belt-and-suspenders:
#
#  1. Policy override: write the action definition directly with allow_active=yes
#     so polkit approves it at the policy level before rules even run.
#
#  2. JS rule: belt-and-suspenders fallback that grants YES for liveuser.
#     Omitting subject.active so GDM autologin sessions (which may not always
#     be marked active by logind) are also covered.
#
# The Flatpak does not export its policy file or fisherman to the host, so both
# are set up manually here.

# fisherman symlink — installer calls /usr/local/bin/fisherman via pkexec
INSTALLER_APP_DIR=$(find /var/lib/flatpak/app/${INSTALLER_APP_ID} -name fisherman -type f 2>/dev/null | head -1 | xargs dirname 2>/dev/null || true)
if [ -n "$INSTALLER_APP_DIR" ]; then
    # Resolve /usr/local symlink if dangling (Fedora Silverblue: /usr/local -> /var/usrlocal)
    USR_LOCAL_BIN=/usr/local/bin
    if [[ -L /usr/local ]] && [[ ! -d /usr/local ]]; then
        USR_LOCAL_BIN="$(readlink /usr/local)/bin"
        mkdir -p "$USR_LOCAL_BIN"
    else
        mkdir -p /usr/local/bin
    fi
    ln -sf "${INSTALLER_APP_DIR}/fisherman" "${USR_LOCAL_BIN}/fisherman"
fi

# Policy file: write it directly so we're not dependent on Flatpak search.
# allow_active=yes means any active session can run the installer without auth.
mkdir -p /usr/share/polkit-1/actions
cat > /usr/share/polkit-1/actions/org.bootcinstaller.Installer.policy << 'POLICYEOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE policyconfig PUBLIC
  "-//freedesktop//DTD PolicyKit Policy Configuration 1.0//EN"
  "http://www.freedesktop.org/standards/PolicyKit/1/policyconfig.dtd">
<policyconfig>
  <action id="org.tunaos.Installer.install">
    <description>Install an operating system to disk</description>
    <message>Authentication is required to install an operating system</message>
    <icon_name>drive-harddisk</icon_name>
    <defaults>
      <allow_any>no</allow_any>
      <allow_inactive>no</allow_inactive>
      <allow_active>yes</allow_active>
    </defaults>
    <annotate key="org.freedesktop.policykit.exec.path">/usr/local/bin/fisherman</annotate>
    <annotate key="org.freedesktop.policykit.exec.allow_gui">true</annotate>
  </action>
</policyconfig>
POLICYEOF

# JS rule: the installer copies fisherman to the user cache and calls
# `pkexec /path/to/cached/fisherman`, which polkit sees as the generic
# org.freedesktop.policykit.exec action — not our custom action above.
# Grant YES for liveuser on both actions to cover both paths.
mkdir -p /etc/polkit-1/rules.d
cat > /etc/polkit-1/rules.d/99-live-installer.rules << 'EOF'
polkit.addRule(function(action, subject) {
    if ((action.id === "org.freedesktop.policykit.exec" ||
         action.id === "org.tunaos.Installer.install") &&
            subject.user === "liveuser" && subject.local) {
        return polkit.Result.YES;
    }
});
EOF

# Flatpaks are pre-installed in a separate cached layer (install-flatpaks.sh).
# Nothing to do here.

# ── Live network defaults ─────────────────────────────────────────────────────
# /etc/hostname is bind-mounted by the container runtime during builds; writing
# to it in a RUN step doesn't persist into the image layer.  Use tmpfiles.d to
# create it at first boot instead.
mkdir -p /usr/lib/tmpfiles.d
echo "f /etc/hostname 0644 - - - ${VARIANT}-live" > /usr/lib/tmpfiles.d/live-hostname.conf

# Composefs variants embed the payload as an unpacked containers-storage
# graphroot (single-copy media: the store files dedup against the live root
# in squashfs). The store is created with the vfs driver, so the live env
# must read it with the same driver — overlay would write a fresh db.sql
# over the embedded metadata. Non-composefs variants keep the bound OCI
# layout and the overlay driver.
# Keep container scratch storage separate from the immutable media source.
mkdir -p /var/lib/containers/storage /etc/containers
if [ "$COMPOSEFS" = "true" ]; then
cat > /etc/containers/storage.conf << 'STOREOF'
[storage]
driver = "vfs"
runroot = "/run/containers/storage"
graphroot = "/var/lib/containers/storage"
STOREOF
else
cat > /etc/containers/storage.conf << 'STOREOF'
[storage]
driver = "overlay"
runroot = "/run/containers/storage"
graphroot = "/var/lib/containers/storage"

[storage.options.overlay]
mount_program = "/usr/bin/fuse-overlayfs"
STOREOF
fi

# ── Per-variant hook ──────────────────────────────────────────────────────────
# Variants with needs beyond the declarative files (e.g. Debian-based images)
# may ship an executable configure-live.d.sh in their variant directory.
if [[ -f "$VARIANT_DIR/configure-live.d.sh" ]]; then
    echo "Running variant hook: $VARIANT_DIR/configure-live.d.sh"
    bash "$VARIANT_DIR/configure-live.d.sh"
fi
