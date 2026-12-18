"""Test SDR changes against a private in-memory X property store."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from steamos_gamma import gamma


def mock_wayland(test):
    """Keep normal slider tests isolated from the real compositor."""
    connect = test.enterContext(patch.object(gamma, "connect_wayland"))
    control = connect.return_value.__enter__.return_value
    control.version = 7
    return control


class Display:
    def __init__(self, name=":0"):
        self.name = name
        self.look = None
        self.marker = None
        self.pq = None
        self.writes = []
        self.markers = []

    def line(self, name):
        look = {gamma.LOOK: self.look, gamma.DIRECT: self.marker, gamma.PQ: self.pq}[name]
        if not look:
            return f"{name}:  not found.\n"
        kind = {"8s": "STRING", "8u": "UTF8_STRING"}[look[0]]
        raw = ", ".join(map(str, os.fsencode(look[1])))
        return f"{name}({kind}) = {raw}\n"

    def xprop(self, display, *args):
        if display != self.name:
            return f"{gamma.SERVER}:  not found.\n"
        if args[0] in ("-remove", "-f"):
            name = args[1]
            if args[0] == "-f" and args[3:5] != ("-set", name):
                raise AssertionError(args)
            value = None if args[0] == "-remove" else [args[2], args[5]]
            if name == gamma.LOOK:
                if value is not None:
                    raise AssertionError("Gamma must never use the X11 filename loader")
                self.look = value
                self.writes.append(value)
            elif name == gamma.DIRECT:
                self.marker = value
                self.markers.append(value)
            else:
                raise AssertionError(args)
        elif args[:2] == (gamma.SERVER, gamma.FOCUS):
            prefix = f"{gamma.SERVER}(CARDINAL) = 0\n{gamma.FOCUS}(CARDINAL) = 123\n"
            return prefix + "".join(self.line(name) for name in args[3::2])
        elif args[0] == "8c":
            return self.line(args[1])
        elif args == (gamma.WHITE, gamma.GAMUT, gamma.NIGHT, gamma.HDR, gamma.DISABLED, *gamma.OVERRIDES):
            return (f"{gamma.WHITE}(CARDINAL) = 1050682510, 1051232957\n"
                    f"{gamma.GAMUT}(CARDINAL) = 1056964608\n"
                    f"{gamma.NIGHT}(CARDINAL) = 0, 1032730852, 1064514355\n"
                    f"{gamma.HDR}(CARDINAL) = 1\n{gamma.DISABLED}(CARDINAL) = 1\n"
                    + "".join(f'{name}(STRING) = "file"\n' for name in gamma.OVERRIDES))
        else:
            raise AssertionError(args)
        return ""


class Gamma(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=folder, XDG_RUNTIME_DIR=folder))
        self.server = Display()
        self.enterContext(patch.object(gamma, "xprop", self.server.xprop))
        self.control = mock_wayland(self)

    def test_color_diagnostics_read_only(self):
        info = "\n".join(gamma.color_info(":0"))
        for item in ["0.31278, 0.32918", "SDR gamut 0.5", "Night Mode amount 0",
                     "HDR output on", "disabled", "LUT overrides"]:
            self.assertIn(item, info)
        self.assertEqual(self.server.writes, [])

    def test_trial_unused_cannot_change_colors(self):
        gamma.Slider(trial=True).finish()
        self.assertEqual(self.server.writes, [])
        self.assertFalse(gamma.runtime_dir().exists())

    def test_trial_does_not_overwrite_dormant_legacy_file(self):
        legacy = gamma.legacy_path(":0")
        legacy.parent.mkdir(parents=True)
        legacy.write_text("untouched")
        slider = gamma.Slider(trial=True)
        self.assertEqual(slider.step(1), 1.05)
        first = Path(self.server.marker[1])
        self.assertEqual(slider.step(-1), 1.0)
        self.assertEqual(gamma.inspect_display().owner, "trial")
        slider.finish()
        self.assertEqual(legacy.read_text(), "untouched")
        self.assertIsNone(self.server.look)
        self.assertIsNone(self.server.marker)
        self.assertFalse(first.exists())

    def test_custom_look_and_type_untouched(self):
        for kind in ("8s", "8u"):
            start = [kind, '/tmp/panel żółty "B".cube']
            self.server.look = start
            with self.assertRaisesRegex(gamma.UnsupportedLook, "SDR look"):
                gamma.Slider().step(-1)
            gamma.reset(gamma.inspect_display())
            self.assertEqual(self.server.look, start)
            self.assertFalse(self.server.writes or self.server.markers)
        self.control.apply.assert_not_called()
        self.control.unset.assert_not_called()

    def test_repeated_changes_reuse_the_same_cached_file(self):
        slider = gamma.Slider()
        self.assertEqual(slider.step(-1), 0.95)
        first = Path(self.server.marker[1])
        inode = first.stat().st_ino
        self.assertEqual(slider.step(1), 1.0)
        self.assertEqual(slider.step(-1), 0.95)
        self.assertEqual(first.stat().st_ino, inode)
        gamma.reset(gamma.inspect_display())
        gamma.reset(gamma.inspect_display())
        self.control.unset.assert_called_once_with()

    def test_manual_reset_updates_next_step_without_service_restart(self):
        slider = gamma.Slider()
        slider.step(1)
        slider.step(1)
        gamma.reset(gamma.inspect_display())
        self.assertEqual(slider.step(-1), 0.95)

    def test_only_restarting_the_helper_keeps_the_active_value(self):
        slider = gamma.Slider()
        for _ in range(8):
            slider.step(1)
        slider.finish()
        replacement = gamma.Slider()
        self.assertEqual(gamma.inspect_display().value, 1.40)
        self.assertEqual(replacement.step(1), 1.45)

    def test_new_gamescope_ignores_cached_gamma_and_old_reset_target(self):
        for survives in (True, False):
            with self.subTest(survives=survives):
                self.server.marker = None
                helper = gamma.Slider()
                helper.step(1)
                cached = Path(self.server.marker[1])
                helper.step(1)
                fresh = Display()
                with patch.object(gamma, "xprop", fresh.xprop):
                    if not survives:
                        helper = gamma.Slider()
                    self.assertTrue(cached.is_file())
                    self.assertEqual(gamma.inspect_display().value, 1.0)
                    self.assertEqual(fresh.writes, [])
                    self.assertEqual(helper.step(1), 1.05)
                    gamma.reset(gamma.inspect_display())
                    self.assertIsNone(fresh.look)
                    self.assertIsNone(fresh.marker)

    def test_surviving_helper_finds_renumbered_gamescope(self):
        slider = gamma.Slider()
        slider.step(1)
        fresh = Display(":1")
        with patch.object(gamma, "xprop", fresh.xprop):
            self.assertEqual(slider.step(-1), 0.95)
            self.assertEqual(gamma.inspect_display().value, 0.95)

    def test_trial_does_not_restore_an_old_look_into_new_gamescope(self):
        gamma.Slider().step(1)
        slider = gamma.Slider(trial=True)
        slider.step(1)
        fresh = Display()
        with patch.object(gamma, "xprop", fresh.xprop):
            with self.assertRaisesRegex(RuntimeError, "changed elsewhere"):
                slider.step(-1)
            slider.finish()
            self.assertFalse(fresh.writes or fresh.markers)
            self.control.unset.assert_not_called()

    def test_older_curve_with_saved_custom_look_is_left_for_original_helper(self):
        path = gamma.legacy_path(":0")
        gamma.write_cube(path, 1.25, ["8u", "/tmp/before.cube"])
        original = path.read_bytes()
        self.server.look = ["8s", str(path)]
        slider = gamma.Slider(trial=True)
        with self.assertRaisesRegex(gamma.UnsupportedLook, "original helper"):
            slider.step(1)
        slider.finish()
        self.assertEqual(self.server.look, ["8s", str(path)])
        self.assertEqual(path.read_bytes(), original)
        with self.assertRaisesRegex(RuntimeError, "original helper"):
            gamma.reset(gamma.inspect_display())
        self.assertFalse(self.server.writes or self.server.markers)

    def test_trial_restores_installed_slider_without_rewriting_it(self):
        saved = gamma.Slider()
        saved.step(-1)
        before = self.server.marker
        trial = gamma.Slider(trial=True)
        trial.step(1)
        trial.step(-1)
        self.assertNotEqual(self.server.marker, before)
        trial.finish()
        self.assertEqual(self.server.marker, before)
        self.assertEqual(gamma.inspect_display().value, 0.95)
        gamma.reset(gamma.inspect_display())
        self.assertIsNone(self.server.look)

    def test_other_color_tool_wins_if_it_changes_the_look_during_trial(self):
        trial = gamma.Slider(trial=True)
        trial.step(1)
        external = ["8u", "/tmp/new.cube"]
        self.server.look = external
        with self.assertRaisesRegex(RuntimeError, "changed elsewhere"):
            trial.step(-1)
        trial.finish()
        self.assertEqual(self.server.look, external)
        self.assertFalse(self.server.writes)
        self.assertIsNone(self.server.marker)
        self.control.unset.assert_not_called()

    def test_missing_metadata_blocks_changes(self):
        self.server.look = ["8s", str(gamma.legacy_path(":0"))]
        with self.assertRaisesRegex(RuntimeError, "Missing"):
            gamma.Slider().step(1)
        self.assertEqual(self.server.writes, [])
        gamma.reset(gamma.inspect_display())
        self.assertIsNone(self.server.look)

    def test_limits_are_quiet_and_out_of_range_manual_values_walk_back(self):
        self.assertEqual(gamma.next_value(0.5, -1), 0.5)
        self.assertEqual(gamma.next_value(2, 1), 2)
        self.assertEqual(gamma.next_value(2.5, 1), 2.5)
        self.assertEqual(gamma.next_value(2.5, -1), 2.45)
        self.assertEqual(gamma.next_value(0.3, 1), 0.35)
        self.assertEqual(gamma.next_value(0.3, -1), 0.3)
        slider = gamma.Slider()
        for _ in range(10):
            slider.step(-1)
        self.assertIsNone(slider.step(-1))
        self.assertEqual(len(self.server.markers), 10)
        self.assertEqual(self.control.apply.call_count, 10)
        self.assertFalse(self.server.writes)

    def test_cube_order_and_transfer_function(self):
        path = gamma.legacy_path(":0")
        for value in (0.7, 1.0, 1.3):
            gamma.write_cube(path, value, None)
            meta, size, *rows = path.read_text().splitlines()
            self.assertEqual(json.loads(meta[2:]), {"gamma": value, "previous": None})
            self.assertEqual(size, "LUT_3D_SIZE 33")
            self.assertEqual(len(rows), 33**3)
            for x, y, z in [(0, 0, 0), (32, 32, 32), (16, 8, 24), (1, 23, 11)]:
                color = rows[x + 33 * y + 33**2 * z].split()
                for actual, index in zip(color, (x, y, z)):
                    self.assertAlmostEqual(float(actual), (index / 32)**(1 / value))

    def test_unknown_property_type_is_not_overwritten(self):
        with self.assertRaises(RuntimeError):
            gamma.read_look(f"{gamma.LOOK}(CARDINAL) = 1")


if __name__ == "__main__":
    unittest.main()
