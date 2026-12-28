#!/usr/bin/env python3
"""
Automate LUKS passphrase entry for a VM booting with Plymouth.

Plymouth renders the passphrase prompt on the EFI framebuffer (not the serial
console), so we cannot detect it via serial output.  Instead we detect the
Plymouth prompt by analysing QEMU screendumps (PPM files):

  - Plymouth passphrase prompt is a static, nearly all-black screen.
  - We wait for the screendump MD5 hash to stabilise (stop changing) after
    the framebuffer has first shown any non-zero content (OVMF/boot rendered).
  - Then inject keystrokes via virsh send-key (libvirt) or QEMU HMP sendkey.

Usage:
  libvirt mode:   luks-unlock.py libvirt   <vm-name> <passphrase> <mac-address>
  qemu mode:      luks-unlock.py qemu      <monitor-sock> <passphrase> <serial-log>
  wait-live mode: luks-unlock.py wait-live <monitor-sock> <screenshot-path>

Exit codes:
  0 — passphrase sent and boot succeeded (display re-stabilised after unlock)
  1 — error (timed out, passphrase prompt never appeared, etc.)
  2 — passphrase sent but boot resulted in emergency shell (issue #270 reproduced)
"""

import hashlib
import os
import subprocess
import sys
import time


# ── Shared constants ──────────────────────────────────────────────────────────

POLL_INTERVAL = 3        # seconds between screenshot polls
PLYMOUTH_WAIT = 10       # seconds to wait after display goes blank before sending keys
PROMPT_DEADLINE = 300    # seconds to wait for Plymouth to take over
BOOT_DEADLINE = 300      # seconds to wait for successful boot after passphrase


# ── Libvirt helpers ───────────────────────────────────────────────────────────

def virsh_screenshot_size(vm: str, path: str) -> int:
    r = subprocess.run(["virsh", "screenshot", vm, path], capture_output=True)
    if r.returncode != 0:
        return 0
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def virsh_send_passphrase(vm: str, passphrase: str):
    # Keys given to one send-key call are pressed together, so a shifted
    # character is KEY_LEFTSHIFT plus its base key.
    key_map = {
        c: [f"KEY_{c.upper()}"] for c in "abcdefghijklmnopqrstuvwxyz"
    }
    key_map.update({c.upper(): ["KEY_LEFTSHIFT", *keys] for c, keys in key_map.items()})
    key_map.update({str(i): [f"KEY_{i}"] for i in range(10)})
    key_map["-"] = ["KEY_MINUS"]
    key_map["_"] = ["KEY_LEFTSHIFT", "KEY_MINUS"]
    key_map[" "] = ["KEY_SPACE"]

    for ch in passphrase:
        keys = key_map.get(ch)
        if keys is None:
            print(f"[luks-unlock] WARNING: no key mapping for {ch!r}", file=sys.stderr)
            continue
        subprocess.run(
            ["virsh", "send-key", vm, "--codeset", "linux", *keys],
            capture_output=True,
        )
        time.sleep(0.08)
    subprocess.run(
        ["virsh", "send-key", vm, "--codeset", "linux", "KEY_ENTER"],
        capture_output=True,
    )


def virsh_dhcp_ip(mac: str) -> str:
    r = subprocess.run(
        ["virsh", "net-dhcp-leases", "default"],
        capture_output=True, text=True,
    )
    for line in r.stdout.splitlines():
        if mac.lower() in line.lower():
            for part in line.split():
                if "/" in part and "." in part:
                    return part.split("/")[0]
    return ""


# ── QEMU monitor helpers ──────────────────────────────────────────────────────

def qemu_screendump(sock: str, path: str) -> tuple:
    """Return (brightness, md5_hash) for the screendump, or (-1, '') on error.

    PPM files are always the same byte length regardless of content, so we
    analyse pixel values rather than file size.

    brightness — average sampled pixel value (0-255).
      QEMU uninitialized: all zeros → 0.0
      OVMF/bootloader:   dim text on black → typically 0.5–5
      Plymouth prompt:   nearly all-black → typically 0.5–2, STABLE
      GDM/GNOME:         colourful UI → typically higher

    md5_hash — MD5 of the full PPM file.  Used to detect when the display
      has stopped changing (Plymouth is waiting for passphrase input).
    """
    subprocess.run(
        ["socat", "-", f"UNIX-CONNECT:{sock}"],
        input=f"screendump {path}\n".encode(),
        capture_output=True,
        timeout=5,
    )
    # Brief pause so QEMU can finish writing the PPM before we read it
    time.sleep(0.5)
    try:
        data = open(path, "rb").read()
    except OSError:
        return -1, ""
    md5 = hashlib.md5(data).hexdigest()
    # Parse PPM header: "P6\n<W> <H>\n255\n"
    try:
        header_end = data.index(b"255\n") + 4
    except ValueError:
        return -1, ""
    pixel_data = data[header_end:]
    if not pixel_data:
        return -1, ""
    # Sample every 100th byte for speed (each pixel = 3 bytes R,G,B)
    sampled = pixel_data[::100]
    return sum(sampled) / len(sampled), md5


def qemu_send_passphrase(sock: str, passphrase: str):
    # QEMU HMP sendkey takes individual key names (one per invocation).
    # Keys are sent one character at a time with a small delay.
    key_map = {c: c for c in "abcdefghijklmnopqrstuvwxyz0123456789"}
    key_map.update({c.upper(): f"shift-{c}" for c in "abcdefghijklmnopqrstuvwxyz"})
    key_map["-"] = "minus"
    key_map["_"] = "shift-minus"
    key_map[" "] = "spc"

    def _sendkey(key: str):
        subprocess.run(
            ["socat", "-", f"UNIX-CONNECT:{sock}"],
            input=f"sendkey {key}\n".encode(),
            capture_output=True,
            timeout=5,
        )

    for ch in passphrase:
        key = key_map.get(ch)
        if key is None:
            print(f"[luks-unlock] WARNING: no key mapping for {ch!r}", file=sys.stderr)
            continue
        _sendkey(key)
        time.sleep(0.1)
    _sendkey("ret")


def qemu_check_serial(serial_log: str) -> str:
    """Return a boot marker or '' if no marker has appeared yet.

    Checks for systemd unit messages that appear on the serial console when the
    installed system has console=ttyS0 in its kernel cmdline.
    Falls back gracefully to '' when serial output is absent.
    """
    import re
    try:
        raw = open(serial_log, encoding="utf-8", errors="replace").read()
    except OSError:
        return ""
    # Strip ANSI escape codes and collapse whitespace so that systemd status
    # lines like "  OK  ] Started \n<ESC>gdm.service\n<ESC>- GNOME Display…"
    # become searchable as a single string.
    content = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', raw)
    content_flat = ' '.join(content.split())
    if "emergency mode" in content or "emergency shell" in content:
        return "emergency"
    # systemd serial output (ANSI-stripped, whitespace-collapsed):
    #   "OK ] Started gdm.service - GNOME Display Manager."
    if "Started gnome-initial-setup" in content_flat:
        return "gnome-initial-setup"
    if "Started gdm.service" in content_flat or "Started GNOME Display Manager" in content_flat:
        return "gdm"
    # The serial log retains the earlier Plymouth prompt after it is cleared.
    # A current text login proves boot progress, but not that GDM started.
    if re.search(r"(?:^|\s)[\w.-]+\s+login:\s*$", content_flat):
        return "login"
    # Plymouth passphrase prompt — no ANSI codes, plain text on serial.
    if "Please enter passphrase for disk" in raw:
        return "plymouth"
    return ""


# ── Mode implementations ──────────────────────────────────────────────────────

def run_libvirt(vm: str, passphrase: str, mac: str):
    snap = "/tmp/luks-unlock-snap.png"
    seen_content = False

    print(f"[luks-unlock] libvirt mode — watching {vm} for Plymouth takeover...", flush=True)
    deadline = time.time() + PROMPT_DEADLINE

    while time.time() < deadline:
        size = virsh_screenshot_size(vm, snap)
        print(f"[luks-unlock] screenshot: {size}B", flush=True)

        if not seen_content and size > 4096:
            seen_content = True
            print("[luks-unlock] Boot content visible (OVMF/bootloader)", flush=True)

        if seen_content and size <= 4096:
            print(
                f"[luks-unlock] Plymouth has the display — waiting {PLYMOUTH_WAIT}s...",
                flush=True,
            )
            time.sleep(PLYMOUTH_WAIT)
            print("[luks-unlock] Sending passphrase via virsh send-key...", flush=True)
            virsh_send_passphrase(vm, passphrase)
            print("[luks-unlock] Passphrase sent — waiting for boot...", flush=True)
            break

        time.sleep(POLL_INTERVAL)
    else:
        print("[luks-unlock] ERROR: Plymouth takeover never detected", file=sys.stderr)
        sys.exit(1)

    deadline = time.time() + BOOT_DEADLINE
    while time.time() < deadline:
        ip = virsh_dhcp_ip(mac)
        if ip:
            print(f"[luks-unlock] RESULT: boot succeeded — guest IP {ip}", flush=True)
            sys.exit(0)
        time.sleep(5)

    print("[luks-unlock] WARNING: passphrase sent but no DHCP lease within timeout", file=sys.stderr)
    sys.exit(2)


def run_qemu(monitor_sock: str, passphrase: str, serial_log: str):
    snap = "/tmp/luks-unlock-snap.ppm"

    # Plymouth detection strategy
    # ----------------------------
    # QEMU with -display none renders very dim (brightness 0–5 for all phases).
    # We cannot distinguish OVMF from Plymouth by absolute brightness, so we use
    # two criteria instead:
    #
    #   1. had_content: at least one poll returned brightness > 0.5, meaning the
    #      VM has started rendering something (rules out the all-zeros framebuffer
    #      right after QEMU starts).
    #
    #   2. hash stability: the screendump MD5 has not changed for STABLE_POLLS
    #      consecutive polls.  Plymouth passphrase prompt is a static screen
    #      (no animation) so it stabilises quickly; OVMF and early boot are
    #      actively changing.
    CONTENT_THRESHOLD = 0.5   # any non-zero rendering
    STABLE_POLLS      = 2     # consecutive identical-hash polls → Plymouth waiting
                              # (≥ 6 s at POLL_INTERVAL=3)

    print(f"[luks-unlock] qemu mode — watching monitor {monitor_sock}...", flush=True)
    deadline = time.time() + PROMPT_DEADLINE

    had_content = False
    stable_count = 0
    prev_hash = ""
    serial_prompt_seen = False

    while time.time() < deadline:
        # Primary path: detect Plymouth passphrase prompt via serial log.
        # With console=tty0 console=ttyS0 in the BLS entry, Plymouth writes
        # the prompt to serial.  Input still comes from tty0, so sendkey works.
        serial_result = qemu_check_serial(serial_log)
        if serial_result == "plymouth":
            serial_prompt_seen = True
            print("[luks-unlock] Plymouth passphrase prompt detected via serial", flush=True)
            brightness, md5 = qemu_screendump(monitor_sock, snap)
            try:
                import shutil
                shutil.copy2(snap, "/tmp/luks-screenshot-plymouth.ppm")
            except OSError:
                pass
            print(f"[luks-unlock] Waiting {PLYMOUTH_WAIT}s for Plymouth to settle...", flush=True)
            time.sleep(PLYMOUTH_WAIT)
            print("[luks-unlock] Sending passphrase via QEMU monitor sendkey...", flush=True)
            qemu_send_passphrase(monitor_sock, passphrase)
            print("[luks-unlock] Passphrase sent — watching for boot...", flush=True)
            break

        brightness, md5 = qemu_screendump(monitor_sock, snap)
        print(f"[luks-unlock] screendump brightness={brightness:.2f} hash={md5[:8]}", flush=True)

        if brightness < 0:
            # Failed to read/parse screendump — socket not ready yet
            stable_count = 0
            time.sleep(POLL_INTERVAL)
            continue

        if not had_content and brightness > CONTENT_THRESHOLD:
            had_content = True
            print(f"[luks-unlock] VM is rendering (brightness {brightness:.2f})", flush=True)

        # Track hash stability only after the framebuffer has any content
        if had_content:
            if md5 == prev_hash:
                stable_count += 1
            else:
                stable_count = 0
            prev_hash = md5

        # Fallback: detect Plymouth via framebuffer stability (no serial console)
        if had_content and stable_count >= STABLE_POLLS:
            print(
                f"[luks-unlock] Plymouth prompt stable"
                f" (brightness={brightness:.2f}, {stable_count} identical polls)",
                flush=True,
            )
            # Save a copy of the Plymouth screendump for CI diagnostics
            try:
                import shutil
                shutil.copy2(snap, "/tmp/luks-screenshot-plymouth.ppm")
            except OSError:
                pass
            print(f"[luks-unlock] Waiting {PLYMOUTH_WAIT}s for Plymouth to settle...", flush=True)
            time.sleep(PLYMOUTH_WAIT)
            print("[luks-unlock] Sending passphrase via QEMU monitor sendkey...", flush=True)
            qemu_send_passphrase(monitor_sock, passphrase)
            print("[luks-unlock] Passphrase sent — watching for boot...", flush=True)
            break

        time.sleep(POLL_INTERVAL)
    else:
        print("[luks-unlock] ERROR: Plymouth takeover never detected", file=sys.stderr)
        sys.exit(1)

    # After passphrase: watch for the screen to change from Plymouth (passphrase
    # accepted → Plymouth clears → boot continues) and check serial for emergency
    # shell (still useful for catching issue #270 even without ttyS0).
    deadline = time.time() + BOOT_DEADLINE
    passphrase_hash = prev_hash  # Plymouth hash at time of passphrase send
    screen_changed = False
    gnome_stable_count = 0
    dark_frame_wait_logged = False
    login_logged = False

    while time.time() < deadline:
        result = qemu_check_serial(serial_log)
        if result == "emergency":
            print("[luks-unlock] RESULT: emergency shell — issue #270 reproduced", flush=True)
            sys.exit(2)
        brightness, md5 = qemu_screendump(monitor_sock, snap)
        print(f"[luks-unlock] post-passphrase brightness={brightness:.2f} hash={md5[:8]}",
              flush=True)

        if result == "login" and not login_logged:
            print(
                "[luks-unlock] Text login prompt reached on serial — waiting for GDM or a bright desktop",
                flush=True,
            )
            # Keep the text-console state as CI evidence if the graphical login
            # never starts. A later successful desktop screenshot replaces it.
            try:
                import shutil
                shutil.copy2(snap, "/tmp/luks-screenshot-final.ppm")
            except OSError:
                pass
            login_logged = True

        if md5 != passphrase_hash and not screen_changed:
            screen_changed = True
            print(
                "[luks-unlock] Screen changed after passphrase"
                " — LUKS accepted, boot proceeding",
                flush=True,
            )

        # Primary success path: serial log confirms gnome-initial-setup or GDM.
        # gnome-initial-setup fires after GDM — screenshot taken immediately.
        # If only GDM is seen, wait 30s as a fallback in case g-i-s is slow.
        if result == "gnome-initial-setup":
            print("[luks-unlock] gnome-initial-setup started (serial confirmed) — taking screenshot", flush=True)
            brightness, md5 = qemu_screendump(monitor_sock, snap)
            print(f"[luks-unlock] RESULT: boot succeeded (g-i-s confirmed via serial, brightness={brightness:.2f})", flush=True)
        elif result == "gdm":
            print(
                "[luks-unlock] GDM started — waiting 30s for gnome-initial-setup...",
                flush=True,
            )
            time.sleep(30)
            brightness, md5 = qemu_screendump(monitor_sock, snap)
            print(
                f"[luks-unlock] RESULT: boot succeeded"
                f" (GDM confirmed via serial, brightness={brightness:.2f})",
                flush=True,
            )
        if result in ("gnome-initial-setup", "gdm"):
            try:
                import shutil
                shutil.copy2(snap, "/tmp/luks-screenshot-final.ppm")
            except OSError:
                pass
            sys.exit(0)

        # A bright, stable frame can confirm the desktop on any boot path. Once
        # serial reaches its text login, a clearly bright frame also confirms
        # the animated greeter even when its hash changes on every poll.
        # A dark frame only suggests an emergency shell when the passphrase
        # prompt was not seen on serial; otherwise wait for stronger evidence.
        GNOME_THRESHOLD    = 1.8
        GNOME_STABLE_POLLS = 1   # 1 stable poll is enough; GDM keeps rendering
        GREETER_BRIGHTNESS = 100  # well above the observed dark/text-console frames
        if md5 == prev_hash:
            gnome_stable_count += 1
        else:
            gnome_stable_count = 0

        greeter_after_login = login_logged and brightness > GREETER_BRIGHTNESS
        if screen_changed and (
            gnome_stable_count >= GNOME_STABLE_POLLS or greeter_after_login
        ):
            if brightness > GNOME_THRESHOLD:
                evidence = (
                    f"bright framebuffer after serial login, brightness={brightness:.2f}"
                    if greeter_after_login
                    else f"framebuffer stable {gnome_stable_count} polls, brightness={brightness:.2f}"
                )
                print(f"[luks-unlock] RESULT: boot succeeded ({evidence})", flush=True)
                try:
                    import shutil
                    shutil.copy2(snap, "/tmp/luks-screenshot-final.ppm")
                except OSError:
                    pass
                sys.exit(0)
            if not serial_prompt_seen:
                print(
                    f"[luks-unlock] RESULT: emergency shell suspected"
                    f" (framebuffer stable but dark, brightness={brightness:.2f})",
                    flush=True,
                )
                try:
                    import shutil
                    shutil.copy2(snap, "/tmp/luks-screenshot-final.ppm")
                except OSError:
                    pass
                sys.exit(2)
            if not dark_frame_wait_logged:
                print(
                    "[luks-unlock] Dark framebuffer after serial Plymouth prompt;"
                    " waiting for GDM, a bright desktop, or emergency marker",
                    flush=True,
                )
                dark_frame_wait_logged = True

        prev_hash = md5
        time.sleep(5)

    print("[luks-unlock] WARNING: passphrase sent but boot did not complete within timeout",
          file=sys.stderr)
    sys.exit(2)


def run_wait_live(monitor_sock: str, screenshot_path: str):
    """Wait for the live boot screen to become bright and stable.

    This ensures that when we capture the live-boot screenshot for CI/PR
    diagnostics, the installer GUI (or at least a fully rendered desktop)
    is actually loaded and visible, rather than just a black screen or
    a transitional boot logo.
    """
    print(f"[luks-unlock] wait-live mode — watching monitor {monitor_sock}...", flush=True)

    CONTENT_THRESHOLD = 1.5
    STABLE_POLLS      = 2
    POLL_INTERVAL     = 3
    # Wait up to 5 minutes (300 seconds) for the GUI to load and stabilize
    timeout = time.time() + 300

    stable_count = 0
    prev_hash = ""
    snap = "/tmp/luks-live-boot-snap.ppm"

    while time.time() < timeout:
        brightness, md5 = qemu_screendump(monitor_sock, snap)
        print(f"[luks-unlock] wait-live: brightness={brightness:.2f} hash={md5[:8]}", flush=True)

        if brightness < 0:
            # Screendump failed (socket not ready, etc.)
            stable_count = 0
            time.sleep(POLL_INTERVAL)
            continue

        # Is the screen bright enough?
        if brightness >= CONTENT_THRESHOLD:
            # Yes! Save the md5 and let's check stability.
            if md5 == prev_hash:
                stable_count += 1
            else:
                stable_count = 0
            prev_hash = md5

            # Keep a backup of the latest bright screenshot in case we time out
            try:
                import shutil
                shutil.copy2(snap, screenshot_path)
            except OSError:
                pass

            if stable_count >= STABLE_POLLS:
                print(f"[luks-unlock] Live boot GUI stable (brightness={brightness:.2f}, {stable_count} identical polls)", flush=True)
                return
        else:
            # Screen is dark/black (boot splash, blank screen, or screen saver)
            stable_count = 0
            prev_hash = ""

        time.sleep(POLL_INTERVAL)

    if prev_hash:
        print("[luks-unlock] WARNING: wait-live timed out — screen never stabilized. Using last captured bright frame.", file=sys.stderr)
    else:
        print("[luks-unlock] WARNING: wait-live timed out — screen never reached brightness threshold. No screenshot captured.", file=sys.stderr)


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    if len(sys.argv) < 2:
        print(__doc__, file=sys.stderr)
        sys.exit(1)

    mode = sys.argv[1]

    if mode == "libvirt":
        if len(sys.argv) < 5:
            print("Usage: luks-unlock.py libvirt <vm> <passphrase> <mac>", file=sys.stderr)
            sys.exit(1)
        run_libvirt(sys.argv[2], sys.argv[3], sys.argv[4])

    elif mode == "qemu":
        if len(sys.argv) < 5:
            print("Usage: luks-unlock.py qemu <monitor-sock> <passphrase> <serial-log>", file=sys.stderr)
            sys.exit(1)
        run_qemu(sys.argv[2], sys.argv[3], sys.argv[4])

    elif mode == "wait-live":
        if len(sys.argv) < 4:
            print("Usage: luks-unlock.py wait-live <monitor-sock> <screenshot-path>", file=sys.stderr)
            sys.exit(1)
        run_wait_live(sys.argv[2], sys.argv[3])

    else:
        print(f"Unknown mode: {mode!r}. Use 'libvirt', 'qemu', or 'wait-live'.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
