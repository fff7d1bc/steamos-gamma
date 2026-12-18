"""Use real Unix sockets for the wire protocol, simulated displays for policy."""

import array
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

from steamos_gamma import gamma, shortcuts
from tests.test_gamma import Display


def packet(obj, opcode, *args):
    payload = b"".join(v if isinstance(v, bytes) else struct.pack("=I", v) for v in args)
    header = (len(payload) + 8) * 65536 + opcode
    return struct.pack("=II", obj, header) + payload


class Wire(unittest.TestCase):
    def setUp(self):
        client, server = socket.socketpair()
        self.client = self.enterContext(client)
        self.server = self.enterContext(server)
        for sock in (client, server):
            sock.settimeout(1)

    def announce(self, version=7, feature=6):
        self.interface = b"gamescope_control\0\0\0"
        self.server.sendall(
            packet(2, 0, 5, 7, b"wl_shm\0\0", 1) +
            packet(2, 0, 11, 18, self.interface, version) +
            packet(3, 0, 0) + packet(1, 1, 3) +
            packet(4, 0, feature, 1, 0) + packet(4, 0, 0, 0, 0) +
            packet(5, 0, 0) + packet(1, 1, 5))

    def test_exact_requests_and_real_file_descriptors(self):
        self.announce()
        control = gamma.WaylandLook(self.client)
        self.assertEqual(control.version, 7)
        handshake = (packet(1, 1, 2) + packet(1, 0, 3) +
                     packet(2, 0, 11, 18, self.interface, 5, 4) + packet(1, 0, 5))
        self.assertEqual(self.server.recv(len(handshake), socket.MSG_WAITALL), handshake)
        self.server.sendall(packet(6, 0, 0))
        with tempfile.TemporaryFile() as curve:
            curve.write(b"SDR test curve")
            curve.seek(0)
            control.apply(curve)
        body, rights, flags, _ = self.server.recvmsg(12, socket.CMSG_SPACE(8))
        self.assertFalse(flags & socket.MSG_CTRUNC)
        self.assertEqual(len(rights), 1)
        level, kind, data = rights[0]
        self.assertEqual((level, kind), (socket.SOL_SOCKET, socket.SCM_RIGHTS))
        fds = array.array("i", data)
        try:
            self.assertEqual(len(fds), 2)
            self.assertEqual(os.read(fds[0], 1024), b"SDR test curve")
            self.assertEqual(os.read(fds[1], 1024), b"")
            self.assertEqual(body, packet(4, 4, 0))
            self.assertEqual(self.server.recv(12, socket.MSG_WAITALL), packet(1, 0, 6))
        finally:
            for fd in fds:
                os.close(fd)

    def test_unset_request_and_sync(self):
        self.announce()
        control = gamma.WaylandLook(self.client)
        handshake = (packet(1, 1, 2) + packet(1, 0, 3) +
                     packet(2, 0, 11, 18, self.interface, 5, 4) + packet(1, 0, 5))
        self.assertEqual(self.server.recv(len(handshake), socket.MSG_WAITALL), handshake)
        self.server.sendall(packet(6, 0, 0))
        control.unset()
        self.assertEqual(self.server.recv(20, socket.MSG_WAITALL), packet(4, 5) + packet(1, 0, 6))

    def test_old_interface(self):
        self.announce(version=4)
        with self.assertRaises(gamma.UnsupportedLook):
            gamma.WaylandLook(self.client)

    def test_shortcuts_only_bind_super_arrows_and_step_once(self):
        interface = b"gamescope_action_binding_manager\0\0\0\0"
        self.server.sendall(packet(2, 0, 11, 33, interface, 1) + packet(3, 0, 0))
        keys = shortcuts.Shortcuts(self.client)
        handshake = (packet(1, 1, 2) + packet(1, 0, 3) +
                     packet(2, 0, 11, 33, interface, 1, 4))
        self.assertEqual(self.server.recv(len(handshake), socket.MSG_WAITALL), handshake)
        for obj, arrows in ((5, [0xff51]), (6, [0xff53]), (7, [0xff51, 0xff53])):
            self.assertEqual(self.server.recv(12, socket.MSG_WAITALL), packet(4, 1, obj))
            action, header = struct.unpack("=II", self.server.recv(8, socket.MSG_WAITALL))
            self.assertEqual((action, header & 0xffff), (obj, 1))
            self.server.recv((header >> 16) - 8, socket.MSG_WAITALL)  # label
            for arrow in arrows:
                for modifier in (0xffeb, 0xffec):
                    trigger = packet(obj, 2, 8, modifier, arrow)
                    self.assertEqual(self.server.recv(len(trigger), socket.MSG_WAITALL), trigger)
            self.assertEqual(self.server.recv(12, socket.MSG_WAITALL), packet(obj, 4, 2 if obj == 7 else 0))
        # A display event, a pair on a build with reversed flags, then a single trigger.
        self.server.sendall(packet(1, 1, 3) + b"".join(packet(obj, 0, 1, 2, 3, 1) for obj in (5, 7, 6)))
        keys.deadline = 0
        self.assertEqual([keys.direction() for _ in range(4)], [0, -1, 0, 1])

    def test_no_shortcut_protocol_keeps_controller_available(self):
        self.announce()
        with (patch.object(gamma, "gamescope_socket", return_value=self.client),
              patch("sys.stderr"), shortcuts.listen(":0") as keys):
            self.assertIsNone(keys)
        self.assertEqual(self.client.fileno(), -1)

    def test_feature_missing(self):
        self.announce(feature=5)
        with self.assertRaises(gamma.UnsupportedLook):
            gamma.WaylandLook(self.client)

    def test_protocol_error(self):
        self.server.sendall(packet(1, 0, 3, 1, 0))
        with self.assertRaisesRegex(RuntimeError, "rejected"):
            gamma.WaylandLook(self.client)

    def test_bad_packet_size(self):
        self.server.sendall(bytes(8))
        with self.assertRaisesRegex(RuntimeError, "length"):
            gamma.WaylandLook(self.client)

    def test_disconnect(self):
        self.server.shutdown(socket.SHUT_WR)
        with self.assertRaises(ConnectionError):
            gamma.WaylandLook(self.client)


class Direct(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=folder, XDG_RUNTIME_DIR=folder))
        self.socket = self.enterContext(socket.socket(socket.AF_UNIX))
        self.socket.bind(str(Path(folder) / "gamescope-3"))
        self.socket.listen(32)
        self.server = Display()
        self.enterContext(patch.object(gamma, "local_displays", return_value=[":0", ":1"]))
        self.enterContext(patch.object(gamma, "xprop", self.server.xprop))
        self.enterContext(patch.object(gamma, "peer_pid", return_value=123))
        self.xpid = self.enterContext(patch.object(gamma, "xwayland_pid", return_value=123))
        self.control = self.enterContext(patch.object(gamma, "WaylandLook"))
        self.control.return_value.version = 7
        self.sent = []
        self.control.return_value.apply.side_effect = lambda f: self.sent.append(f.readline())

    def test_first_step_resume_and_reset(self):
        self.assertIn("Wayland", gamma.wayland_info(gamma.inspect_display()))
        self.assertFalse(self.server.markers or self.server.writes or self.sent)
        self.assertEqual(gamma.Slider().step(1), 1.05)
        self.assertEqual(gamma.Slider().step(1), 1.10)
        self.assertIn(b'"gamma": 1.05', self.sent[0])
        self.assertIn(b'"gamma": 1.1', self.sent[1])
        self.assertFalse(self.server.writes)
        self.assertTrue(gamma.inspect_display().wayland)
        gamma.reset(gamma.inspect_display())
        self.assertIsNone(self.server.marker)
        self.assertFalse(self.server.writes)
        self.control.return_value.unset.assert_called_once_with()
        self.assertEqual(gamma.Slider().step(-1), 0.95)

    def test_keyboard_status_is_read_only_and_opt_in(self):
        state = gamma.inspect_display()
        self.control.return_value.globals = {}
        self.assertNotIn("keyboard", gamma.wayland_info(state))
        self.assertIn("keyboard shortcuts unavailable", gamma.wayland_info(state, keyboard=True))
        self.control.return_value.globals = {gamma.KEYBOARD_MANAGER: (6, 1)}
        self.assertIn("keyboard shortcuts supported", gamma.wayland_info(state, keyboard=True))
        self.assertFalse(self.server.markers or self.server.writes or self.sent)

    def test_trial_restores_previous_direct_curve(self):
        gamma.Slider().step(1)
        saved = self.server.marker
        trial = gamma.Slider(trial=True)
        trial.step(-1)
        trial.step(-1)
        trial.finish()
        self.assertEqual(self.server.marker, saved)
        self.assertEqual(self.sent[0], self.sent[-1])
        self.assertEqual(len(self.sent), 4)
        self.assertFalse(self.server.writes)
        self.assertFalse(gamma.slider_dir(":0", True).exists())

    def test_numeric_cli_uses_runtime_storage_and_preserves_old_cache(self):
        old = gamma.legacy_path(":0")
        old.parent.mkdir(parents=True)
        old.write_text("untouched")
        with patch.object(sys, "argv", ["gamma.py", "1.5"]):
            gamma.main()
        state = gamma.inspect_display()
        self.assertEqual(state.owner, "manual")
        self.assertEqual(Path(state.look[1]).parent, gamma.runtime_dir())
        self.assertTrue(state.wayland)
        trial = gamma.Slider(trial=True)
        self.assertEqual(trial.step(-1), 1.45)
        trial.finish()
        self.assertEqual(gamma.inspect_display(), state)
        gamma.reset(state)
        self.assertFalse(gamma.manual_path(":0").exists())
        self.assertEqual(old.read_text(), "untouched")

    def test_takeover_cannot_revive_a_deleted_trial_curve(self):
        trial = gamma.Slider(trial=True)
        trial.step(1)
        self.server.look = other = ["8s", "/tmp/other.cube"]
        trial.finish()
        self.assertIsNone(self.server.marker)
        self.assertEqual(self.server.look, other)
        self.assertFalse(self.server.writes)
        self.server.look = None
        self.assertEqual(gamma.inspect_display().value, 1)

    def test_return_to_original_value_after_interrupted_trial_still_resets(self):
        self.assertEqual(gamma.Slider().step(1), 1.05)
        self.assertEqual(gamma.Slider(trial=True).step(1), 1.10)
        # A killed trial cannot run finish(). Resume and reuse 1.05.cube.
        self.assertEqual(gamma.Slider().step(-1), 1.05)
        gamma.reset(gamma.inspect_display())
        self.assertIsNone(self.server.marker)
        self.assertEqual(gamma.inspect_display().value, 1)

    def test_empty_x_properties_leave_wayland_available(self):
        self.server.look = ["8s", ""]
        self.server.pq = ["8u", ""]
        gamma.Slider().step(1)
        self.assertTrue(gamma.inspect_display().wayland)

    def test_missing_legacy_x_atoms_do_not_block_wayland(self):
        def absent(*args):
            output = self.server.xprop(*args)
            return output.replace("not found.", "no such atom on any window.")

        with patch.object(gamma, "xprop", side_effect=absent):
            self.assertEqual(gamma.Slider().step(-1), 0.95)
            self.assertTrue(gamma.inspect_display().wayland)
            gamma.reset(gamma.inspect_display())
        self.control.return_value.unset.assert_called_once_with()
        self.assertFalse(self.server.writes)

    def test_new_gamescope_starts_neutral_with_cached_files(self):
        helper = gamma.Slider()
        helper.step(1)
        saved = Path(self.server.marker[1])
        fresh = Display()
        with patch.object(gamma, "xprop", fresh.xprop):
            self.assertTrue(saved.exists())
            self.assertEqual(gamma.inspect_display().value, 1.0)
            self.assertEqual(helper.step(-1), 0.95)

    def test_no_writes_to_another_compositor(self):
        self.xpid.return_value = 456
        with self.assertRaisesRegex(gamma.UnsupportedLook, "No matching"):
            gamma.Slider().step(-1)
        self.control.assert_not_called()
        self.assertFalse(self.server.markers or self.server.writes)
        self.assertFalse(gamma.runtime_dir().exists())

    def test_missing_socket_blocks_trial_and_manual_before_any_write(self):
        self.socket.close()
        trial = gamma.Slider(trial=True)
        with self.assertRaisesRegex(gamma.UnsupportedLook, "No matching"):
            trial.step(-1)
        trial.finish()
        with patch.object(sys, "argv", ["gamma.py", "1.5"]):
            with self.assertRaisesRegex(gamma.UnsupportedLook, "No matching"):
                gamma.main()
        self.assertFalse(self.server.markers or self.server.writes)
        self.assertFalse(gamma.runtime_dir().exists())
        self.control.assert_not_called()

    def test_unsupported_version_leaves_active_wayland_curve_recoverable(self):
        with patch.object(sys, "argv", ["gamma.py", "1.25"]):
            gamma.main()
        saved = self.server.marker
        initial = gamma.manual_path(":0").read_bytes()
        self.control.side_effect = gamma.UnsupportedLook("v5 unavailable")
        for operation in (lambda: gamma.Slider().step(1),
                          lambda: gamma.reset(gamma.inspect_display()),
                          lambda: gamma.wayland_info(gamma.inspect_display())):
            with self.assertRaisesRegex(gamma.UnsupportedLook, "v5"):
                operation()
        with patch.object(sys, "argv", ["gamma.py", "1.5"]):
            with self.assertRaisesRegex(gamma.UnsupportedLook, "v5"):
                gamma.main()
        self.assertEqual(self.server.marker, saved)
        self.assertEqual(gamma.manual_path(":0").read_bytes(), initial)
        self.assertFalse(self.server.writes)
        self.control.side_effect = None
        gamma.reset(gamma.inspect_display())
        self.control.return_value.unset.assert_called_once_with()

    def test_legacy_upgrade_requires_explicit_reset(self):
        old = gamma.slider_dir(":0") / "1.25.cube"
        gamma.write_cube(old, 1.25, None)
        self.server.look = ["8s", str(old)]
        with self.assertRaisesRegex(gamma.UnsupportedLook, "reset"):
            gamma.Slider().step(1)
        self.assertFalse(self.sent or self.server.markers or self.server.writes)
        self.assertEqual(gamma.inspect_display().value, 1.25)
        gamma.reset(gamma.inspect_display())
        self.assertEqual(self.server.writes, [None])
        self.assertEqual(gamma.Slider().step(1), 1.05)
        self.assertTrue(gamma.inspect_display().wayland)

    def test_custom_sdr_blocks_changes(self):
        self.server.look = custom = ["8u", "/tmp/other.cube"]
        trial = gamma.Slider(trial=True)
        with self.assertRaisesRegex(gamma.UnsupportedLook, "SDR"):
            trial.step(1)
        trial.finish()
        self.assertEqual(self.server.look, custom)
        self.control.assert_not_called()
        self.assertFalse(self.server.writes or self.server.markers)

    def test_custom_pq_on_secondary_server_is_preserved(self):
        other = Display(":1")
        other.pq = ["8s", "/tmp/hdr.cube"]
        servers = {":0": self.server, ":1": other}
        with patch.object(gamma, "xprop", lambda d, *args: servers[d].xprop(d, *args)):
            trial = gamma.Slider(trial=True)
            with self.assertRaisesRegex(gamma.UnsupportedLook, "HDR"):
                trial.step(1)
            trial.finish()
        self.control.assert_not_called()
        self.assertFalse(self.server.writes or self.server.markers)
        self.assertFalse(other.writes or other.markers)

    def test_explicit_display_cannot_bypass_other_root_on_same_compositor(self):
        other = Display(":1")
        other.pq = ["8s", "/tmp/hdr.cube"]
        servers = {":0": self.server, ":1": other}
        with (patch.object(gamma, "xprop", lambda d, *args: servers[d].xprop(d, *args)),
              patch.object(sys, "argv", ["gamma.py", "--display", ":0", "1.5"])):
            with self.assertRaisesRegex(gamma.UnsupportedLook, "same Gamescope session"):
                gamma.main()
            self.assertFalse(self.server.markers or self.server.writes or self.sent)
            self.xpid.side_effect = lambda d: 123 if d == ":0" else 456
            gamma.main()
            self.assertEqual(len(self.sent), 1)
            self.assertFalse(other.writes or other.markers)

    def test_failure_after_handoff_uses_only_wayland_to_clear(self):
        self.control.return_value.apply.side_effect = ConnectionError("lost connection")
        with self.assertRaises(ConnectionError):
            gamma.Slider().step(1)
        self.assertIsNone(self.server.marker)
        self.control.return_value.unset.assert_called_once_with()
        self.assertFalse(self.server.writes)
        self.assertEqual(gamma.inspect_display().value, 1)

    def test_direct_reset_preserves_new_pq_look(self):
        gamma.Slider().step(1)
        marker = self.server.marker
        self.server.pq = ["8s", "/tmp/new-pq.cube"]
        with self.assertRaisesRegex(gamma.UnsupportedLook, "HDR"):
            gamma.reset(gamma.inspect_display())
        self.assertEqual(self.server.marker, marker)
        self.control.return_value.unset.assert_not_called()
        self.assertFalse(self.server.writes)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.server.pq, ["8s", "/tmp/new-pq.cube"])


if __name__ == "__main__":
    unittest.main()
