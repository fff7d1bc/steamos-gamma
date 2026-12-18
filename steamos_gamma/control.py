"""Handle controller reports and optional Gamescope keyboard shortcuts."""

from contextlib import contextmanager, nullcontext
import fcntl
import os
from pathlib import Path
import re
import select
import signal
import struct
import sys
import time

from . import chord, gamma, hud, shortcuts


def steam_devices():
    """Only share devices already opened by Steam.

    Opening the first hidraw client can affect hid-steam's emulated input
    devices. Don't probe unrelated hardware or change device permissions.
    """
    nodes = set()
    for path in Path("/sys/class/hidraw").glob("hidraw*"):
        try:
            info = (path / "device/uevent").read_text()
        except OSError:
            continue
        if re.search(r"^HID_ID=\w+:0*28DE:0*(?:1205|1304)$", info, re.M | re.I):
            nodes.add("/dev/" + path.name)
    if not nodes:
        return {}
    held = {}
    for comm in Path("/proc").glob("[0-9]*/comm"):
        try:
            if comm.stat().st_uid != os.getuid() or comm.read_text().strip() != "steam":
                continue
            for entry in (comm.parent / "fd").iterdir():
                try:
                    name = os.readlink(entry)
                    if name in nodes:
                        held[name] = int(comm.parent.name)
                except OSError:
                    pass
        except (OSError, UnicodeError):
            continue
    return held


def controller_input(wake=None, deadline=float("inf")):
    # The Puck exposes several interfaces. The connected pad can show up on
    # any one of them. Only the first interface sending state reports wins.
    files = {}
    owners = steam_devices()
    try:
        for name in sorted(owners):
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK)
                files[fd] = name
            except OSError as exc:
                print(exc, file=sys.stderr)
        end = min(deadline, time.monotonic() + 1)
        while files and (remaining := end - time.monotonic()) > 0:
            sources = list(files)
            if wake is not None:
                sources.append(wake)
            for fd in select.select(sources, [], [], remaining)[0]:
                if fd is wake:
                    return None  # Handle the shortcut without waiting for a sleeping pad.
                try:
                    report = os.read(fd, 128)
                except BlockingIOError:
                    continue
                except OSError:
                    report = b""
                if not report:
                    os.close(fd)
                    del files[fd]
                elif is_controller_report(report):
                    print(f"Reading {files[fd]} ({len(report)} byte reports)", flush=True)
                    name = files.pop(fd)
                    return fd, name, len(report), owners[name]
    finally:
        for fd in files:
            os.close(fd)
    return None


def steam_exit_fd(pid):
    # Wake select() immediately on Steam exit so its next launch normally
    # sees the unmodified layout. Older kernels still get the owner check.
    if pid is not None and hasattr(os, "pidfd_open"):
        try:
            return os.pidfd_open(pid)
        except OSError:
            pass
    return None


def read_report(fd, owner, timeout, wake=None):
    """Return a report, the ready shortcut socket, None on timeout or b"" on disconnect."""
    sources = [source for source in (fd, owner, wake) if source is not None]
    if not sources:
        time.sleep(timeout)
        return None
    ready = select.select(sources, [], [], timeout)[0]
    if owner in ready:
        return b""
    if wake in ready:
        return wake
    if fd not in ready:
        return None
    try:
        return os.read(fd, 128)
    except BlockingIOError:
        return None
    except OSError:
        return b""


def is_controller_report(report):
    # Linux drivers/hid/hid-steam.c, Deck and Ibex state reports respectively.
    return bool(report) and (
        (len(report) == 64 and report[:3] == b"\x01\x00\x09")
        or (len(report), report[0]) in ((54, 0x42), (46, 0x45))
    )


class Gesture:
    def __init__(self, grips, trace=None):
        self.grips = grips
        self.trace = trace
        self.armed = False
        self.direction = 0
        self.repeat_at = 0

    def step(self, report, now):
        if len(report) != 64:
            if self.grips:
                held = report[4] & 4
                x = 30000 * (bool(report[2] & 0x80) - bool(report[3] & 1))
                y = 0
            else:
                held = report[2] & 0x10  # Ibex Quick Access
                x, y = struct.unpack_from("<hh", report, 10)
        elif self.grips:
            held = report[9] & 0x80  # L5
            x = 30000 * (bool(report[13] & 4) - bool(report[10] & 1))
            y = 0
        else:
            held = report[14] & 4  # Deck Quick Access
            x, y = struct.unpack_from("<hh", report, 48)
        if self.trace and not self.grips:
            self.trace.stick(held, x, y, now)
        # Use the direction of travel at full throw. A fixed Y cutoff made a
        # slight drift stop repeat until the stick went all the way to center.
        # Keep a gap before diagonals and latch true vertical motion out.
        if not held or (abs(y) > 8000 and 4 * abs(y) >= 3 * abs(x)):
            self.armed = False
        elif abs(x) < 8000 and abs(y) <= 8000:
            self.armed = True
        # A little hysteresis keeps a thumb hovering around the trigger
        # threshold from registering a string of separate flicks.
        threshold = 11000 if self.direction else 15000
        if not self.armed or abs(x) < threshold:
            self.direction = 0
            return 0
        direction = 1 if x > 0 else -1
        if direction == self.direction and now < self.repeat_at:
            return 0
        # A short stick hold should produce several steps before Steam
        # displays its long-press shortcut guide.
        delay, interval = (0.45, 0.18) if self.grips else (0.28, 0.13)
        self.repeat_at = now + (interval if direction == self.direction else delay)
        self.direction = direction
        return direction


class TrialTrace:
    """Optional terminal diagnostics. Never write brightness or log game inputs."""

    def __init__(self, root=Path("/sys/class/backlight")):
        import threading
        self.start = time.monotonic()
        self.position = None
        self.previous = None
        self.devices = sorted(root.glob("*"))
        self.last = {}
        self.done = threading.Event()
        self.worker = threading.Thread(target=self.monitor, daemon=True)

    def log(self, message):
        print(f"[+{time.monotonic() - self.start:7.3f}s] {message}", flush=True)

    def sample(self):
        for path in self.devices:
            values = []
            for name in ("brightness", "actual_brightness", "max_brightness"):
                try:
                    values.append(int((path / name).read_text()))
                except (OSError, ValueError):
                    values.append("?")
            if self.last.get(path) != values:
                self.last[path] = values
                self.log(f"{path.name} requested={values[0]} reported={values[1]} max={values[2]}")

    def monitor(self):
        # Keep sampling independently if the main loop stalls during game launch.
        try:
            while not self.done.is_set():
                self.sample()
                self.done.wait(0.1)
        except BrokenPipeError:
            return

    def __enter__(self):
        if self.devices:
            self.worker.start()
        else:
            self.log("No kernel backlight exposed")
        return self

    def __exit__(self, *_):
        self.done.set()
        if self.worker.is_alive():
            self.worker.join(timeout=0.5)

    def stick(self, held, x, y, now):
        if self.previous is not None and now - self.previous > 0.25:
            self.log(f"Gap between processed QAM reports {now - self.previous:.3f}s")
        self.previous = now if held else None
        if not held:
            if self.position is not None:
                self.log("QAM released")
                self.position = None
            return
        # Raw stick direction is evidence of motion, not an acknowledgement
        # that Steam acted on it. Do not log inputs outside the shortcut.
        horizontal = ("left" if x < 0 else "right") if abs(x) > 8000 else ""
        vertical = ("down" if y < 0 else "up") if abs(y) > 8000 else ""
        position = (horizontal + " " + vertical).strip() or "center"
        if position != self.position:
            self.log(f"QAM stick {position}")
            self.position = position


@contextmanager
def live_lock():
    root = gamma.runtime_dir()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    # A user service and a foreground trial must never double each step.
    lock = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another live gamma helper is running. Stop it before a trial.")
        yield
    finally:
        os.close(lock)


@contextmanager
def live_slider(trial, keyboard=False):
    with live_lock():
        try:
            # Confirm support before touching Steam's controller layout.
            state = gamma.inspect_display()
            print(f"Gamescope {state.display} — {state.describe()}", flush=True)
            print(gamma.wayland_info(state), flush=True)
            slider = gamma.Slider(trial)
            try:
                with shortcuts.listen(state.display) if keyboard else nullcontext() as keys:
                    yield slider, keys
            finally:
                slider.finish()
        except gamma.UnsupportedLook as exc:
            if trial:
                raise
            # A missing capability or a conflicting look needs intervention.
            # Avoid restarting the service every ten seconds.
            print(f"Wayland gamma unavailable. {exc}", file=sys.stderr)
            raise SystemExit(os.EX_CONFIG) from exc


def restore_chord():
    with live_lock():
        chord.restore_all()


def demo():
    panel = hud.Panel(hud.overlay_display())
    try:
        panel.show(1.25, False)
        time.sleep(3)
    finally:
        panel.close()


def run(*, trial, mode="chord", keyboard=False, no_hud=False, seconds=120,
        stopped=lambda: False, trace=None):
    grips = mode == "grips"
    end = time.monotonic() + seconds if trial else float("inf")
    print(f"Live trial for {seconds}s, automatic reset." if trial else "Live.",
          "Hold L5 and tap R4 (+) or R5 (-)." if grips else
          "Center the left stick, hold Quick Access (...) and move the stick left/right.", flush=True)
    fd = owner = panel = hide_at = None
    retry_hud = retry_pad = 0
    waiting = False
    value = 1.0
    try:
        # Acquire the live controller lock before recovering any saved layout.
        with (live_slider(trial, keyboard) as (slider, keys),
              (chord.SteamChord() if mode == "chord" else nullcontext()) as mapping):
            while not stopped() and (now := time.monotonic()) < end:
                if hide_at is not None and now >= hide_at:
                    # Drop the X connection too. A new Gamescope session can
                    # reuse the same display number while the bar is hidden.
                    panel.close()
                    panel = hide_at = None
                    if trace:
                        trace.log("Gamma bar hidden")
                wake = keys.sock if keys else None
                deadline = min(end, hide_at) if hide_at is not None else end
                if fd is None and (not keys or now >= retry_pad):
                    device = controller_input(wake, deadline)
                    if device:
                        fd, name, size, pid = device
                        owner = steam_exit_fd(pid)
                        if mapping:
                            mapping.connect(size)
                        waiting = False
                        gesture = Gesture(grips, trace)
                        last_report = time.monotonic()
                        check_owner = last_report + 10
                        continue
                    if not keys and not waiting:
                        print("Waiting for Steam and a connected controller.", flush=True)
                        waiting = True
                    if stopped():
                        break
                    now = time.monotonic()
                    retry_pad = now + 2
                # Release our read handle when Steam closes the device, or if
                # the pad sleeps. Reconnect in the same service on wake.
                if fd is None:
                    timeout = max(0, min(retry_pad, deadline) - now)
                    data = read_report(None, None, timeout, wake)
                elif now - last_report > 5 or (now >= check_owner and steam_devices().get(name) != pid):
                    data = b""
                else:
                    if now >= check_owner:
                        check_owner = now + 10
                    data = read_report(fd, owner, min(0.25, deadline - now), wake)
                if data is None:
                    continue
                if data is wake:
                    try:
                        direction = keys.direction()
                    except (RuntimeError, OSError) as exc:
                        print("Keyboard shortcuts disconnected.", exc, file=sys.stderr)
                        wake.close()
                        keys = None
                        continue
                elif not data:
                    if trace:
                        trace.log("Controller stream ended")
                        trace.previous = trace.position = None
                    os.close(fd)
                    fd = None
                    if owner is not None:
                        os.close(owner)
                        owner = None
                    if mapping:
                        mapping.disconnect()
                    if panel and not keys:
                        panel.close()
                        panel = hide_at = None
                    continue
                elif is_controller_report(data):
                    last_report = time.monotonic()
                    direction = gesture.step(data, last_report)
                else:
                    continue
                if not direction or time.monotonic() >= end or stopped():
                    continue
                new = slider.step(direction)
                changed = new is not None
                if not changed:
                    new = slider.value
                if not changed and new == value and hide_at is not None:
                    # Keep the limit visible while held, without repainting or
                    # applying the same curve again.
                    hide_at = time.monotonic() + 3
                    continue
                value = new
                if changed:
                    if trace:
                        trace.log(f"SDR gamma {value:.2f}")
                    else:
                        print("SDR gamma", f"{value:.2f}", flush=True)
                if no_hud or now < retry_hud:
                    continue
                try:
                    # Game Mode may start this unit before Steam has set the
                    # focus property. Connect only when there is a bar to draw.
                    if panel is None:
                        panel = hud.Panel(hud.overlay_display())
                    panel.show(value, True)
                    if trace and hide_at is None:
                        trace.log("Gamma bar shown")
                    hide_at = time.monotonic() + 3
                except (RuntimeError, OSError, AttributeError) as exc:
                    print("HUD unavailable. Gamma still works.", exc, file=sys.stderr)
                    if panel:
                        panel.close()
                    panel = hide_at = None
                    retry_hud = time.monotonic() + 10
    finally:
        if fd is not None:
            os.close(fd)
        if owner is not None:
            os.close(owner)
        if panel:
            panel.close()


def start(args):
    # Finish an in-progress write and restore the trial even on hangup.
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, stop)
    with TrialTrace() if args.trace else nullcontext() as trace:
        run(trial=args.action == "trial", seconds=args.seconds, mode=args.mode, keyboard=args.keyboard,
            no_hud=args.no_hud, trace=trace, stopped=lambda: stopping)
