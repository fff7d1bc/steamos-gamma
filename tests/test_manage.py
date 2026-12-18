"""Install into a temporary home. Never call systemctl or change a real display."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import manage
from steamos_gamma import control, gamma, release
from tests.test_gamma import Display, mock_wayland


def write_file(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)


class Manage(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, HOME=home, XDG_RUNTIME_DIR=home))
        self.ctl = self.enterContext(patch.object(manage, "systemctl"))
        self.ctl.return_value = subprocess.CompletedProcess([], 0, stdout="loaded\n")
        self.enterContext(patch.object(manage.shutil, "which", return_value="/usr/bin/xprop"))
        self.enterContext(patch.object(manage.hud, "load_libraries"))
        self.server = Display()
        self.enterContext(patch.object(gamma, "xprop", self.server.xprop))
        self.control = mock_wayland(self)
        self.args = manage.parse_args(["install"])
        self.command, self.unit = manage.installed_paths()

    def commands(self):
        return [call.args[0] for call in self.ctl.call_args_list]

    def test_trace_is_forwarded_to_a_trial_but_cannot_be_installed(self):
        options = manage.parse_args(["trial", "--trace"])
        self.assertTrue(options.trace)
        self.assertEqual(options.mode, "chord")
        self.assertEqual(options.seconds, 120)
        with patch.object(control, "start") as start:
            manage.execute(options)
            start.assert_called_once_with(options)
        for args in (["install", "--trace"], ["install", "host"], ["trial", "--seconds", "0"],
                     ["trial", "--next-session"], ["install", "--grips", "--steam-chord"],
                     ["uninstall", "--steam-chord"], ["run", "--trace"]):
            with self.subTest(args=args), patch("sys.stderr"), self.assertRaises(SystemExit) as exc:
                manage.parse_args(args)
            self.assertEqual(exc.exception.code, 2)

    def test_control_modes_are_consistent_and_exclusive(self):
        for action in ("install", "trial", "run"):
            with self.subTest(action=action):
                default = manage.parse_args([action])
                self.assertEqual(default.mode, "chord")
                self.assertEqual(manage.parse_args([action, "--steam-chord"]), default)
                for mode in ("grips", "passive"):
                    self.assertEqual(manage.parse_args([action, "--" + mode]).mode, mode)
                for other in ("--grips", "--steam-chord"):
                    with patch("sys.stderr"), self.assertRaises(SystemExit):
                        manage.parse_args([action, "--passive", other])

    def test_keyboard_is_optional_with_every_controller_mode(self):
        for action in ("install", "trial", "run"):
            self.assertFalse(manage.parse_args([action]).keyboard)
        for flags in ([], ["--grips"], ["--passive"]):
            args = manage.parse_args(["install", *flags, "--keyboard", "--no-hud"])
            unit = manage.service_definition(args).decode()
            launch = next(line for line in unit.splitlines() if line.startswith("ExecStart="))
            parsed = manage.parse_args(launch.split("steamos-gamma ")[1].split())
            self.assertTrue(parsed.keyboard and parsed.no_hud)
            self.assertEqual(parsed.mode, args.mode)
            self.assertEqual("ExecStopPost=" in unit, not flags)
            self.assertEqual(unit.count("--keyboard"), 1)
        with patch.object(control, "run") as run, patch.object(control.signal, "signal"):
            manage.execute(manage.parse_args(["trial", "--keyboard"]))
            self.assertTrue(run.call_args.kwargs["keyboard"])

    def test_command_and_service_use_the_system_runtime(self):
        env = dict(PATH="/home/linuxbrew/.linuxbrew/bin:/bin", PYTHONHOME="/home/linuxbrew",
                   PYTHONPATH="/home/linuxbrew/mock", VIRTUAL_ENV="/home/linuxbrew/mock",
                   LD_LIBRARY_PATH="/home/linuxbrew/mock", LD_PRELOAD="extra.so")
        with (patch.dict(os.environ, env), patch("sys.platform", "linux"),
              patch("sys.argv", ["steamos-gamma.pyz", "status"]), patch("os.execve") as run):
            manage.use_system_python()
        binary, args, clean = run.call_args.args
        self.assertEqual(binary, "/usr/bin/python3")
        self.assertEqual(args, [binary, "-ISBu", str(Path("steamos-gamma.pyz").resolve()), "status"])
        self.assertEqual(clean["PATH"], "/bin:/usr/bin:/sbin:/usr/sbin")
        self.assertFalse(set(manage.UNSET).intersection(clean))
        unit = manage.service_definition(self.args).decode()
        self.assertIn("Environment=PATH=" + manage.SYSTEM_PATH, unit)
        self.assertIn("UnsetEnvironment=" + " ".join(manage.UNSET), unit)
        self.assertIn("ExecStart=/usr/bin/python3 -I -S -B -u %h/.local/bin/steamos-gamma run", unit)

    def test_explicit_keep_path_applies_only_to_the_invocation(self):
        path = "/custom/bin:/usr/bin"
        with (patch.dict(os.environ, PATH=path, PYTHONPATH="/custom/lib"),
              patch("sys.platform", "linux"), patch("os.execve") as run):
            manage.use_system_python(keep_path=True)
        binary, _, clean = run.call_args.args
        self.assertEqual(binary, "/usr/bin/python3")
        self.assertEqual(clean["PATH"], path)
        self.assertNotIn("PYTHONPATH", clean)
        self.assertNotIn("/custom", manage.service_definition(self.args).decode())

    def test_installs_updates_and_removes_only_owned_files(self):
        manage.install(self.args)
        self.assertIn("enable", self.commands())
        self.assertIn("restart", self.commands())
        self.assertIn("PartOf=gamescope-session.target", self.unit.read_text())
        self.assertIn("WantedBy=gamescope-session.target", self.unit.read_text())
        self.assertNotIn("--grips", self.unit.read_text())
        self.assertEqual(self.command.read_bytes(), release.payload())
        self.assertTrue(os.access(self.command, os.X_OK))
        self.args = manage.parse_args(["install", "--grips", "--no-hud"])
        manage.install(self.args)
        self.assertIn("steamos-gamma run --grips --no-hud", self.unit.read_text())
        note = self.command.with_name("notes")
        note.write_text("keep")
        gamma.Slider().step(1)
        cache = Path(self.server.marker[1])
        extra = cache.with_name("2.00.cube")
        extra.write_text("foreign")
        manage.uninstall()
        self.assertIn("disable", self.commands())
        self.assertIsNone(self.server.marker)
        self.control.unset.assert_called_once_with()
        self.assertFalse(self.server.writes)
        self.assertFalse(self.unit.exists())
        self.assertFalse(cache.exists())
        self.assertEqual(extra.read_text(), "foreign")
        self.assertEqual(list(self.command.parent.iterdir()), [note])
        manage.uninstall()

    def test_desktop_skips_immediate_start_and_reset(self):
        with (patch.object(manage, "active", return_value=False),
              patch.object(gamma, "wayland_info") as probe):
            manage.install(self.args)
            self.assertIn("enable", self.commands())
            self.assertNotIn("restart", self.commands())
            manage.uninstall()
            probe.assert_not_called()
        self.assertEqual(self.server.writes, [])

    def test_enable_only_leaves_game_mode_running(self):
        self.args.next_session = True
        with patch.object(gamma, "wayland_info") as probe:
            manage.install(self.args)
            probe.assert_not_called()
        self.assertIn("enable", self.commands())
        self.assertNotIn("restart", self.commands())

    def test_incompatible_game_mode_cannot_replace_an_installation(self):
        manage.install(self.args)
        old = self.command.stat()
        previous = self.unit.read_bytes()
        self.ctl.reset_mock()
        self.args.mode = "passive"
        with patch.object(gamma, "connect_wayland", side_effect=gamma.UnsupportedLook("v5 required")):
            with self.assertRaisesRegex(gamma.UnsupportedLook, "v5"):
                manage.install(self.args)
        self.assertEqual(self.command.stat().st_ino, old.st_ino)
        self.assertEqual(self.unit.read_bytes(), previous)
        self.assertNotIn("restart", self.commands())
        self.assertNotIn("enable", self.commands())
        self.assertNotIn("daemon-reload", self.commands())

    def test_default_shortcut_includes_stop_and_uninstall_recovery(self):
        manage.install(self.args)
        body = self.unit.read_text()
        self.assertIn("steamos-gamma run\n", body)
        self.assertNotIn("--steam-chord", body)
        self.assertIn("ExecStopPost=/usr/bin/python3 -I -S -B -u ", body)
        self.assertIn("steamos-gamma restore-chord", body)
        self.assertTrue(release.is_application(self.command))
        with patch.object(control, "restore_chord") as restore:
            manage.uninstall()
            restore.assert_called_once_with()
        self.assertFalse(self.unit.exists())

    def test_passive_and_grips_services_do_not_touch_steam_on_stop_or_uninstall(self):
        for flag in ("--passive", "--grips"):
            with self.subTest(flag=flag), patch.object(control, "restore_chord") as restore:
                manage.install(manage.parse_args(["install", flag, "--no-hud"]))
                body = self.unit.read_text()
                self.assertIn(f"steamos-gamma run {flag} --no-hud", body)
                self.assertNotIn("ExecStopPost=", body)
                manage.uninstall()
                restore.assert_not_called()

    def test_recognize_units_from_before_the_default_changed(self):
        old = "ExecStart=/usr/bin/python3 -I -S -B -u %h/.local/bin/steamos-gamma run"
        self.assertFalse(manage.uses_steam_shortcuts(old))
        self.assertTrue(manage.uses_steam_shortcuts(old + " --steam-chord"))

    def test_uninstall_leaves_legacy_gamma_file_alone(self):
        manage.install(self.args)
        path = gamma.legacy_path(":0")
        gamma.write_cube(path, 1.2, None)
        self.server.look = ["8s", str(path)]
        manage.uninstall()
        self.assertTrue(path.exists())
        self.assertEqual(self.server.writes, [])

    def test_removal_still_works_after_a_gamescope_api_change(self):
        manage.install(self.args)
        gamma.Slider().step(1)
        active = Path(self.server.marker[1])
        with (patch.object(gamma, "inspect_display", side_effect=RuntimeError("Display unavailable")),
              patch("sys.stderr") as errors):
            manage.uninstall()
        self.assertIn("Could not verify color reset", str(errors.write.call_args_list))
        self.assertFalse(self.unit.exists())
        self.assertFalse(self.command.exists())
        self.assertTrue(active.exists())
        gamma.reset(gamma.inspect_display())
        self.assertIsNone(self.server.marker)

    def test_no_session_target(self):
        self.ctl.return_value.stdout = "not-found\n"
        with self.assertRaisesRegex(RuntimeError, manage.TARGET):
            manage.install(self.args)
        self.assertFalse(self.unit.exists())
        self.assertFalse(self.command.exists())

    def test_preserve_unrecognized_service(self):
        write_file(self.unit, b"different")
        with self.assertRaisesRegex(RuntimeError, "Unrecognized"):
            manage.install(self.args)
        with self.assertRaisesRegex(RuntimeError, "Unrecognized"):
            manage.uninstall()
        self.assertEqual(self.unit.read_text(), "different")
        self.ctl.assert_not_called()

    def test_existing_unrelated_command_or_symlink_is_preserved(self):
        other = self.command.with_name("another-command")
        write_file(other, b"my data")
        for symlink in (False, True):
            with self.subTest(symlink=symlink):
                if symlink:
                    self.command.symlink_to(other)
                else:
                    self.command.write_bytes(other.read_bytes())
                with self.assertRaisesRegex(RuntimeError, "Unrecognized command"):
                    manage.install(self.args)
                with self.assertRaisesRegex(RuntimeError, "Unrecognized command"):
                    manage.uninstall()
                self.assertEqual(self.command.read_bytes(), b"my data")
                self.assertEqual(self.command.is_symlink(), symlink)
                self.command.unlink()
        self.ctl.assert_not_called()

    def legacy_install(self):
        folder = Path.home() / ".local/share/steamos-gamma"
        for name in manage.LEGACY_SCRIPTS:
            write_file(folder / name, b"# previous version")
        body = (manage.MARKER + "\n[Service]\nExecStart=/usr/bin/python3 -I -S -B -u "
                "%h/.local/share/steamos-gamma/control.py --live --session --steam-chord\n")
        write_file(self.unit, body.encode())
        return folder

    def test_deferred_upgrade_preserves_old_session_and_unrelated_files(self):
        folder = self.legacy_install()
        note = folder / "notes"
        note.write_text("keep")
        curve = gamma.slider_dir(":0") / "1.25.cube"
        gamma.write_cube(curve, 1.25, None)
        self.server.look = ["8s", str(curve)]
        with self.assertRaisesRegex(gamma.UnsupportedLook, "older"):
            manage.install(self.args)
        self.assertTrue((folder / "control.py").is_file())
        self.assertFalse(self.command.exists())
        self.args.next_session = True
        manage.install(self.args)
        self.assertEqual(list(folder.iterdir()), [note])
        self.assertEqual(self.command.read_bytes(), release.payload())
        self.assertNotIn(manage.LEGACY_START, self.unit.read_text())
        self.assertNotIn("restart", self.commands())
        self.assertNotIn("stop", self.commands())
        self.assertEqual(self.server.writes, [])
        self.assertEqual(gamma.inspect_display().value, 1.25)

    def test_legacy_uninstall_needs_no_installed_archive(self):
        folder = self.legacy_install()
        manage.uninstall()
        self.assertFalse(folder.exists())
        self.assertFalse(self.unit.exists())
        self.assertFalse(self.command.exists())

    def test_never_follow_symlinks_during_migration(self):
        folder = self.legacy_install()
        (folder / "gamma.py").unlink()
        (folder / "gamma.py").symlink_to(self.unit)
        with self.assertRaisesRegex(RuntimeError, "symlink"):
            manage.install(self.args)
        with self.assertRaisesRegex(RuntimeError, "symlink"):
            manage.uninstall()
        self.assertTrue(self.unit.exists())
        self.ctl.assert_not_called()

    def test_old_filenames_without_a_legacy_service_are_untouched(self):
        folder = self.legacy_install()
        self.unit.unlink()
        manage.install(self.args)
        manage.uninstall()
        self.assertCountEqual([p.name for p in folder.iterdir()], manage.LEGACY_SCRIPTS)

    def test_enable_failure_rolls_back_migration_and_new_link(self):
        folder = self.legacy_install()
        original = self.unit.read_bytes()
        link = self.unit.parent / (manage.TARGET + ".wants") / manage.UNIT

        def fail_enable(action, *args, **kwargs):
            if action == "enable":
                link.parent.mkdir()
                link.symlink_to(self.unit)
                raise subprocess.CalledProcessError(1, ["systemctl", action])
            return self.ctl.return_value

        self.ctl.side_effect = fail_enable
        with self.assertRaises(subprocess.CalledProcessError):
            manage.install(self.args)
        self.assertFalse(link.is_symlink())
        self.assertEqual(self.unit.read_bytes(), original)
        self.assertFalse(self.command.exists())
        self.assertCountEqual([p.name for p in folder.iterdir()], manage.LEGACY_SCRIPTS)
        self.assertNotIn("restart", self.commands())

    def test_unit_write_failure_preserves_previous_command_and_unit(self):
        manage.install(self.args)
        original = self.unit.read_bytes()
        self.ctl.reset_mock()
        original_command = self.command.stat()
        write = manage.replace_file

        def fail_unit(path, data, mode):
            if path == self.unit:
                raise OSError("no space left")
            return write(path, data, mode)

        self.args.mode = "grips"
        with (patch.object(manage, "replace_file", side_effect=fail_unit),
              patch.object(release, "payload", return_value=b"replacement"),
              self.assertRaisesRegex(OSError, "no space")):
            manage.install(self.args)
        self.assertEqual(self.command.read_bytes(), release.payload())
        self.assertEqual(self.command.stat().st_ino, original_command.st_ino)
        self.assertTrue(os.access(self.command, os.X_OK))
        self.assertEqual(self.unit.read_bytes(), original)
        self.assertNotIn("restart", self.commands())


if __name__ == "__main__":
    unittest.main()
