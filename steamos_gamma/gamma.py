#!/usr/bin/python3 -ISB
"""Adjust SDR gamma through Gamescope's Wayland control interface.

Run on SteamOS as the logged-in user.

    ./steamos_gamma/gamma.py status
    ./steamos_gamma/gamma.py 1.2
    ./steamos_gamma/gamma.py reset

1.0 is neutral. Higher values brighten midtones, lower values darken them.
Existing X11 color tables block adjustments. Reset can clear an older
helper's selection before the first Wayland adjustment.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
from typing import NamedTuple


LOOK = "GAMESCOPE_COLOR_LOOK_G22"
PQ = "GAMESCOPE_COLOR_LOOK_PQ"
DIRECT = "_STEAMOS_GAMMA_WAYLAND_LOOK"
SERVER = "GAMESCOPE_XWAYLAND_SERVER_ID"
KEYBOARD_MANAGER = "gamescope_action_binding_manager"
FOCUS = "GAMESCOPE_FOCUSED_APP"
SIZE = 33
MIN_GAMMA = 0.1
MAX_GAMMA = 10.0
WHITE = "GAMESCOPE_DISPLAY_VIRTUAL_WHITE"
GAMUT = "GAMESCOPE_COLOR_SDR_GAMUT_WIDENESS"
NIGHT = "GAMESCOPE_COLOR_NIGHT_MODE"
HDR = "GAMESCOPE_HDR_OUTPUT_FEEDBACK"
DISABLED = "GAMESCOPE_COLOR_MANAGEMENT_DISABLE"
OVERRIDES = ("GAMESCOPE_COLOR_3DLUT_OVERRIDE", "GAMESCOPE_COLOR_SHAPERLUT_OVERRIDE")


def xprop(display, *args):
    # Always address the local Xwayland server, even with SSH X11 forwarding.
    try:
        return subprocess.run(
            ["/usr/bin/xprop", "-display", display, "-root", *args],
            capture_output=True, text=True, timeout=3, check=True,
            env=dict(os.environ, LC_ALL="C"),
        ).stdout
    except FileNotFoundError:
        raise RuntimeError("The target needs the SteamOS copy of /usr/bin/xprop.")


def read_look(line, name=LOOK):
    # Ask xprop for decimal bytes (8c) to avoid quoting/escaping paths.
    # The X11 color atoms are only conflict checks. They need not exist.
    if line.startswith(name + ":") and ("not found." in line or "no such atom" in line):
        return None
    match = re.fullmatch(rf"{name}\((STRING|UTF8_STRING)\) = ([0-9, ]*)", line)
    if not match:
        raise RuntimeError(f"Cannot read {name} safely: {line}")
    raw = bytes(int(n) for n in match[2].split(",") if n.strip()).rstrip(b"\0")
    if not raw:
        return None
    return ["8s" if match[1] == "STRING" else "8u", os.fsdecode(raw)]


def local_displays():
    sockets = Path("/tmp/.X11-unix").glob("X[0-9]*")
    numbers = {0, 1} | {int(p.name[1:]) for p in sockets if p.name[1:].isdigit()}
    return [f":{n}" for n in sorted(numbers)]


def find_gamescope(requested):
    displays = [requested] if requested else local_displays()
    matches = []
    errors = []
    pq = False
    for display in displays:
        try:
            output = xprop(display, SERVER, FOCUS, "8c", PQ, "8c", DIRECT, "8c", LOOK)
        except subprocess.CalledProcessError as exc:
            errors.append(f"{display} {exc.stderr.strip()}")
            continue
        except subprocess.TimeoutExpired:
            errors.append(f"{display} timed out")
            continue
        if not re.search(rf"^({SERVER}|{FOCUS})\(CARDINAL\)", output, re.M):
            errors.append(f"{display} is not Gamescope")
            continue
        hdr, marker, line = output.splitlines()[-3:]
        look = read_look(line)
        direct = read_look(marker, DIRECT)
        # Wayland set_look replaces both slots. Preserve visible custom PQ
        # looks, even when Steam put one on a different Xwayland server.
        try:
            pq |= bool(read_look(hdr, PQ))
        except (ValueError, RuntimeError):
            pq = True  # Fail safely on an unreadable property.
        # Prefer the server already holding a look, then Steam's main server.
        primary = f"{FOCUS}(CARDINAL)" in output or f"{SERVER}(CARDINAL) = 0\n" in output
        matches.append((display, look, primary, direct))
    if not matches:
        raise RuntimeError(
            "No compatible Gamescope display. Run in Game Mode as the logged-in user.\n" + "\n".join(errors)
        )
    if sum(bool(m[1]) for m in matches) > 1 or sum(bool(m[3]) for m in matches) > 1:
        raise RuntimeError("Multiple displays have SDR looks. Select one with --display :N.")
    # A real G22 property takes precedence if another tool took over.
    display, look, _, direct = max(matches, key=lambda m: (bool(m[1]), bool(m[3]), m[2]))
    return display, look or direct, bool(direct and not look), pq


def write_cube(path, gamma, previous):
    curve = [f"{(i / (SIZE - 1)) ** (1 / gamma):.8f}" for i in range(SIZE)]
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Keep the original look with the LUT across SSH invocations. Gamescope
    # ignores comments before LUT_3D_SIZE and expects red to change fastest.
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        draft = Path(tmp) / path.name
        with draft.open("w") as out:
            out.write("# " + json.dumps({"gamma": gamma, "previous": previous}) + "\n")
            out.write(f"LUT_3D_SIZE {SIZE}\n")
            for b in curve:
                out.write("".join(f"{r} {g} {b}\n" for g in curve for r in curve))
        draft.replace(path)


def runtime_dir():
    # SSH logins do not always export XDG_RUNTIME_DIR.
    root = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    if not root.is_dir():
        root = Path.home() / ".cache"
    return root / "steamos-gamma"


def legacy_path(display):
    return Path.home() / ".cache" / "steamdeck-gamma" / f"display-{display[1:]}.cube"


def manual_path(display):
    return runtime_dir() / f"manual-{display[1:]}.cube"


def slider_dir(display, trial=False):
    prefix = "trial" if trial else "display"
    return runtime_dir() / f"{prefix}-{display[1:]}"


def clear_slider_cache():
    """Uninstall only the service's own generated curves, never legacy files."""
    for folder in runtime_dir().glob("display-*"):
        if folder.is_symlink() or not re.fullmatch(r"display-[0-9]+", folder.name):
            continue
        for path in folder.glob("*.cube"):
            if (path.is_symlink() or not path.is_file()
                    or not re.fullmatch(r"[0-9]+[.][0-9]{2}[.]cube", path.name)):
                continue
            try:
                value, _ = read_cube(path)
            except (OSError, ValueError):
                continue
            if path.name == f"{value:.2f}.cube":
                path.unlink()
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()


def read_cube(path):
    with path.open() as cube:
        header = cube.readline()
    try:
        state = json.loads(header.removeprefix("# "))
        value, previous = float(state["gamma"]), state["previous"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"Invalid gamma metadata in {path}") from exc
    if not MIN_GAMMA <= value <= MAX_GAMMA or not (
        previous is None or (isinstance(previous, list) and len(previous) == 2
                             and previous[0] in ("8s", "8u") and isinstance(previous[1], str))
    ):
        raise ValueError(f"Invalid gamma metadata in {path}")
    return value, previous


class State(NamedTuple):
    display: str
    look: list | None
    owner: str | None
    value: float
    previous: list | None
    wayland: bool = False
    pq: bool = False

    def describe(self):
        if self.owner == "missing":
            return "missing SDR gamma file"
        if self.owner:
            return f"SDR gamma {self.value:g}" + (" (Wayland)" if self.wayland else " (xprop)")
        return f"other SDR look {self.look[1]}" if self.look else "no SDR look"


def curve_owner(display, look):
    if look and look[0] == "8s":
        path = Path(look[1])
        if path == legacy_path(display):
            return "legacy"
        if path == manual_path(display):
            return "manual"
        if re.fullmatch(r"[0-9]+[.][0-9]{2}[.]cube", path.name):
            if path.parent == slider_dir(display):
                return "slider"
            elif path.parent == slider_dir(display, trial=True):
                return "trial"


def inspect_display(display=None):
    display, look, wayland, pq = find_gamescope(display)
    owner = curve_owner(display, look)
    if owner:
        path = Path(look[1])
        if not path.is_file():
            return State(display, look, "missing", 1.0, None, wayland, pq)
        value, previous = read_cube(path)
        return State(display, look, owner, value, previous, wayland, pq)
    if wayland:
        raise RuntimeError(f"Unrecognized Wayland gamma marker on {display}.")
    return State(display, look, None, 1.0, look, False, pq)


def reset_target(path, previous):
    # An interrupted trial may point back to the exact file the next live
    # step or manual command is about to reuse. Keep its original reset
    # target before replacing the file, avoiding a reference to itself.
    if previous != ["8s", str(path)]:
        return previous
    if not path.is_file():
        return None
    _, original = read_cube(path)
    return original if original != previous else None


def set_marker(display, target):
    """Track our session on the X root. Gamescope ignores this private property."""
    if target is None:
        xprop(display, "-remove", DIRECT)
    else:
        xprop(display, "-f", DIRECT, "8s", "-set", DIRECT, target[1])
    if read_look(xprop(display, "8c", DIRECT).splitlines()[-1], DIRECT) != target:
        raise RuntimeError(f"{display} did not retain the Wayland gamma marker")


def peer_pid(sock):
    pid, uid, _ = struct.unpack("=3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return pid if uid == os.getuid() else None


def xwayland_pid(display):
    # Gamescope creates the X listening sockets before spawning Xwayland.
    # Their Linux peer credentials identify the owning compositor.
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(1)
        sock.connect("/tmp/.X11-unix/X" + display[1:])
        return peer_pid(sock)


def check_sibling_displays(display):
    # --display selects an X root, but a Wayland write affects the whole
    # compositor. Check its other roots without involving nested Gamescopes.
    pid = xwayland_pid(display)
    if pid is None:
        raise UnsupportedLook(f"Cannot identify the compositor for {display}.")
    for other in local_displays():
        if other == display:
            continue
        try:
            if xwayland_pid(other) != pid:
                continue
        except (FileNotFoundError, ConnectionRefusedError):
            continue
        _, look, _, pq = find_gamescope(other)
        if look or pq:
            raise UnsupportedLook(f"A color table on {other} shares the same Gamescope session.")


def words(*values):
    return struct.pack(f"={len(values)}I", *values)


def request(obj, opcode, data=b""):
    return words(obj, ((8 + len(data)) << 16) | opcode) + data


class UnsupportedLook(RuntimeError):
    """This compositor cannot receive lookup tables over Wayland."""


def wayland_string(value):
    data = value.encode() + b"\0"
    return words(len(data)) + data + b"\0" * (-len(data) % 4)


class WaylandClient:
    """Bind one Gamescope interface on a fresh socket without generated bindings."""

    def __init__(self, sock):
        self.sock = sock
        self.deadline = time.monotonic() + 2
        # Object ids: display 1, registry 2, sync callback 3, bound interface 4.
        self.globals = {}
        sock.sendall(request(1, 1, words(2)))  # get_registry
        for obj, opcode, data in self.roundtrip(3):
            if (obj, opcode) == (2, 0) and len(data) >= 12:  # registry.global
                number, length = struct.unpack_from("=II", data)
                name = data[8:8 + length]
                if length <= len(data) - 12 and name.endswith(b"\0"):
                    interface = name[:-1].decode("ascii", "replace")
                    self.globals[interface] = number, struct.unpack_from("=I", data, -4)[0]

    def bind(self, interface, version):
        name, available = self.globals.get(interface, (None, 0))
        if available < version:
            return False
        message = words(name) + wayland_string(interface) + words(version, 4)
        self.sock.sendall(request(2, 0, message))
        return True

    def read(self, size):
        data = bytearray()
        while len(data) < size:
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("Gamescope Wayland response timed out.")
            self.sock.settimeout(left)
            part = self.sock.recv(size - len(data))
            if not part:
                raise ConnectionError("Gamescope closed the Wayland connection.")
            data.extend(part)
        return data

    def event(self):
        obj, header = struct.unpack("=II", self.read(8))
        size, opcode = header >> 16, header & 0xffff
        if size < 8 or size % 4:
            raise RuntimeError("Invalid Wayland event length.")
        data = self.read(size - 8)
        if (obj, opcode) == (1, 0):  # wl_display.error
            raise RuntimeError("Gamescope rejected a Wayland request.")
        return obj, opcode, data

    def roundtrip(self, callback):
        self.sock.sendall(request(1, 0, words(callback)))
        while True:
            obj, opcode, data = self.event()
            if (obj, opcode) == (callback, 0):
                return
            yield obj, opcode, data


class WaylandLook(WaylandClient):
    """One short connection for gamescope_control v5."""

    def __init__(self, sock):
        super().__init__(sock)
        if not self.bind("gamescope_control", 5):
            raise UnsupportedLook("Wayland gamma requires gamescope_control v5 or newer.")
        self.version = self.globals["gamescope_control"][1]
        supported = False
        for obj, opcode, data in self.roundtrip(5):
            if (obj, opcode) == (4, 0) and len(data) == 12:  # feature_support
                feature, version, _ = struct.unpack("=III", data)
                if feature == 6 and version >= 1:  # GAMESCOPE_CONTROL_FEATURE_LOOK
                    supported = True
        if not supported:
            raise UnsupportedLook("Gamescope did not advertise Wayland look support.")

    def apply(self, curve):
        # gamescope-control.xml: opcode 4, two fds and flags. An empty stream
        # means no PQ look. Both streams are closed by Gamescope after parsing.
        message = request(4, 4, words(0))
        with open(os.devnull, "rb") as empty:
            fds = struct.pack("=ii", curve.fileno(), empty.fileno())
            sent = self.sock.sendmsg([message], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, fds)])
            if not sent:
                raise ConnectionError("Failed to send the gamma curve to Gamescope.")
            if sent < len(message):
                self.sock.sendall(message[sent:])
        self.finish()

    def unset(self):
        # gamescope_control.unset_look is request 5 in version 5.
        self.sock.sendall(request(4, 5))
        self.finish()

    def finish(self):
        # Wait until Gamescope has handled the request before disconnecting.
        for _ in self.roundtrip(6):
            pass


def wayland_control(state):
    """Open the Wayland control belonging to this Game Mode session."""
    # set_look and unset_look both replace the SDR and PQ slots.
    if state.look and not state.wayland:
        if state.owner and state.previous:
            raise UnsupportedLook("An older setting saved an X11 look. Use the original helper to restore it "
                                  "or start a new Game Mode session.")
        if state.owner:
            raise UnsupportedLook("An older gamma setting is active. Run reset or start a new Game Mode session.")
        raise UnsupportedLook("An X11 SDR look is active. Remove it before using Wayland gamma.")
    if state.pq:
        raise UnsupportedLook("The X11 HDR look is occupied or unreadable. Leaving both color tables alone.")
    return connect_wayland(state.display)


@contextmanager
def connect_wayland(display):
    with gamescope_socket(display) as sock:
        yield WaylandLook(sock)


@contextmanager
def gamescope_socket(display):
    # SSH and the user manager may not export GAMESCOPE_WAYLAND_DISPLAY.
    # Match the actual compositor instead of guessing gamescope-0.
    for path in runtime_dir().parent.glob("gamescope-[0-9]*"):
        if not path.name.removeprefix("gamescope-").isdigit() or not path.is_socket():
            continue
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(1)
            try:
                sock.connect(str(path))
            except (FileNotFoundError, ConnectionRefusedError, PermissionError):
                continue
            pid = peer_pid(sock)
            if pid is None or pid != xwayland_pid(display):
                continue
            yield sock
            return
    raise UnsupportedLook(f"No matching Gamescope Wayland socket for {display}.")


def wayland_info(state, keyboard=False):
    """Check capabilities without sending a color request."""
    with wayland_control(state) as control:
        info = f"Wayland file descriptors (gamescope_control v{control.version})"
        if keyboard:
            supported = KEYBOARD_MANAGER in control.globals
            info += "\nGamescope keyboard shortcuts " + ("supported" if supported else "unavailable")
        return info


def clear_direct(state):
    with wayland_control(state) as control:
        control.unset()
    set_marker(state.display, None)


def apply_curve(control, state, target):
    if not curve_owner(state.display, target):
        raise RuntimeError("Refusing to send a foreign file to Gamescope.")
    path = Path(target[1])
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"Expected a local gamma curve at {path}.")
    # Gamescope has no Wayland look readback. Record ownership before the
    # handoff so even a disconnected client can recover via reset.
    with path.open("rb") as curve:
        set_marker(state.display, target)
        try:
            control.apply(curve)
        except (OSError, RuntimeError):
            # A disconnect after sendmsg can leave the outcome unknown.
            # Trials recover in finish(). Otherwise clear via Wayland only
            # if we still own the look. Keep the marker if recovery fails.
            current = inspect_display()
            if (current.display == state.display and current.wayland
                    and current.look == target and current.owner != "trial"):
                clear_direct(current)
            raise


def reset(state):
    if not state.owner:
        return f"{state.describe()}, nothing to reset"
    if not state.wayland:
        # One-time cleanup of a pre-Wayland installation. Never point
        # Gamescope's filename loader at a file, even during recovery.
        if state.previous:
            raise RuntimeError("This older setting saved an X11 look. Use the original helper to restore it "
                               "or start a new Game Mode session.")
        xprop(state.display, "-remove", LOOK)
        if read_look(xprop(state.display, "8c", LOOK).splitlines()[-1]):
            raise RuntimeError("Could not clear the older gamma setting.")
    elif state.previous:
        # A trial may have started on another of our Wayland curves.
        with wayland_control(state) as control:
            apply_curve(control, state, state.previous)
    else:
        clear_direct(state)
    if state.owner in ("legacy", "manual"):
        Path(state.look[1]).unlink(missing_ok=True)
    return f"restored {state.previous[1]}" if state.previous else "cleared SDR look"


class Slider:
    """Keep the original gamma.py cache intact and reuse curves between steps."""

    def __init__(self, trial=False):
        self.trial = trial
        self.trial_start = None
        self.last = None
        self.value = 1.0
        self.files = set()

    def step(self, direction):
        # Gamescope can restart on a different X display. Only a trial is
        # bound to the original display, since it must restore that look.
        state = inspect_display()
        if state.owner == "missing":
            raise RuntimeError("Missing gamma file. Run reset before adjusting.")
        if self.trial_start and (state.display != self.trial_start.display or state.look != self.last):
            raise RuntimeError("The SDR look changed elsewhere. Leaving it alone.")
        value = next_value(state.value, direction)
        if value == state.value:
            self.value = value
            return None
        # Check the compositor before touching cached files or trial state.
        with wayland_control(state) as control:
            previous = state.previous
            if self.trial:
                if self.trial_start is None:
                    self.trial_start = state
                start = self.trial_start
                previous = start.look if start.owner != "trial" else start.previous
            path = slider_dir(state.display, self.trial) / f"{value:.2f}.cube"
            previous = reset_target(path, previous)
            if not path.is_file() or read_cube(path) != (value, previous):
                write_cube(path, value, previous)
            target = ["8s", str(path)]
            if self.trial:
                self.files.add(path)
                self.last = target
            apply_curve(control, state, target)
        self.value = value
        return value

    def finish(self):
        if not self.trial or not self.files:
            return
        state = inspect_display()
        current = Path(state.look[1]) if state.look else None
        restored = (state.wayland and state.display == self.trial_start.display and state.owner == "trial"
                    and current in self.files)
        if restored:
            # The header also covers an interrupted write between two steps.
            reset(state)
        elif state.look and not state.wayland:
            # An X11 tool took over. Drop only the superseded trial marker,
            # so removing that tool's look later cannot revive this trial.
            display = self.trial_start.display
            marker = read_look(xprop(display, "8c", DIRECT).splitlines()[-1], DIRECT)
            if marker and Path(marker[1]) in self.files:
                set_marker(display, None)
        for path in self.files:
            if restored or path != current:
                path.unlink(missing_ok=True)
        folder = slider_dir(self.trial_start.display, trial=True)
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
        if restored:
            # Cleanup must complete even if the SSH output pipe is gone.
            print("Trial ended. Restored the previous SDR look.", flush=True)


def next_value(value, direction):
    # Allow an existing manual value outside the slider range to walk back in.
    low, high = min(0.5, value), max(2.0, value)
    if (direction > 0 and value >= high) or (direction < 0 and value <= low):
        return value
    return max(low, min(high, round(value + 0.05 * direction, 2)))


def color_info(display):
    """Read the compositor's settings. No display controls are written here."""
    data = xprop(display, WHITE, GAMUT, NIGHT, HDR, DISABLED, *OVERRIDES)
    props = dict(re.findall(r"^(\w+)\(\w+\) = (.*)$", data, re.M))
    for prop, label, count in ((WHITE, "White point (xy)", 2), (GAMUT, "SDR gamut", 1),
                               (NIGHT, "Night Mode amount", 1)):
        if prop not in props:
            continue
        try:
            bits = props[prop].split(",")[:count]
            values = [struct.unpack("=f", struct.pack("=I", int(v)))[0] for v in bits]
            yield label + " " + ", ".join(f"{v:.5g}" for v in values)
        except (ValueError, struct.error):
            yield label + " unknown"
    if HDR in props:
        yield "HDR output on (gamma affects SDR content only)" if props[HDR] == "1" else "HDR output off"
    if props.get(DISABLED) == "1":
        yield "Warning: Gamescope color management is disabled."
    if all(props.get(name, "").strip('"') for name in OVERRIDES):
        yield "Warning: a pair of LUT overrides may bypass the SDR look."


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("value", help=f"gamma from {MIN_GAMMA} to {MAX_GAMMA}, status or reset")
    parser.add_argument("--display", help="select a local Gamescope display, e.g. :1")
    args = parser.parse_args()
    if args.display and not re.fullmatch(r":[0-9]+", args.display):
        parser.error("use a local display such as :1")
    if args.value not in ("status", "reset"):
        try:
            gamma = float(args.value)
        except ValueError:
            parser.error("expected a number, status or reset")
        if not MIN_GAMMA <= gamma <= MAX_GAMMA:
            parser.error(f"gamma must be between {MIN_GAMMA} and {MAX_GAMMA}")

    state = inspect_display(args.display)
    if args.display and (state.wayland or not state.look) and args.value != "status":
        check_sibling_displays(state.display)
    if state.owner == "missing":
        print("Cached LUT missing. The previous look cannot be recovered.", file=sys.stderr)
    if args.value == "status":
        print(f"Gamescope {state.display} — {state.describe()}", flush=True)
        print(wayland_info(state))
        return
    elif args.value == "reset":
        message = reset(state)
    else:
        with wayland_control(state) as control:
            path = manual_path(state.display)
            write_cube(path, gamma, reset_target(path, state.previous))
            apply_curve(control, state, ["8s", str(path)])
        message = f"set SDR gamma to {gamma:g}"
    print(f"Gamescope {state.display} — {message}")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(f"xprop failed: {exc.stderr.strip()}")
    except (OSError, RuntimeError, subprocess.TimeoutExpired, ValueError) as exc:
        sys.exit(f"gamma: {exc}")
