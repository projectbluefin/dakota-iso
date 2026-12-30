#!/usr/bin/env python3
"""End-user E2E of the Dakota gnome-setup medium, through its windows, with screenshots.

usage: e2e-gui.py --iso MEDIUM.iso --work DIR [--boot-as usb|cdrom] [--flatpaks N]

What a person does, in order, each step a screenshot in DIR/screenshots
(listed in DIR/screenshots/manifest.json):

  1. boot the medium (USB stick or DVD) on a UEFI PC with a TPM; the live
     session starts and gnome-setup opens by itself;
  2. gnome-setup: Language, Keyboard Layout, the pre-release disclaimer, the
     Terms of Use (tick "I have read and accept"), "Install Now", pick the
     empty disk in "Select a Disk", answer "Erase and Install", watch the
     progress, back up the recovery key, "Installation Complete!", Reboot;
  3. take the stick out: the installed disk boots alone, the TPM unlocks it
     (no passphrase prompt), gnome-initial-setup asks for a name, a user
     name and a password, and logs the new user in;
  4. on the new desktop, open one of the bundled Flatpak apps.

Then the same system checks as e2e-medium.py's installed stage run (btrfs on
LUKS, strict composefs digest with fs-verity, the Flatpaks, no live leftovers).

Input is the host's, like a user's: pointer clicks through a QEMU USB tablet
at the widget's place on screen and keys through QMP. Reading the screen is
AT-SPI in the guest (image-installer/utah/iso/raw/atspi_drive.py, shared with
Utah's raw_e2e.py): which page shows, where each widget is. GTK 4 buttons and
check boxes also have a click action, which is used for them; list rows (the
disk) have none and get a real click.

The medium has no SSH. A small agent arrives as a credential unit
(systemd.extra-unit.*) and answers commands on a virtio-serial port, so the
medium itself is not changed.

Needs qemu-system-x86_64 (KVM), OVMF, swtpm and python3.
"""
from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ATSPI_DRIVE = HERE / "utah" / "iso" / "raw" / "atspi_drive.py"

_spec = importlib.util.spec_from_file_location("e2e_medium", HERE / "e2e-medium.py")
medium = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(medium)

SCREEN_W, SCREEN_H = 1920, 1080
TOP_BAR = 32
ABS_MAX = 0x7FFF
GS_APP = "setup"
GIS_APP = "initial-setup"
PORT = "org.dakota.e2e.agent"
TARGET_SERIAL = medium.TARGET_SERIAL
USER_FULL = "Dakota Tester"
USER = "tester"
PASSWORD = "dakotatest2026"
TIMEZONE_SEARCH_HINT = "search for a city"
TIMEZONE_CITY = "Berlin"
KEY_RE = re.compile(r"[a-z]{8}(?:-[a-z]{8}){7}")
# Asks GNOME Shell for a property on the session bus. A frozen Shell leaves the
# call unanswered, which gdbus reports as SHELL_TIMED_OUT.
SHELL_PING = ("gdbus call --timeout 60 --session --dest org.gnome.Shell --object-path /org/gnome/Shell "
              "--method org.freedesktop.DBus.Properties.Get org.gnome.Shell OverviewActive")
SHELL_TIMED_OUT = "Timeout was reached"
# Where a frozen Shell is stuck. The image promises no debugger, but
# systemd-coredump unwinds every thread of a process that aborts. It ends the
# Shell, so run it only on one that no longer answers. Every part is best effort.
SHELL_STACKS = (f"for p in $(pgrep -u {USER} -x gnome-shell); do "
                "echo \"== gnome-shell $p threads\"; ps -L -o tid,stat,wchan:32,comm -p $p 2>&1; "
                "kill -ABRT $p; "
                "for _ in $(seq 60); do coredumpctl info --no-pager $p >/dev/null 2>&1 && break; sleep 2; done; "
                "echo \"== gnome-shell $p stacks\"; coredumpctl info --no-pager $p 2>&1; done; "
                "echo '== journal'; journalctl -b --no-pager -o short-monotonic 2>&1 | tail -n 200")

AGENT = r'''
import base64, json, os, pwd, subprocess, time
PORT = "/dev/virtio-ports/%(port)s"
while not os.path.exists(PORT):
    time.sleep(1)
fd = os.open(PORT, os.O_RDWR)
buf = b""
while True:
    chunk = os.read(fd, 65536)
    if not chunk:
        time.sleep(0.2)
        continue
    buf += chunk
    while b"\n" in buf:
        line, buf = buf.split(b"\n", 1)
        try:
            req = json.loads(base64.b64decode(line))
        except Exception:
            continue
        # The image has no runuser: drop to the session's user in Python.
        user, env = {}, None
        if req.get("user"):
            pw = pwd.getpwnam(req["user"])
            user = {"user": pw.pw_uid, "group": pw.pw_gid, "extra_groups": os.getgrouplist(pw.pw_name, pw.pw_gid)}
            env = {"HOME": pw.pw_dir, "USER": pw.pw_name, "LOGNAME": pw.pw_name, "PATH": "/usr/local/bin:/usr/bin",
                   "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{pw.pw_uid}/bus",
                   "XDG_RUNTIME_DIR": f"/run/user/{pw.pw_uid}", "WAYLAND_DISPLAY": "wayland-0"}
        try:
            p = subprocess.run(["bash", "-c", req["cmd"]], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               timeout=req.get("timeout", 600), env=env, cwd=env["HOME"] if env else "/", **user)
            rc, out = p.returncode, p.stdout.decode(errors="replace")
        except Exception as e:
            rc, out = 125, f"agent: {e}"
        reply = base64.b64encode(json.dumps({"id": req["id"], "rc": rc, "out": out}).encode()) + b"\n"
        # A virtio-serial port takes partial writes: an AT-SPI snapshot is far
        # larger than one write, and a cut line never reaches the host.
        view = memoryview(reply)
        while view:
            view = view[os.write(fd, view):]
''' % {"port": PORT}


class Fail(Exception):
    pass


class NoBoot(Fail):
    """OVMF did not start from the medium (a flake: it boots on a second power-on)."""


def log(msg: str) -> None:
    print(msg, flush=True)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]


# ── AT-SPI snapshot helpers (as in image-installer/utah/iso/raw/raw_e2e.py) ──

def norm(text) -> str:
    return (text or "").replace("_", "").strip().lower()


def canon(text) -> str:
    return " ".join((text or "").split())


def showing(nodes):
    return [n for n in nodes if "showing" in n.get("states", [])]


def has_text(nodes, text) -> bool:
    t = canon(text).lower()
    return any(t in canon(f"{n['name']} {n['text']}").lower() for n in nodes)


def named(nodes, name, sensitive=False, role=None):
    want = norm(name)
    for n in nodes:
        if role is not None and n.get("role") != role:
            continue
        got = norm(n["name"])
        if (want[1:] in got) if want.startswith("~") else got == want:
            if not sensitive or "sensitive" in n["states"]:
                return n
    return None


def row_containing(nodes, text):
    t = canon(text).lower()
    by_path = {n["path"]: n for n in nodes}
    for n in nodes:
        if t not in canon(f"{n['name']} {n['text']}").lower() or not n.get("ext"):
            continue
        parts = n["path"].split(".")
        while parts:
            cand = by_path.get(".".join(parts))
            if cand and cand["role"] in ("list item", "table row", "row") and cand.get("ext"):
                return cand
            parts.pop()
        return n
    return None


def top_frame(nodes):
    frames = [n for n in nodes if n["role"] in ("frame", "window", "dialog") and n.get("ext") and n["ext"][2] > 0]
    return max(frames, key=lambda n: n["ext"][2] * n["ext"][3]) if frames else None


def button(nodes, name):
    """A sensitive push button by name ('~' prefix: substring), never a label inside it."""
    return next((n for n in nodes if n["role"] in ("button", "push button", "toggle button")
                 and "sensitive" in n["states"] and named([n], name)), None)


def next_button(nodes):
    return next((n for n in nodes if n["role"] in ("button", "push button")
                 and norm(n["name"]) in ("next", "skip") and "sensitive" in n["states"]), None)


def page_sig(nodes):
    return frozenset((n["role"], n["name"] or n["text"]) for n in nodes if n["role"] in ("heading", "label"))


# gnome-setup's pages in the Dakota live mode (pages.conf: language; keyboard;
# prerelease-warning; eula; try-or-install; installer; recovery-key;
# installer-done), by their visible text at the pinned GNOME_SETUP_REF.
# Failure wins, then the later pages: old pages can linger in the tree.
SETUP_PAGES = (
    ("failure", ("Installation Failed",)),
    ("done", ("Installation Complete",)),
    ("recovery-key", ("Back Up Recovery Key",)),
    ("erase", ("Erase and Install",)),
    ("progress", ("Copying Partition", "Formatting Partition", "Writing Partition Table",
                  "Getting Warmed Up", "Wiping disk", "Installing Bootloader", "Finished")),
    ("disk", ("Select a Disk", "No Usable Disks Detected")),
    ("try-or-install", ("Install Now",)),
    ("eula", ("I have read and accept the Terms of Use",)),
    ("prerelease", ("Pre-release Software", "Experimental Software", "Disclaimer")),
    ("keyboard", ("Keyboard Layout",)),
    ("language", ("Search languages",)),
)


# Each page is a panel named after its title, which also tells them apart when
# a page shows no distinctive text (the language search's placeholder is not exposed).
SETUP_PANELS = {"Language": "language", "Keyboard Layout": "keyboard", "Disclaimer": "prerelease",
                "Terms of Use": "eula", "Disk Selection": "disk"}


def on_screen(nodes):
    """Nodes inside the window: the page stack keeps every page's title "showing",
    laid out side by side far off to the right (x = 900 ... 6300 in a 900 px window).
    Only nodes clearly beside the window are dropped: GTK reports a degenerate
    box, (-2, -2, 0, 0), for every widget of some pages (the keyboard page), and
    those are on screen."""
    frame = top_frame(nodes)
    if frame is None:
        return nodes
    fx, fy, fw, fh = frame["ext"]
    return [n for n in nodes if not n.get("ext") or not (n["ext"][0] >= fx + fw or n["ext"][1] >= fy + fh)]


def setup_page(nodes) -> str:
    nodes = on_screen(nodes)
    for page, texts in SETUP_PAGES:
        if any(has_text(nodes, t) for t in texts):
            return page
    for n in nodes:
        if n["role"] in ("panel", "page tab", "filler") and n["name"] in SETUP_PANELS:
            return SETUP_PANELS[n["name"]]
    if has_text(nodes, "English — United States"):
        return "language"
    return "unknown"


def size_text(size: str) -> str:
    """glib's g_format_size (SI units, one decimal) of a truncate size like 64G."""
    units = {"K": 1 << 10, "M": 1 << 20, "G": 1 << 30, "T": 1 << 40}
    n = int(size[:-1]) * units[size[-1].upper()] if size[-1].isalpha() else int(size)
    return f"{n / 1e9:.1f} GB"


class Harness:
    def __init__(self, args):
        self.args = args
        self.work = args.work.resolve()
        self.shots = self.work / "screenshots"
        self.shots.mkdir(parents=True, exist_ok=True)
        self.manifest: list[dict] = []
        self.results: dict[str, str] = {}
        self.vm = None
        self.tpm = None
        self.agent_file = None
        self.req = 0
        self.recovery_key = None
        self.target = self.work / "target.raw"

    # ── VM ──
    def start(self, name: str, drives: list[str]) -> None:
        code, _ = medium.firmware()
        self.tpm, tpm_sock = medium.swtpm(self.work)
        self.qmp_sock = self.work / f"{name}-qmp.sock"
        self.agent_sock = self.work / f"{name}-agent.sock"
        self.serial = self.work / f"{name}-serial.log"
        for p in (self.qmp_sock, self.agent_sock, self.serial):
            p.unlink(missing_ok=True)
        agent_unit = ("[Unit]\nDescription=E2E agent\nAfter=basic.target\n"
                      "[Service]\nStandardOutput=journal\n"
                      f"ExecStart=/usr/bin/python3 -c \"import base64; exec(base64.b64decode('"
                      f"{base64.b64encode(AGENT.encode()).decode()}'))\"\n")
        creds = [*medium.credential("systemd.extra-unit.e2e-agent.service", agent_unit),
                 *medium.credential("systemd.unit-dropin.multi-user.target", "[Unit]\nWants=e2e-agent.service\n"),
                 *medium.credential("systemd.extra-unit.e2e-emergency.service", medium.EMERGENCY_UNIT),
                 *medium.credential("systemd.unit-dropin.emergency.target", "[Unit]\nWants=e2e-emergency.service\n")]
        accel = (["-machine", "q35,accel=kvm", "-cpu", "host"] if self.args.accel == "kvm"
                 else ["-machine", "q35", "-cpu", "max", "-accel", "tcg,thread=multi"])
        cmd = ["qemu-system-x86_64", "-name", name, *accel, "-smp", str(self.args.cpus), "-m", str(self.args.ram),
               "-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={code}",
               "-drive", f"if=pflash,unit=1,format=raw,file={self.work / 'vars.fd'}",
               "-chardev", f"socket,id=tpm,path={tpm_sock}", "-tpmdev", "emulator,id=tpm0,chardev=tpm",
               "-device", "tpm-tis,tpmdev=tpm0",
               "-vga", "none", "-device", f"VGA,xres={SCREEN_W},yres={SCREEN_H}",
               "-device", "qemu-xhci,id=xhci", "-device", "usb-tablet,bus=xhci.0",
               "-nic", "none", "-no-reboot", "-display", "none",
               "-serial", f"file:{self.serial}",
               "-qmp", f"unix:{self.qmp_sock},server=on,wait=off",
               "-device", "virtio-serial-pci",
               "-chardev", f"socket,id=agent,path={self.agent_sock},server=on,wait=off",
               "-device", f"virtserialport,chardev=agent,name={PORT}",
               *drives, *creds]
        log(f"+ qemu {name}")
        self.vm = subprocess.Popen(cmd, stdout=open(self.work / f"{name}-qemu.log", "w"), stderr=subprocess.STDOUT)
        for _ in range(100):
            if self.qmp_sock.exists() and self.agent_sock.exists():
                break
            time.sleep(0.2)

    def stop(self, timeout=120) -> None:
        if self.vm is not None:
            medium.stop(self.vm, timeout)
            self.vm = None
        if self.agent_file is not None:
            self.agent_file.close()
            self.agent_file = None
        if self.tpm is not None:
            self.tpm.terminate()
            self.tpm = None

    def alive(self) -> bool:
        return self.vm is not None and self.vm.poll() is None

    def wait_serial(self, needle: str, timeout: int) -> None:
        end = time.time() + timeout
        while time.time() < end:
            text = self.serial.read_text(errors="replace") if self.serial.exists() else ""
            if needle in text:
                return
            if medium.FIRMWARE_NO_BOOT in text:
                raise NoBoot("firmware found no bootable medium")
            if "E2E_EMERGENCY" in text or "Kernel panic" in text:
                raise Fail(f"guest failed to boot ({'emergency mode' if 'E2E_EMERGENCY' in text else 'kernel panic'})")
            if not self.alive():
                raise Fail(f"QEMU exited before {needle}")
            time.sleep(2)
        self.shot(f"fail-{slug(needle)}", f"FAILURE: no {needle} in {timeout} s")
        raise Fail(f"no {needle} on the serial console in {timeout} s")

    # ── QMP: screen and input ──
    def qmp(self, *commands):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(30)
            s.connect(str(self.qmp_sock))
            f = s.makefile("rwb", buffering=0)

            def reply():
                while True:
                    line = f.readline()
                    if not line:
                        raise Fail("QMP connection closed")
                    msg = json.loads(line)
                    if "return" in msg or "error" in msg:
                        return msg

            f.readline()
            f.write(b'{"execute": "qmp_capabilities"}\n')
            reply()
            out = []
            for c in commands:
                f.write(json.dumps(c).encode() + b"\n")
                r = reply()
                if "error" in r:
                    raise Fail(f"QMP {c['execute']}: {r['error']}")
                out.append(r)
            return out

    def shot(self, label: str, proves: str) -> Path | None:
        png = self.shots / f"{len(self.manifest) + 1:02d}-{label}.png"
        try:
            self.qmp({"execute": "screendump", "arguments": {"filename": str(png), "format": "png"}})
        except Exception as e:  # noqa: BLE001
            log(f"  screenshot {label} failed: {e}")
            return None
        for _ in range(20):
            if png.exists() and png.stat().st_size > 0:
                break
            time.sleep(0.25)
        self.manifest.append({"file": png.name, "proves": proves})
        (self.shots / "manifest.json").write_text(json.dumps(self.manifest, indent=1) + "\n")
        log(f"  screenshot {png.name}: {proves}")
        return png

    def click_at(self, x: int, y: int) -> None:
        x = max(0, min(SCREEN_W - 1, int(x)))
        y = max(0, min(SCREEN_H - 1, int(y)))

        def ev(events):
            return {"execute": "input-send-event", "arguments": {"events": events}}
        self.qmp(ev([{"type": "abs", "data": {"axis": "x", "value": round(x * ABS_MAX / (SCREEN_W - 1))}},
                     {"type": "abs", "data": {"axis": "y", "value": round(y * ABS_MAX / (SCREEN_H - 1))}}]))
        time.sleep(0.4)
        self.qmp(ev([{"type": "btn", "data": {"down": True, "button": "left"}}]))
        time.sleep(0.1)
        self.qmp(ev([{"type": "btn", "data": {"down": False, "button": "left"}}]))
        time.sleep(0.5)

    def key(self, *keys: str) -> None:
        self.qmp({"execute": "send-key", "arguments": {"keys": [{"type": "qcode", "data": k} for k in keys]}})
        time.sleep(0.08)

    def type(self, text: str, enter=False) -> None:
        for ch in text:
            if ch.isdigit() or "a" <= ch <= "z":
                self.key(ch)
            elif "A" <= ch <= "Z":
                self.key("shift", ch.lower())
            else:
                self.key({" ": "spc", "-": "minus", ".": "dot", "/": "slash"}[ch])
        if enter:
            self.key("ret")

    # ── guest agent ──
    def run(self, cmd: str, user: str | None = None, timeout=120, check=False) -> str:
        for attempt in range(3):
            try:
                if self.agent_file is None:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.connect(str(self.agent_sock))
                    self.agent_file = s.makefile("rwb", buffering=0)
                    self.agent_sock_obj = s
                self.agent_sock_obj.settimeout(timeout + 30)
                self.req += 1
                req = {"id": self.req, "cmd": cmd, "user": user, "timeout": timeout}
                self.agent_file.write(base64.b64encode(json.dumps(req).encode()) + b"\n")
                while True:
                    line = self.agent_file.readline()
                    if not line:
                        raise OSError("agent closed")
                    reply = json.loads(base64.b64decode(line))
                    if reply["id"] == self.req:
                        break
                if check and reply["rc"] != 0:
                    raise Fail(f"guest command failed ({reply['rc']}): {cmd}\n{reply['out'][-2000:]}")
                return reply["out"]
            except (OSError, ValueError) as e:
                log(f"  agent: {e}; reconnecting")
                if self.agent_file is not None:
                    self.agent_file.close()
                    self.agent_file = None
                time.sleep(5)
        raise Fail(f"guest agent did not answer: {cmd}")

    def wait_agent(self, timeout=600) -> None:
        end = time.time() + timeout
        while time.time() < end:
            try:
                if "ok" in self.run("echo ok", timeout=10):
                    return
            except Fail:
                pass
            if not self.alive():
                raise Fail("QEMU exited before the guest agent answered")
            time.sleep(5)
        raise Fail("guest agent never answered")

    def install_atspi(self) -> None:
        data = base64.b64encode(ATSPI_DRIVE.read_bytes()).decode()
        self.run(f"echo {data} | base64 -d > /run/e2e-atspi.py && chmod 0644 /run/e2e-atspi.py", check=True)

    def snapshot(self, user: str, app: str) -> list[dict]:
        # A snapshot walks the tree with one D-Bus call per node; the language list
        # alone has hundreds of rows (Utah's harness allows these 600 s too).
        out = self.run(f"python3 /run/e2e-atspi.py snapshot {app} 2>/dev/null || true", user=user, timeout=600)
        try:
            nodes = json.loads(out)
        except ValueError:
            return []
        return showing(nodes) if isinstance(nodes, list) else []

    def atspi_apps(self, user: str) -> set[str]:
        """Names of the applications on the user's accessibility bus."""
        out = self.run("python3 /run/e2e-atspi.py snapshot e2e-no-such-app 2>/dev/null || true", user=user, timeout=300)
        try:
            return set(json.loads(out).get("apps", []))
        except (ValueError, AttributeError):
            return set()

    def act(self, user: str, app: str, name: str, role: str | None = None) -> bool:
        out = self.run(f"python3 /run/e2e-atspi.py act {app} '{name}'" + (f" '{role}'" if role else "") + " || true",
                       user=user, timeout=600)
        log(f"  act {name!r}: {out.strip()[:200]}")
        try:
            res = json.loads(out[out.index("{"):])
        except ValueError:
            return False
        if res.get("how") == "none":
            nodes = self.snapshot(user, app)
            node = next((n for n in nodes if n["path"] == res.get("path")), None)
            if node is not None:
                self.click_node(nodes, node)
                return True
            return False
        return "error" not in res

    def to_screen(self, nodes, node):
        frame = top_frame(nodes)
        if frame is None or not node.get("ext"):
            raise Fail(f"no window extents for {node.get('role')} {node.get('name')!r}")
        fx, fy, fw, fh = frame["ext"]
        x, y, w, h = node["ext"]
        if fw >= SCREEN_W - 2:
            ox, oy = 0, (0 if fh >= SCREEN_H - 2 else TOP_BAR)
        else:
            ox, oy = (SCREEN_W - fw) // 2, TOP_BAR + (SCREEN_H - TOP_BAR - fh) // 2
        return ox + (x - fx) + w // 2, oy + (y - fy) + h // 2

    def focus_and_activate(self, user, app, text) -> bool:
        """Tab to the list row showing text, then press Return, as a keyboard user
        does. For rows whose position GTK does not report."""
        for _ in range(40):
            self.key("tab")
            time.sleep(0.5)
            nodes = self.snapshot(user, app)
            row = row_containing(nodes, text)
            if row is not None and "focused" in row["states"]:
                log(f"  row {text!r} focused by Tab; pressing Return")
                self.key("ret")
                return True
        return False

    def click_node(self, nodes, node) -> None:
        x, y = self.to_screen(nodes, node)
        log(f"  click {node['role']} {(node['name'] or node['text'])[:40]!r} at ({x}, {y})")
        self.click_at(x, y)

    def fill(self, user, app, node, text) -> None:
        nodes = self.snapshot(user, app)
        node = next((n for n in nodes if n["path"] == node["path"]), node)
        self.click_node(nodes, node)
        time.sleep(1)
        self.key("ctrl", "a")
        self.key("backspace")
        self.type(text)
        time.sleep(1)

    def maximize(self, user, app) -> None:
        for attempt in range(4):
            frame = top_frame(self.snapshot(user, app))
            if frame is not None and frame["ext"][2] >= SCREEN_W - 2:
                return
            self.run(f"python3 /run/e2e-atspi.py frame-action {app} window.toggle-maximized || true", user=user, timeout=600)
            time.sleep(3)
        log(f"  {app}: window not maximized; clicks assume it is centered")

    def wait_app(self, user, app, timeout=300) -> list[dict]:
        end = time.time() + timeout
        while time.time() < end:
            nodes = self.snapshot(user, app)
            if nodes:
                return nodes
            time.sleep(5)
        self.shot(f"fail-no-{slug(app)}", f"FAILURE: {app} never showed a window")
        log("  accessibility diagnostics:\n" + self.run(
            f"id; echo DBUS=$DBUS_SESSION_BUS_ADDRESS; ls -l /run/user/$(id -u)/; "
            f"echo '== snapshot {app}'; timeout 60 python3 /run/e2e-atspi.py snapshot {app} 2>&1 | head -c 3000; echo; "
            "echo '== a11y bus'; busctl --user call org.a11y.Bus /org/a11y/bus org.a11y.Bus GetAddress 2>&1; "
            "busctl --user get-property org.a11y.Bus /org/a11y/bus org.a11y.Status IsEnabled 2>&1; "
            "echo '== processes'; ps -o pid,args -u $(id -u) | grep -iE 'setup|at-spi|gnome-shell' | grep -v grep",
            user=user, timeout=120))
        raise Fail(f"{app} never showed a window for {user}")

    # ── stage 1: live session and gnome-setup ──
    def live(self) -> None:
        log(f"=== Stage 1: boot the medium as a {self.args.boot_as} and install with gnome-setup")
        if self.args.boot_as == "usb":
            drives = ["-drive", f"if=none,id=medium,format=raw,readonly=on,file={self.args.iso.resolve()}",
                      "-device", "usb-storage,bus=xhci.0,drive=medium,removable=on,bootindex=1"]
        else:
            drives = ["-drive", f"if=none,id=medium,format=raw,readonly=on,media=cdrom,file={self.args.iso.resolve()}",
                      "-device", "ide-cd,drive=medium,bootindex=1"]
        drives += ["-drive", f"if=none,id=target,format=raw,file={self.target}",
                   "-device", f"virtio-blk-pci,drive=target,serial={TARGET_SERIAL}"]
        start = time.time()
        for attempt in (1, 2):
            self.start("live", drives)
            time.sleep(15)
            self.shot("boot-menu", "Firmware hands over to the medium's boot menu or kernel")
            try:
                self.wait_serial("DAKOTA_LIVE_READY", self.args.live_timeout)
                break
            except NoBoot:
                if attempt == 2:
                    raise
                log("  firmware found no bootable medium; powering on once more")
                self.stop(timeout=5)
        self.wait_agent()
        self.install_atspi()
        log("  live facts:\n" + self.run("cat /proc/cmdline; findmnt -no SOURCE,FSTYPE /sysroot; "
                                         "lsblk -o NAME,SIZE,TYPE,FSTYPE,LABEL"))
        self.wait_app("liveuser", GS_APP)
        time.sleep(10)
        self.results["live boot"] = f"pass ({int(time.time() - start)} s)"
        self.shot("live-session", "Live session up; gnome-setup opened by itself")
        self.live_session_in_front()
        self.maximize("liveuser", GS_APP)
        start = time.time()
        self.drive_setup()
        self.results["gnome-setup install"] = f"pass ({int(time.time() - start)} s)"

    def live_session_in_front(self) -> None:
        """The person at the screen must see the autologin session, not a login prompt.

        polkit grants liveuser the installer actions only while its session is active
        (the foreground session on seat0), so a greeter in front also makes sysinstall
        refuse gnome-setup's disk listing. Record the evidence, count it as a failure,
        then bring the live session forward so the rest of the flow is still exercised.
        """
        sid = self.run("loginctl show-user liveuser -p Display --value", timeout=30).strip()
        state = self.run(
            "echo \"active VT: $(cat /sys/class/tty/tty0/active)\"; loginctl list-sessions --no-legend; "
            "for s in $(loginctl list-sessions --no-legend | awk '{print $1}'); do "
            "loginctl show-session \"$s\" -p Id -p Name -p Class -p Type -p TTY -p VTNr -p State -p Active "
            "-p Remote -p Service -p Leader | paste -sd' '; done", timeout=60)
        (self.work / "live-sessions.txt").write_text(state)
        timeline = self.run(
            "journalctl -b --no-pager -o short-monotonic | grep -iE "
            "'gdm|logind|greeter|autologin|liveuser|seat0|plymouth|tty1|tty2|chvt|vt ' | head -n 1500", timeout=300)
        (self.work / "live-gdm-timeline.txt").write_text(timeline)
        active = self.run(f"loginctl show-session {sid} -p Active --value", timeout=30).strip() if sid else ""
        log(f"  live session {sid or '?'} active={active or '?'}\n" + state)
        if active == "yes":
            self.results["live session in front"] = "pass"
            return
        self.shot("fail-greeter-in-front", "FAILURE: the screen shows a login prompt, not the live session")
        self.results["live session in front"] = f"FAIL (session {sid or '?'} not active; see live-sessions.txt)"
        if sid:
            self.run(f"loginctl activate {sid}", timeout=60)
            time.sleep(10)
            self.shot("live-session-activated", "Live session brought forward by the test (workaround)")

    def drive_setup(self) -> None:
        user, app = "liveuser", GS_APP
        want_row = size_text(self.args.target_size)
        deadline = time.time() + self.args.install_timeout
        seen, previous, since, picked = set(), None, time.time(), False
        last_progress_shot = 0.0
        while time.time() < deadline:
            nodes = self.snapshot(user, app)
            if not nodes and not self.alive():
                raise Fail("the live VM stopped while gnome-setup was running")
            page = setup_page(nodes)
            now = time.time()
            if page != previous:
                log(f"  gnome-setup page: {page}")
                previous, since = page, now
            if page not in seen:
                seen.add(page)
                (self.work / f"atspi-setup-{page}.json").write_text(json.dumps(nodes, indent=1))
                self.shot(f"setup-{page}", f"gnome-setup: {page} page")
            limit = 3600 if page == "progress" else (90 if page == "unknown" else 180)
            if now - since > limit:
                self.shot(f"fail-stuck-{page}", f"FAILURE: gnome-setup stuck on the {page} page")
                log(self.run("journalctl -b --no-pager -o short-monotonic | grep -iE 'repart|sysinstall|setup' | tail -n 60"))
                raise Fail(f"gnome-setup stuck on the {page} page for {int(now - since)} s")
            if page == "failure":
                log(self.run("journalctl -b --no-pager -o cat | grep -iE 'repart|sysinstall|dakota' | tail -n 80"))
                raise Fail("gnome-setup reported: Installation Failed")
            if page in ("language", "keyboard", "prerelease"):
                nxt = button(nodes, "Next")
                if nxt is not None:
                    self.act(user, app, "Next", nxt["role"])
                else:
                    # Next waits for a choice: pick English, else the first row.
                    want = "English — United States" if page == "language" else "English (US)"
                    row = row_containing(on_screen(nodes), want) or next(
                        (n for n in on_screen(nodes) if n["role"] == "list item" and n.get("ext")), None)
                    if row is not None:
                        self.click_node(nodes, row)
            elif page == "eula":
                box = named(nodes, "I have read and accept the Terms of Use")
                if box is not None and "checked" not in box["states"]:
                    self.act(user, app, "I have read and accept the Terms of Use", box["role"])
                    time.sleep(1)
                    self.shot("setup-eula-accepted", "Terms of Use accepted")
                elif button(nodes, "Next") is not None:
                    self.act(user, app, "Next", button(nodes, "Next")["role"])
            elif page == "try-or-install":
                self.act(user, app, "Install Now")
            elif page == "disk":
                if has_text(nodes, "No Usable Disks Detected"):
                    log("  why no disk:\n" + self.run(
                        "lsblk -o NAME,SIZE,TYPE,RO,FSTYPE,MOUNTPOINTS; loginctl list-sessions --no-legend; "
                        "journalctl -b --no-pager -o short-monotonic | grep -iE 'repart|sysinstall|candidate|eligible|gnome-setup' "
                        "| tail -n 60; echo '== gdm/shell'; journalctl -b --no-pager -o short-monotonic -u gdm "
                        "| tail -n 20; journalctl -b --no-pager -o short-monotonic _COMM=gnome-shell | tail -n 20", timeout=300))
                    self.shot("fail-no-disk", "FAILURE: gnome-setup lists no usable disk")
                    raise Fail("gnome-setup found no usable disk")
                row = row_containing(nodes, want_row)
                if row is None:
                    log(f"  no disk row showing {want_row!r} yet")
                elif not picked or now - since > 20:
                    if not picked:
                        self.shot("setup-disk-target", f"Select a Disk lists the {want_row} target")
                    if row.get("ext") and row["ext"][2] > 5 and row["ext"][3] > 5:
                        self.click_node(nodes, row)
                    elif not self.focus_and_activate(user, app, want_row):
                        raise Fail(f"could not select the {want_row} disk row by pointer or keyboard")
                    picked = True
            elif page == "erase":
                if not picked:
                    raise Fail("an erase confirmation appeared before the target disk was picked")
                go = button(nodes, "Erase and Install")
                if go is not None:
                    self.shot("setup-erase-confirm", "Erase Disk and Install? names the target disk")
                    self.act(user, app, "Erase and Install", go["role"])
                    self.install_started = time.time()
            elif page == "progress":
                if now - last_progress_shot > 300:
                    last_progress_shot = now
                    self.shot("setup-progress", "Installation in progress")
                    log(self.run("journalctl -b --no-pager -o short-monotonic --since=-305s "
                                 "| grep -iE 'repart|sysinstall|cryptsetup|btrfs' | tail -n 15; "
                                 "ps -eo etime,stat,wchan:24,args | grep -E 'systemd-(repart|sysinstall)' | grep -v grep"))
            elif page == "recovery-key":
                key = next((canon(n["name"] or n["text"]) for n in nodes
                            if KEY_RE.fullmatch(canon(n["name"] or n["text"]))), None)
                if key and not self.recovery_key:
                    self.recovery_key = key
                    (self.work / "recovery-key.txt").write_text(key + "\n")
                    self.shot("setup-recovery-key", "Back Up Recovery Key shows a systemd-cryptenroll recovery key")
                box = named(nodes, "I backed up my recovery key")
                if box is not None and "checked" not in box["states"]:
                    self.act(user, app, "I backed up my recovery key", box["role"])
                elif button(nodes, "Done") is not None:
                    self.act(user, app, "Done", button(nodes, "Done")["role"])
            elif page == "done":
                if not self.recovery_key:
                    raise Fail("Installation Complete without a recovery key")
                self.shot("setup-done", "Installation Complete!")
                log(self.run("lsblk -o NAME,SIZE,TYPE,FSTYPE,PARTLABEL /dev/disk/by-id/virtio-" + TARGET_SERIAL))
                self.act(user, app, "Reboot")
                end = time.time() + 300
                while self.alive() and time.time() < end:
                    time.sleep(3)
                if self.alive():
                    raise Fail("Reboot on Installation Complete did not restart the machine")
                self.stop()
                return
            time.sleep(2)
        raise Fail("gnome-setup did not finish the installation in time")

    # ── stage 2: installed system ──
    def installed(self) -> None:
        log("=== Stage 2: remove the medium; boot the installed disk")
        start = time.time()
        self.start("installed", ["-drive", f"if=none,id=target,format=raw,file={self.target}",
                                 "-device", f"virtio-blk-pci,drive=target,serial={TARGET_SERIAL},bootindex=1"])
        time.sleep(20)
        self.shot("installed-boot", "Installed disk boots from its own ESP")
        # The agent runs only in the unlocked system: if the TPM did not unlock
        # the root, the boot waits at the passphrase prompt and this times out.
        try:
            self.wait_agent(900)
        except Fail:
            self.shot("fail-unlock", "FAILURE: the installed system never came up (passphrase prompt?)")
            raise Fail("the installed system did not come up: TPM unlock or boot failed (see screenshot)")
        self.shot("installed-unlocked", "Root unlocked by the TPM without a passphrase prompt")
        self.install_atspi()
        self.results["installed boot (TPM unlock)"] = f"pass ({int(time.time() - start)} s)"
        start = time.time()
        self.initial_setup()
        self.results["first-boot setup and login"] = f"pass ({int(time.time() - start)} s)"
        self.desktop()
        self.system_checks()

    def initial_setup(self) -> None:
        find = ("ps -eo uid=,args= | awk '{u=$1; $1=\"\"; if ($0 ~ /\\/gnome-initial-setup( |$)/) {print u; exit}}' "
                "| xargs -r id -nu")
        gis_user = ""
        end = time.time() + 600
        while not gis_user and time.time() < end:
            gis_user = self.run(find).strip()
            if not gis_user:
                time.sleep(5)
        if not gis_user:
            self.shot("fail-no-initial-setup", "FAILURE: gnome-initial-setup never started")
            raise Fail("gnome-initial-setup did not start on first boot")
        log(f"  gnome-initial-setup runs as {gis_user}")
        self.wait_app(gis_user, GIS_APP)
        time.sleep(5)
        self.maximize(gis_user, GIS_APP)
        previous = None
        for step in range(25):
            nodes = self.snapshot(gis_user, GIS_APP)
            (self.work / f"atspi-gis-{step:02d}.json").write_text(json.dumps(nodes, indent=1))
            heading = next((n["name"] or n["text"] for n in nodes if n["role"] == "heading"), "") or f"page {step}"
            log(f"  initial setup page {step}: {heading!r}")
            entries = [n for n in nodes if n["role"] in ("text", "entry", "password text") and "editable" in n["states"]]
            pw = [n for n in entries if n["role"] == "password text"]
            txt = [n for n in entries if n["role"] != "password text"]
            if pw:
                for n in pw[:2]:
                    self.fill(gis_user, GIS_APP, n, PASSWORD)
            elif has_text(nodes, "Full Name"):
                if txt:
                    self.fill(gis_user, GIS_APP, txt[0], USER_FULL)
                if len(txt) > 1:
                    self.fill(gis_user, GIS_APP, txt[1], USER)
            elif txt and has_text(nodes, TIMEZONE_SEARCH_HINT) and next_button(nodes) is None:
                self.fill(gis_user, GIS_APP, txt[0], TIMEZONE_CITY)
                time.sleep(3)
                self.key("down")
                self.key("ret")
                time.sleep(3)
            time.sleep(1)
            self.shot(f"initial-setup-{slug(heading)}", f"gnome-initial-setup: {heading}")
            nodes = self.snapshot(gis_user, GIS_APP)
            start_using = next((n for n in nodes if norm(n["name"]).startswith("start using")
                                and "sensitive" in n["states"]), None)
            if start_using is not None:
                self.act(gis_user, GIS_APP, start_using["name"], start_using["role"])
                break
            nxt = next_button(nodes)
            if nxt is None:
                raise Fail(f"initial setup page {heading!r}: no sensitive Next or Skip")
            sig = page_sig(nodes)
            self.act(gis_user, GIS_APP, nxt["name"], nxt["role"])
            for _ in range(30):
                time.sleep(2)
                after = self.snapshot(gis_user, GIS_APP)
                if not after or page_sig(after) != sig:
                    break
            previous = heading
        else:
            raise Fail(f"initial setup did not finish in 25 pages (last {previous!r})")
        end = time.time() + 300
        while time.time() < end:
            if "up" in self.run(f"pgrep -u {USER} -x gnome-shell >/dev/null && echo up"):
                time.sleep(20)
                return
            time.sleep(5)
        # gnome-initial-setup can hand over to the GDM greeter instead of a session.
        self.shot("login-greeter", f"GDM greeter offers {USER_FULL}")
        self.key("ret")
        time.sleep(3)
        self.type(PASSWORD, enter=True)
        end = time.time() + 300
        while time.time() < end:
            if "up" in self.run(f"pgrep -u {USER} -x gnome-shell >/dev/null && echo up"):
                time.sleep(20)
                return
            time.sleep(5)
        self.shot("fail-no-session", f"FAILURE: no GNOME session for {USER}")
        raise Fail(f"no GNOME session for {USER} after initial setup")

    def desktop(self) -> None:
        self.key("esc")
        time.sleep(3)
        self.shot("desktop", f"{USER_FULL}'s GNOME desktop on the installed system")
        apps = self.run("flatpak list --system --app --columns=application").split()
        pick = next((a for a in self.args.open_apps if a in apps), apps[0] if apps else None)
        if pick is None:
            raise Fail("no Flatpak apps on the installed system")
        log(f"  opening {pick}")
        before = self.atspi_apps(USER)
        self.run(f"setsid -f flatpak run {pick} >/tmp/e2e-app.log 2>&1 < /dev/null", user=USER)
        end = time.time() + 120
        new: set[str] = set()
        while time.time() < end and not new:
            time.sleep(5)
            new = self.atspi_apps(USER) - before
        if not new:
            log(self.run(f"cat /tmp/e2e-app.log; pgrep -a -u {USER} bwrap", user=USER))
            self.shot("fail-app", f"FAILURE: {pick} did not open a window")
            self.require_shell()
            raise Fail(f"{pick} did not open a window")
        log(f"  {pick} is on the accessibility bus as {sorted(new)}")
        time.sleep(5)
        self.shot(f"app-{slug(pick)}", f"Bundled Flatpak app {pick} opened from the desktop session (offline)")
        self.results[f"open {pick}"] = "pass"

    def require_shell(self) -> None:
        """Fail with the reason, and keep the Shell's stacks, when the desktop is frozen."""
        if SHELL_TIMED_OUT not in self.run(SHELL_PING, user=USER):
            return
        try:
            (self.work / "shell-stacks.txt").write_text(self.run(SHELL_STACKS, timeout=300))
        except (Fail, OSError) as e:
            log(f"  could not collect the Shell's stacks: {e}")
        raise Fail("the desktop is frozen: GNOME Shell does not answer on D-Bus (shell-stacks.txt)")

    def system_checks(self) -> None:
        script = medium.CHECK_SCRIPT % {"flatpaks": self.args.flatpaks}
        script = script.replace("systemctl poweroff --no-block\n", "").replace("exec > >(", "true || exec > >(")
        out = self.run(f"echo {base64.b64encode(script.encode()).decode()} | base64 -d | bash", timeout=900)
        (self.work / "installed-checks.txt").write_text(out)
        log("\n".join("  " + line for line in out.splitlines() if line.startswith("E2E")))
        if "E2E_INSTALLED_OK" not in out:
            raise Fail("installed system checks failed (installed-checks.txt)")
        self.results["installed system checks"] = "pass"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--iso", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--boot-as", choices=("usb", "cdrom"), default="usb")
    parser.add_argument("--flatpaks", type=int, default=1, help="minimum Flatpak apps on the installed system")
    parser.add_argument("--open-apps", nargs="*", default=["org.gnome.TextEditor", "org.gnome.Calculator",
                                                            "org.mozilla.firefox"],
                        help="first of these installed is opened on the new desktop")
    parser.add_argument("--target-size", default="64G")
    parser.add_argument("--ram", type=int, default=8192)
    parser.add_argument("--cpus", type=int, default=4)
    parser.add_argument("--accel", choices=("kvm", "tcg"), default="kvm")
    parser.add_argument("--live-timeout", type=int, default=1200)
    parser.add_argument("--install-timeout", type=int, default=4200)
    args = parser.parse_args()
    h = Harness(args)
    h.work.mkdir(parents=True, exist_ok=True)
    _, varstore = medium.firmware()
    shutil.copy(varstore, h.work / "vars.fd")
    h.target.unlink(missing_ok=True)
    subprocess.run(["truncate", "-s", args.target_size, str(h.target)], check=True)
    status = 0
    try:
        h.live()
        h.installed()
    except Fail as e:
        log(f"FAIL: {e}")
        h.results["failure"] = str(e)
        status = 1
    finally:
        if any(v.startswith("FAIL") for v in h.results.values()):
            status = 1
        h.stop(timeout=30)
        (h.work / "results.json").write_text(json.dumps(h.results, indent=2) + "\n")
        print(json.dumps(h.results, indent=2), flush=True)
    return status


if __name__ == "__main__":
    sys.exit(main())
