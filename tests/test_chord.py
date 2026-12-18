"""Small synthetic Steam layouts. These tests never touch the user's Steam tree."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from steamos_gamma import chord


def fixture(model="neptune", newline="\r\n"):
    """Deliberately put the physical D-pad first and use a nonstandard stick ID."""
    up, down = (("controller_action brightness_up", "controller_action brightness_down")
                if model == "neptune" else ("key_press VOLUME_UP", "key_press VOLUME_DOWN"))
    empty = ('\t\t\t"dpad_west"\n\t\t\t{\n\t\t\t}\n'
             '\t\t\t"dpad_east"\n\t\t\t{\n\t\t\t}\n') if model == "neptune" else ""
    text = '''"controller_mappings"
{
    "controller_type"  "controller_MODEL"
    "group"
    {
        "id"    "9"
        "mode"    "dpad"
        "inputs"
        {
            "dpad_west" { "binding"  "key_press ESCAPE" }
            "dpad_east" { "binding"  "key_press RETURN" }
        }
    }
    "group"
    {
        "id"    "27"
        "mode"    "dpad"
        "inputs"
        {
EMPTY            "dpad_north" { "binding" "UP_ACTION" }
            "dpad_south" { "binding" "DOWN_ACTION" }
        }
        "settings"
        {
            "layout"    "3"
            "deadzone"  "12000"
        }
    }
    "preset"
    {
        "group_source_bindings"
        {
            "9"     "dpad active"
            "27"    "joystick active"
        }
    }
}
'''
    text = text.replace("    ", "\t").replace("MODEL", model).replace("EMPTY", empty)
    return text.replace("UP_ACTION", up).replace("DOWN_ACTION", down).replace("\n", newline).encode()


class Shortcut(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=folder))
        root = Path(folder) / ".steam/steam/controller_base"
        root.mkdir(parents=True)
        for model in chord.MODELS:
            chord.layout(model).write_bytes(fixture(model))

    def test_only_left_stick_horizontal_directions_change(self):
        for model in chord.MODELS:
            for newline in ("\r\n", "\n"):
                original = fixture(model, newline)
                result = chord.with_chords(original, model)
                self.assertEqual(result.count(b'controller_action empty_binding'), 2)
                self.assertEqual(result.count(b'"Start_Press"'), 2)
                self.assertEqual(result.count(b'"dpad_west"'), 2)
                self.assertEqual(result.count(b'"dpad_east"'), 2)
                self.assertEqual(result.split(b'"id"\t"27"')[0], original.split(b'"id"\t"27"')[0])
                self.assertEqual(result.split(b'"dpad_north"')[1], original.split(b'"dpad_north"')[1])
                self.assertEqual(result.count(b"{"), result.count(b"}"))
                self.assertNotIn(b"\n" if newline == "\r\n" else b"\r",
                                 result.replace(newline.encode(), b""))
                with self.assertRaises(ValueError):
                    chord.with_chords(result, model)

    def test_refuse_new_bindings_ambiguity_and_unfamiliar_layouts(self):
        original = fixture()
        for change in (
                original.replace(b'"dpad_west"\r\n', b'"dpad_west" { "binding" "custom" }\r\n'),
                original.replace(b'"joystick active"', b'"joystick inactive"'),
                original.replace(b'"joystick active"', b'"joystick active"\r\n"1" "joystick active"'),
                original.replace(b'"controller_neptune"', b'"controller_generic"'),
                original.replace(b'"dpad_north"', b'"dpad_east"'),
                original.replace(b'brightness_down', b'other'),
                b"", b"bad data"):
            with self.assertRaises(ValueError):
                chord.with_chords(change, "neptune")

    def test_exact_restore_after_disconnect_error_and_device_switch(self):
        deck, puck = chord.layout("neptune"), chord.layout("triton")
        old = deck.stat()
        with self.assertRaisesRegex(RuntimeError, "test crash"):
            with chord.SteamChord() as active:
                active.connect(64)
                self.assertNotEqual(deck.read_bytes(), fixture())
                self.assertEqual(puck.read_bytes(), fixture("triton"))
                active.disconnect()
                self.assertEqual(deck.read_bytes(), fixture())
                self.assertTrue(os.path.samestat(old, deck.stat()))
                active.connect(54)
                self.assertNotEqual(puck.read_bytes(), fixture("triton"))
                raise RuntimeError("test crash")
        self.assertEqual(puck.read_bytes(), fixture("triton"))
        self.assertFalse(chord.backup(puck).exists())
        self.assertFalse(chord.backup(deck).exists())

    def test_recover_after_abrupt_exit(self):
        path = chord.layout("triton")
        info = path.stat()
        chord.apply("triton")
        self.assertEqual(chord.backup(path).read_bytes(), fixture("triton"))
        with self.assertRaises(FileExistsError):
            # A pre-existing saved original prevents an additional setup.
            second = fixture("triton").replace(b'"27"', b'"28"')
            path.write_bytes(second)
            chord.apply("triton")
        path.write_bytes(chord.with_chords(fixture("triton"), "triton"))
        chord.restore_all()
        chord.restore_all()
        self.assertEqual(path.read_bytes(), fixture("triton"))
        self.assertTrue(os.path.samestat(info, path.stat()))

    def test_steam_update_wins_over_restore_and_new_mapping_works_next_time(self):
        path = chord.layout("neptune")
        newer = fixture().replace(b'"27"', b'"31"')
        with patch("sys.stderr"), chord.SteamChord() as active:
            active.connect(64)
            path.write_bytes(newer)
        self.assertEqual(path.read_bytes(), newer)
        self.assertFalse(chord.backup(path).exists())
        self.assertEqual(next(path.parent.glob("*.saved")).read_bytes(), fixture())
        with chord.SteamChord() as active:
            active.connect(64)
            self.assertEqual(path.read_bytes(), chord.with_chords(newer, "neptune"))
        self.assertEqual(path.read_bytes(), newer)

    def test_already_restored_by_steam(self):
        path = chord.layout("neptune")
        chord.apply("neptune")
        path.write_bytes(fixture())
        chord.restore_all()
        self.assertEqual(path.read_bytes(), fixture())
        self.assertFalse(chord.backup(path).exists())

    def test_no_writes_when_the_layout_is_custom_or_symlinked(self):
        path = chord.layout("neptune")
        custom = fixture().replace(b"brightness_up", b"my_action")
        path.write_bytes(custom)
        with patch("sys.stderr"), chord.SteamChord() as active:
            active.connect(64)
            self.assertIsNone(active.model)
        self.assertEqual(path.read_bytes(), custom)
        self.assertFalse(chord.backup(path).exists())
        path.unlink()
        path.symlink_to(chord.layout("triton"))
        with self.assertRaises(ValueError):
            chord.apply("neptune")
        self.assertTrue(path.is_symlink())

    def test_failed_swap_leaves_the_original_alone(self):
        path = chord.layout("neptune")
        with patch.object(chord.os, "replace", side_effect=OSError("test filesystem error")):
            with self.assertRaises(OSError):
                chord.apply("neptune")
        self.assertEqual(path.read_bytes(), fixture())
        self.assertFalse(chord.backup(path).exists())


if __name__ == "__main__":
    unittest.main()
