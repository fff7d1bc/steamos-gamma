#!/usr/bin/python3 -ISB
"""Exercise the packaged application in a private headless Gamescope session."""

import ctypes as ct
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def private_root():
    root = Path.cwd()
    if not (root.name.startswith("gamma-check-") and root == Path.home() and
            root == Path(os.environ["XDG_RUNTIME_DIR"]) and (root / "private").exists()):
        raise RuntimeError("Expected the private test environment.")
    return root


if sys.argv[1:] == ["--child"]:
    sys.path.insert(0, str(private_root() / "steamos-gamma.pyz"))

import manage
from steamos_gamma import chord, control, gamma, hud, release
from tests.test_chord import fixture
from tests.test_control import report


def sample(path):
    """Read the middle pixel of Gamescope's rendered buffer using system Cairo."""
    cairo = ct.CDLL("/usr/lib/libcairo.so.2")
    cairo.cairo_image_surface_create_from_png.restype = ct.c_void_p
    cairo.cairo_image_surface_get_data.restype = ct.c_void_p
    for _ in range(100):
        time.sleep(0.025)
        if not path.exists():
            continue
        surface = ct.c_void_p(cairo.cairo_image_surface_create_from_png(os.fsencode(path)))
        try:
            if cairo.cairo_surface_status(surface):
                continue  # PNG still being written
            width = cairo.cairo_image_surface_get_width(surface)
            height = cairo.cairo_image_surface_get_height(surface)
            stride = cairo.cairo_image_surface_get_stride(surface)
            data = cairo.cairo_image_surface_get_data(surface)
            return tuple(ct.string_at(data + (height // 2) * stride + (width // 2) * 4, 3))
        finally:
            cairo.cairo_surface_destroy(surface)
    raise TimeoutError(f"Could not read {path}")


def screenshot(endpoint, name):
    path = Path.cwd() / f"{name}.png"
    filename = os.fsencode(path) + b"\0"
    # gamescope_control.take_screenshot, type 4 (screen_buffer). The usual
    # screenshot modes intentionally leave out the display color transform.
    encoded = gamma.words(len(filename)) + filename + b"\0" * (-len(filename) % 4)
    time.sleep(0.2)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(2)
        sock.connect(str(endpoint))
        look = gamma.WaylandLook(sock)
        sock.sendall(gamma.request(4, 2, encoded + gamma.words(4, 0)))
        list(look.roundtrip(6))
    return sample(path)


def count(pid):
    # SteamOS permits stat even when listing the compositor's fds is denied.
    time.sleep(0.15)
    size = Path(f"/proc/{pid}/fd").stat().st_size
    if not size:
        raise RuntimeError("Kernel does not report the fd count via stat.")
    return size


def compare(pid, endpoint, display):
    slider = gamma.Slider()
    initial = screenshot(endpoint, "initial")
    baseline = count(pid)
    client = count(os.getpid())
    assert initial == (128,) * 3, initial
    for _ in range(10):
        slider.step(-1)
    assert gamma.inspect_display().wayland
    dark = screenshot(endpoint, "dark")
    for repeat in range(10):
        for direction in (1, -1):
            for step in range(30):
                slider.step(direction)
                if direction == 1 and step == 19 and repeat == 0:
                    bright = screenshot(endpoint, "bright")
            assert slider.step(direction) is None
        assert count(pid) == baseline and count(os.getpid()) == client
    assert gamma.inspect_display().wayland
    assert len(list(gamma.slider_dir(display).glob("*.cube"))) == 31
    trial = gamma.Slider(trial=True)
    trial.step(1)
    trial.finish()
    assert screenshot(endpoint, "after-trial") == dark
    gamma.reset(gamma.inspect_display())
    assert screenshot(endpoint, "reset") == initial
    state = gamma.inspect_display()
    assert state.look is None and state.value == 1
    assert dark == (64,) * 3 and bright == (161,) * 3, (dark, bright)
    for server in gamma.local_displays():
        for prop in (gamma.LOOK, gamma.PQ, gamma.DIRECT):
            assert gamma.read_look(gamma.xprop(server, "8c", prop).strip(), prop) is None
    direct = count(pid) - baseline
    assert direct == 0
    print(f"610 Wayland steps, trial and reset. Extra open files {direct}.")
    print(f"Wayland at 0.50, neutral and 1.50 gave {dark}, {initial} and {bright}.")


def replay(endpoint, display, model, size, interrupt):
    """Run a live trial with synthetic input and a disposable Steam layout."""
    layout = chord.layout(model)
    layout.parent.mkdir(parents=True, exist_ok=True)
    original = fixture(model)
    layout.write_bytes(original)
    reader, writer = os.pipe()
    os.close(writer)
    packets = iter([report(size, quick=True), report(size, quick=True, x=24000)])

    def read_report(*_):
        packet = next(packets, None)
        if packet:
            return packet
        assert layout.read_bytes() == chord.with_chords(original, model)
        assert gamma.inspect_display().value == 1.05
        assert screenshot(endpoint, model) == (132,) * 3
        signal.raise_signal(interrupt)

    with (patch.object(control, "controller_input", return_value=(reader, "pad", size, None)),
          patch.object(control, "read_report", side_effect=read_report),
          patch.object(hud, "overlay_display", return_value=display),
          patch.object(hud, "Panel", wraps=hud.Panel) as panel):
        manage.execute(manage.parse_args(["trial", "--seconds", "10"]))
    panel.assert_called_once_with(display)
    assert layout.read_bytes() == original and not chord.backup(layout).exists()
    assert gamma.inspect_display().look is None
    assert screenshot(endpoint, model + "-restored") == (128,) * 3
    print(f"{model} trial restored gamma and the Steam layout after {interrupt.name}.")


def keyboard(endpoint, display):
    """Send test keystrokes only to the private Xwayland verified by child()."""
    private_root()
    x = ct.CDLL("libX11.so.6")
    xt = ct.CDLL("libXtst.so.6")
    x.XOpenDisplay.restype = ct.c_void_p
    connection = ct.c_void_p(x.XOpenDisplay(display.encode()))
    assert connection.value
    history = []
    hidden = []
    show, close = hud.Panel.show, hud.Panel.close

    def record(panel, value, live):
        show(panel, value, live)
        history.append((value, time.monotonic()))

    def hide(panel):
        close(panel)
        hidden.append(time.monotonic())

    def no_pad(*_):
        if hidden:
            assert gamma.inspect_display().value == 1.05
            assert screenshot(endpoint, "keyboard") == (132,) * 3
            signal.raise_signal(signal.SIGINT)
            return
        if history:
            return
        # Plain Left, Super_L + Left, then two Right taps with Super_R held.
        for key in (113, -113, 133, 113, -113, -133, 134, 114, -114, 114, -114, -134):
            xt.XTestFakeKeyEvent(connection, abs(key), int(key > 0), 0)
            x.XSync(connection, 0)
            time.sleep(0.03)

    try:
        with (patch.object(control, "controller_input", side_effect=no_pad),
              patch.object(hud, "overlay_display", return_value=display),
              patch.object(hud.Panel, "show", record), patch.object(hud.Panel, "close", hide)):
            manage.execute(manage.parse_args(["trial", "--keyboard", "--passive", "--seconds", "8"]))
    finally:
        x.XCloseDisplay(connection)
    assert [value for value, _ in history] == [0.95, 1.0, 1.05], history
    delay = hidden[0] - history[-1][1]
    assert 3 <= delay < 4 and len(hidden) == 1, hidden
    assert gamma.inspect_display().look is None
    assert screenshot(endpoint, "keyboard-restored") == (128,) * 3
    print(f"Keyboard trial without a controller hid the bar after {delay:.2f}s and restored gamma.")


def child():
    root = private_root()
    assert Path(manage.__file__).parent == root / release.NAME
    endpoint = root / os.environ["GAMESCOPE_WAYLAND_DISPLAY"]
    displays = [os.environ["DISPLAY"], os.environ["STEAM_GAME_DISPLAY_0"]]
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(str(endpoint))
        pid = gamma.peer_pid(sock)
    # Never use normal display discovery here. Other X servers in /tmp may
    # belong to a real game session running under the same account.
    if not pid or endpoint.resolve().parent != root or any(
            gamma.xwayland_pid(d) != pid for d in displays):
        raise RuntimeError("The X and Wayland sockets must share the private compositor.")
    grey = ["/usr/bin/xmessage", "-geometry", "1280x800+0+0", "-bg", "#808080", " "]
    with patch.object(gamma, "local_displays", return_value=displays), subprocess.Popen(grey) as window:
        try:
            time.sleep(0.5)
            compare(pid, endpoint, displays[0])
            replay(endpoint, displays[0], "neptune", 64, signal.SIGINT)
            replay(endpoint, displays[0], "triton", 54, signal.SIGHUP)
            keyboard(endpoint, displays[0])
        finally:
            window.terminate()
    (root / "passed").touch()


def main():
    with tempfile.TemporaryDirectory(prefix="gamma-check-", dir=os.getenv("XDG_RUNTIME_DIR")) as folder:
        root = Path(folder)
        (root / "private").touch()
        (root / release.NAME).write_bytes(release.payload())
        env = dict(PATH=manage.SYSTEM_PATH, XDG_RUNTIME_DIR=folder, HOME=folder, LANG="C.UTF-8")
        command = ["/usr/bin/timeout", "-k", "2", "90", "/usr/bin/gamescope",
                   "--backend", "headless", "--xwayland-count", "2", "-W", "1280", "-H", "800",
                   "-w", "1280", "-h", "800", "-r", "30", "--", "/usr/bin/python3",
                   "-ISBu", str(Path(__file__).resolve()), "--child"]
        result = subprocess.run(command, cwd=root, env=env)
        if result.returncode or not (root / "passed").exists():
            sys.exit("Headless Gamescope check failed.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--child"]:
        child()
    else:
        main()
