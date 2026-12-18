"""Replay controller reports without an X server, Steam, or a real gamepad."""

import os
from pathlib import Path
from queue import Queue
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from steamos_gamma import control, gamma, hud
from tests.test_gamma import Display, mock_wayland
from tests.test_wayland import packet


def report(size, *, steam=False, quick=False, l5=False, r4=False, r5=False, x=0, y=0):
    data = bytearray(size)
    if size == 64:
        data[:4] = b"\x01\x00\x09\x40"
        data[9] = (steam << 5) | (l5 << 7)
        data[10] = int(r5)
        data[13] = r4 << 2
        data[14] = quick << 2
        struct.pack_into("<hh", data, 48, x, y)
    else:
        data[0] = {54: 0x42, 46: 0x45}[size]
        data[2] = (quick << 4) | (r4 << 7)
        data[3] = int(r5)
        data[4] = steam | (l5 << 2)
        struct.pack_into("<hh", data, 10, x, y)
    return bytes(data)


class Controls(unittest.TestCase):
    def test_trace_distinguishes_stick_release_and_input_gap_without_changing_steps(self):
        for size in (64, 54, 46):
            trace = control.TrialTrace()
            messages = []
            trace.log = messages.append
            traced = control.Gesture(False, trace)
            normal = control.Gesture(False)
            events = [
                (0.0, report(size, x=29000, r4=True)),
                (0.1, report(size, quick=True)),
                (0.2, report(size, quick=True, y=-27000)),
                (0.3, report(size, quick=True, y=-27000)),
                (0.9, report(size, quick=True)),
                (1.0, report(size, quick=True, x=-27000)),
                (1.1, report(size, quick=True)),
                (1.2, report(size, quick=True, y=27000)),
                (1.3, report(size, x=29000)),
                (1.4, report(size, x=28000)),
            ]
            actual = [traced.step(packet, now) for now, packet in events]
            self.assertEqual(actual, [normal.step(packet, now) for now, packet in events])
            self.assertEqual(actual, [0, 0, 0, 0, 0, -1, 0, 0, 0, 0])
            self.assertEqual(messages, [
                "QAM stick center", "QAM stick down",
                "Gap between processed QAM reports 0.600s",
                "QAM stick center", "QAM stick left", "QAM stick center",
                "QAM stick up", "QAM released",
            ])

    def test_trial_samples_brightness_while_waiting_for_reports(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        device = root / "test_panel"
        device.mkdir()
        (device / "brightness").write_text("90\n")
        (device / "actual_brightness").write_text("88\n")
        (device / "max_brightness").write_text("100\n")
        trace = control.TrialTrace(root)
        messages = Queue()
        trace.log = messages.put
        with trace:
            self.assertEqual(messages.get(timeout=2), "test_panel requested=90 reported=88 max=100")
            for value in (1, 88):
                draft = root / "new_value"
                draft.write_text(str(value))
                draft.replace(device / "actual_brightness")
                self.assertEqual(messages.get(timeout=2),
                                 f"test_panel requested=90 reported={value} max=100")
        self.assertFalse(trace.worker.is_alive())
        self.assertTrue(messages.empty())
        self.assertEqual((device / "brightness").read_text(), "90\n")

    def test_trace_handles_no_backlight_or_incomplete_readback(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        messages = []
        trace = control.TrialTrace(root)
        trace.log = messages.append
        with trace:
            self.assertFalse(trace.worker.is_alive())
        self.assertEqual(messages, ["No kernel backlight exposed"])
        (root / "panel").mkdir()
        (root / "panel/brightness").write_text("5\n")
        (root / "panel/actual_brightness").write_text("invalid")
        trace = control.TrialTrace(root)
        trace.log = messages.append
        trace.sample()
        trace.sample()
        self.assertEqual(messages[1:], ["panel requested=5 reported=? max=?"])

    def test_only_state_reports(self):
        for size in (64, 54, 46):
            valid = report(size)
            self.assertTrue(control.is_controller_report(valid))
            self.assertFalse(control.is_controller_report(valid[:-1]))
            self.assertFalse(control.is_controller_report(bytes(size)))
        self.assertFalse(control.is_controller_report(b""))

    def test_grips_both_directions_and_repeat(self):
        for size in (64, 54, 46):
            step = control.Gesture(grips=True).step
            plus = report(size, l5=True, r4=True)
            self.assertEqual(step(report(size, r4=True), 0), 0)
            self.assertEqual(step(plus, 0.1), 0)
            self.assertEqual(step(report(size, l5=True), 0.2), 0)
            self.assertEqual(step(plus, 0.3), 1)
            self.assertEqual(step(plus, 0.6), 0)
            self.assertEqual(step(plus, 0.8), 1)
            self.assertEqual(step(plus, 0.9), 0)
            self.assertEqual(step(plus, 1.0), 1)
            self.assertEqual(step(report(size, l5=True, r4=True, r5=True), 1.1), 0)
            self.assertEqual(step(report(size, l5=True, r5=True), 1.2), -1)
            self.assertEqual(step(report(size), 1.3), 0)

    def test_only_quick_access_arms_the_stick(self):
        for size in (64, 54, 46):
            step = control.Gesture(grips=False).step
            for other in ({"steam": True}, {"l5": True, "r4": True}, {}):
                self.assertEqual(step(report(size, **other), 0), 0)
                self.assertEqual(step(report(size, x=26000, **other), 0.1), 0)
            self.assertEqual(step(report(size, quick=True), 0.2), 0)
            right = report(size, quick=True, x=26000)
            self.assertEqual(step(right, 0.3), 1)
            self.assertEqual(step(right, 0.5), 0)
            self.assertEqual(step(right, 0.59), 1)
            self.assertEqual(step(right, 0.69), 0)
            self.assertEqual(step(right, 0.73), 1)
            self.assertEqual(step(report(size, x=26000), 0.9), 0)

    def test_stick_requires_center_and_ignores_brightness(self):
        for size in (64, 54, 46):
            step = control.Gesture(grips=False).step
            self.assertEqual(step(report(size, quick=True, x=30000), 0), 0)
            self.assertEqual(step(report(size, quick=True), 1), 0)
            self.assertEqual(step(report(size, quick=True, x=22000, y=20000), 2), 0)
            self.assertEqual(step(report(size, quick=True, x=25000), 3), 0)
            self.assertEqual(step(report(size, quick=True), 4), 0)
            self.assertEqual(step(report(size, quick=True, x=-23000), 5), -1)
            self.assertEqual(step(report(size, quick=True, x=23000), 6), 1)
            self.assertEqual(step(report(size, x=25000), 7), 0)

    def test_hovering_at_threshold_does_not_repeat_early(self):
        for size in (64, 54, 46):
            step = control.Gesture(grips=False).step
            xs = (0, 14999, 15001, 14999, 15001, 14000, 15001, 0, 19000)
            actual = [step(report(size, quick=True, x=x), i * 0.02) for i, x in enumerate(xs)]
            self.assertEqual(actual, [0, 0, 1, 0, 0, 0, 0, 0, 1])

    def test_sustained_hold_with_some_vertical_drift(self):
        for size in (64, 54, 46):
            for sign in (-1, 1):
                step = control.Gesture(grips=False).step
                step(report(size, quick=True), 0)
                held = report(size, quick=True, x=sign * 26000, y=13000)
                changes = [step(held, t / 100) for t in range(1, 302)]
                self.assertGreaterEqual(changes.count(sign), 20)
                self.assertNotIn(-sign, changes)
                # Strong diagonal or vertical motion still requires recentering.
                self.assertEqual(step(report(size, quick=True, x=8000, y=20000), 3.2), 0)
                self.assertEqual(step(held, 3.4), 0)
                self.assertEqual(step(report(size, quick=True), 3.6), 0)
                self.assertEqual(step(held, 3.8), sign)
                self.assertEqual(step(report(size, x=sign * 26000), 4.0), 0)

    def test_foreground_trial_and_service_cannot_both_run(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, XDG_RUNTIME_DIR=root):
            with control.live_lock():
                with self.assertRaisesRegex(RuntimeError, "Another live"):
                    with control.live_lock():
                        self.fail()
            with control.live_lock():
                pass

    def test_missing_wayland_stops_before_chord_or_controller_access(self):
        with (tempfile.TemporaryDirectory() as root,
              patch.dict(os.environ, XDG_RUNTIME_DIR=root),
              patch.object(gamma, "xprop", Display().xprop),
              patch.object(control, "controller_input") as pad,
              patch.object(control.chord, "SteamChord") as chord):
            with self.assertRaisesRegex(gamma.UnsupportedLook, "No matching"):
                control.run(trial=True)
            with patch("sys.stderr"), self.assertRaises(SystemExit) as exc:
                control.run(trial=False)
            self.assertEqual(exc.exception.code, os.EX_CONFIG)
            unit = Path(control.__file__).with_name("steamos-gamma.service").read_text()
            self.assertIn(f"RestartPreventExitStatus={os.EX_CONFIG}", unit)
            pad.assert_not_called()
            chord.assert_not_called()

    def test_restore_chord_does_not_require_gamescope(self):
        with (tempfile.TemporaryDirectory() as root,
              patch.dict(os.environ, XDG_RUNTIME_DIR=root),
              patch.object(gamma, "inspect_display") as inspect,
              patch.object(control.chord, "restore_all") as restore):
            control.restore_chord()
            restore.assert_called_once_with()
            inspect.assert_not_called()

    def test_owner_exit_takes_priority_over_a_queued_controller_report(self):
        pad, writer = os.pipe()
        owner, owner_writer = os.pipe()
        try:
            packet = report(54, quick=True)
            os.write(writer, packet)
            self.assertEqual(control.read_report(pad, owner, 0), packet)
            self.assertIsNone(control.read_report(pad, owner, 0))
            os.write(writer, packet)
            os.write(owner_writer, b"exited")
            self.assertEqual(control.read_report(pad, owner, 0), b"")
        finally:
            for fd in (pad, writer, owner, owner_writer):
                os.close(fd)

    def test_shortcut_wakes_sleeping_controller_probe_and_idle_wait(self):
        client, server = socket.socketpair()
        reader, writer = os.pipe()
        self.addCleanup(os.close, writer)
        with (client, server, patch.object(control, "steam_devices", return_value={"pad": 123}),
              patch.object(control.os, "open", return_value=reader)):
            server.sendall(b"ready")
            self.assertIsNone(control.controller_input(client))
            with self.assertRaises(OSError):
                os.fstat(reader)
            self.assertIs(control.read_report(None, None, 0, client), client)
            self.assertEqual(client.recv(5), b"ready")

    def test_keyboard_and_pad_share_one_slider_across_disconnects(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=home, XDG_RUNTIME_DIR=home))
        server = Display()
        self.enterContext(patch.object(gamma, "xprop", server.xprop))
        wayland = mock_wayland(self)
        client, compositor = socket.socketpair()
        self.enterContext(compositor)
        compositor.sendall(packet(2, 0, 6, 33, b"gamescope_action_binding_manager\0\0\0\0", 1) +
                           packet(3, 0, 0) + packet(6, 0, 1, 0, 0, 1) + packet(5, 0, 2, 0, 0, 1))
        compositor.shutdown(socket.SHUT_WR)
        pad, writer = os.pipe()
        os.close(writer)
        events = iter([report(64, quick=True), client, report(64, quick=True, x=29000),
                       b"", client, client])
        with (patch.object(gamma, "gamescope_socket", return_value=client),
              patch.object(control, "controller_input", side_effect=[(pad, "pad", 64, None), None]),
              patch.object(control, "read_report", side_effect=lambda *args: next(events)),
              patch.object(hud, "overlay_display", return_value=":0"),
              patch.object(hud, "Panel") as panel, patch("sys.stderr")):
            control.run(trial=True, keyboard=True, mode="passive", stopped=lambda: client.fileno() < 0)
        self.assertEqual([call.args for call in panel.return_value.show.call_args_list],
                         [(1.05, True), (1.10, True), (1.05, True)])
        self.assertEqual(wayland.apply.call_count, 3)
        wayland.unset.assert_called_once_with()
        self.assertIsNone(server.marker)
        panel.return_value.close.assert_called_once_with()

    @unittest.skipUnless(hasattr(os, "pidfd_open"), "Linux pidfd support")
    def test_pidfd_reports_process_exit(self):
        reader, writer = os.pipe()
        with subprocess.Popen([sys.executable, "-ISB", "-c", "pass"]) as process:
            fd = control.steam_exit_fd(process.pid)
            try:
                self.assertIsNotNone(fd)
                self.assertEqual(control.read_report(reader, fd, 5), b"")
            finally:
                os.close(reader)
                os.close(writer)
                if fd is not None:
                    os.close(fd)

    def test_trial_reconnects_rearms_and_resets_after_disconnect(self):
        server = Display()
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=home, XDG_RUNTIME_DIR=home))
        self.enterContext(patch.object(gamma, "xprop", server.xprop))
        wayland = mock_wayland(self)
        devices = []
        for size in (54, 64):
            reader, writer = os.pipe()
            os.close(writer)
            devices.append((reader, "pad", size, None))
        packets = iter([
            report(54, quick=True), report(54, quick=True, x=25000), b"",
            # Waking with a deflected stick must not adjust gamma.
            report(64, quick=True, x=-22000), report(64, quick=True),
            report(64, quick=True, x=-22000),
        ])
        exiting = False

        def replay(*args):
            nonlocal exiting
            try:
                return next(packets)
            except StopIteration:
                exiting = True
                return b""

        with (patch.object(control, "controller_input", side_effect=[None, *devices]),
              patch.object(control.time, "sleep"),
              patch.object(control.os, "read", side_effect=replay),
              patch.object(hud, "overlay_display", return_value=":0"),
              patch.object(hud, "Panel") as panel,
              patch.object(control.chord, "SteamChord") as chord):
            control.run(trial=True, stopped=lambda: exiting)
            mapping = chord.return_value.__enter__.return_value
            self.assertEqual([call.args for call in mapping.connect.call_args_list], [(54,), (64,)])
            self.assertEqual(mapping.disconnect.call_count, 2)
        self.assertEqual([call.args for call in panel.return_value.show.call_args_list],
                         [(1.05, True), (1.0, True)])
        self.assertEqual(wayland.apply.call_count, 2)
        wayland.unset.assert_called_once_with()
        self.assertFalse(server.writes)
        self.assertIsNone(server.marker)
        self.assertIsNone(server.look)
        self.assertEqual(panel.call_count, 2)
        self.assertEqual(panel.return_value.close.call_count, 2)
        for fd, _, _, _ in devices:
            with self.assertRaises(OSError):
                os.fstat(fd)

    def test_passive_and_grips_never_open_steam_layouts(self):
        for mode in ("passive", "grips"):
            with (self.subTest(mode=mode), patch.object(control, "live_slider") as slider,
                  patch.object(control.chord, "SteamChord") as chord):
                slider.return_value.__enter__.return_value = (None, None)
                control.run(trial=True, mode=mode, stopped=lambda: True)
                chord.assert_not_called()

    def test_hud_closes_after_three_seconds_and_reopens_on_current_display(self):
        reader, writer = os.pipe()
        os.close(writer)
        now = [0.0]
        events = iter([
            (0.1, report(54, quick=True)),
            (0.2, report(54, quick=True, x=24000)),
            (0.3, report(54, quick=True)),
            (1.0, report(54, quick=True, x=24000)),
            (1.1, report(54)),
            (3.3, report(54)),
            (4.0, report(54)),
            (4.1, report(54, quick=True)),
            (4.2, report(54, quick=True, x=-24000)),
            (7.2, report(54)),
            (61.0, report(54)),
        ])
        def replay(*args):
            now[0], packet = next(events)
            return packet
        hidden = []
        with (patch.object(control, "controller_input", return_value=(reader, "pad", 54, None)),
              patch.object(hud, "overlay_display", side_effect=[":0", ":1"]),
              patch.object(hud, "Panel") as panel,
              patch.object(control, "live_slider") as slider,
              patch.object(control.chord, "SteamChord") as chord,
              patch.object(control.time, "monotonic", side_effect=lambda: now[0]),
              patch.object(control.os, "read", side_effect=replay)):
            panel.return_value.close.side_effect = lambda: hidden.append(now[0])
            slider.return_value.__enter__.return_value = (slider, None)
            slider.step.side_effect = [1.05, 1.10, 1.05]
            control.run(trial=True, mode="passive", seconds=60)
            chord.assert_not_called()
            self.assertEqual([call.args for call in panel.call_args_list], [(":0",), (":1",)])
            self.assertEqual([call.args for call in panel.return_value.show.call_args_list],
                             [(1.05, True), (1.10, True), (1.05, True)])
            self.assertEqual(hidden, [4.0, 7.2])

    def test_limit_remains_visible_without_repeated_gamma_writes(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=home, XDG_RUNTIME_DIR=home))
        server = Display()
        self.enterContext(patch.object(gamma, "xprop", server.xprop))
        wayland = mock_wayland(self)
        path = gamma.manual_path(":0")
        gamma.write_cube(path, 1.95, None)
        server.marker = ["8s", str(path)]
        reader, writer = os.pipe()
        os.close(writer)
        now = [0.0]
        held = report(54, quick=True, x=26000, y=13000)
        events = iter([(0.1, report(54, quick=True)), (0.2, held), (0.55, held),
                       (2.5, held), (4.0, held), (4.1, report(54)), (6.9, report(54)),
                       (7.0, report(54)), (8.1, report(54))])

        def replay(*args):
            now[0], packet = next(events)
            return packet

        hidden = []
        with (patch.object(control, "controller_input", return_value=(reader, "pad", 54, None)),
              patch.object(hud, "overlay_display", return_value=":0"),
              patch.object(hud, "Panel") as panel,
              patch.object(control.time, "monotonic", side_effect=lambda: now[0]),
              patch.object(control, "read_report", side_effect=replay)):
            panel.return_value.close.side_effect = lambda: hidden.append(now[0])
            control.run(trial=False, stopped=lambda: now[0] >= 8)
        self.assertFalse(server.writes)
        self.assertEqual(wayland.apply.call_count, 1)
        panel.return_value.show.assert_called_once_with(2.0, True)
        self.assertEqual(hidden, [7.0])

    def test_demo_shows_preview_without_gamma_or_controller_access(self):
        with (patch.object(hud, "overlay_display", return_value=":0"),
              patch.object(hud, "Panel") as panel,
              patch.object(control, "live_slider") as slider,
              patch.object(control, "controller_input") as pad,
              patch.object(control.time, "sleep") as sleep):
            control.demo()
            panel.return_value.show.assert_called_once_with(1.25, False)
            sleep.assert_called_once_with(3)
            panel.return_value.close.assert_called_once_with()
            slider.assert_not_called()
            pad.assert_not_called()


if __name__ == "__main__":
    unittest.main()
