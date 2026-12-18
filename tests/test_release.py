"""Exercise the release archive outside the source tree."""

import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipapp
import zipfile

from steamos_gamma import __version__, release


class Release(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = self.home / release.NAME
        self.app.write_bytes(release.payload())

    def test_archive_has_only_the_runtime_and_license(self):
        self.assertEqual(self.app.read_bytes(), release.payload())
        self.assertEqual(zipapp.get_interpreter(self.app), "/usr/bin/python3 -ISB")
        self.assertTrue(release.is_application(self.app))
        with zipfile.ZipFile(self.app) as archive:
            self.assertIsNone(archive.testzip())
            self.assertCountEqual(archive.namelist(), (
                "__main__.py", "manage.py", "LICENSE", "steamos_gamma/__init__.py",
                "steamos_gamma/steamos-gamma.service", "steamos_gamma/gamma.py",
                "steamos_gamma/chord.py", "steamos_gamma/control.py", "steamos_gamma/hud.py",
                "steamos_gamma/release.py", "steamos_gamma/shortcuts.py",
            ))
            for name in release.FILES:
                self.assertEqual(archive.read(name), (Path(__file__).resolve().parents[1] / name).read_bytes())

    def test_unrelated_zip_is_not_an_installation(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("__main__.py", "raise SystemExit(1)")
        self.app.write_bytes(stream.getvalue())
        self.assertFalse(release.is_application(self.app))

    def test_archive_can_install_update_and_remove_itself_offline(self):
        # The CLI, package resources, path checks and filesystem are real.
        # Stub the Linux user manager and library probes in a separate Python
        # process so this also exercises zipimport on non-SteamOS machines.
        bootstrap = """
import sys
from types import SimpleNamespace
from unittest.mock import patch
sys.argv = sys.argv[1:]
sys.path.insert(0, sys.argv[0])
import manage
def desktop(action, *args, **kwargs):
    assert action in ("show", "is-enabled", "is-active", "enable", "disable", "daemon-reload")
    return SimpleNamespace(returncode=3 if action == "is-active" else 0, stdout="loaded")
with (patch.object(manage, "systemctl", desktop), patch.object(manage, "use_system_python"),
      patch.object(manage.shutil, "which", return_value="/usr/bin/xprop"),
      patch.object(manage.hud, "load_libraries"), patch.object(manage.subprocess, "run",
      side_effect=AssertionError("unexpected external process"))):
    manage.main()
"""

        def invoke(path, *args):
            return subprocess.check_output(
                [sys.executable, "-ISB", "-c", bootstrap, path, *args], cwd=self.home, text=True,
                env=dict(os.environ, HOME=str(self.home), XDG_RUNTIME_DIR=str(self.home)))

        command = self.home / ".local/bin/steamos-gamma"
        unit = self.home / ".config/systemd/user/steamos-gamma.service"
        invoke(self.app, "install")
        self.assertEqual(command.read_bytes(), self.app.read_bytes())
        self.assertIn(" restore-chord", unit.read_text())
        self.app.unlink()
        version = subprocess.check_output([sys.executable, "-ISB", command, "--version"],
                                          cwd=self.home, text=True)
        self.assertEqual(version.strip(), f"steamos-gamma {__version__}")
        status = invoke(command, "status")
        self.assertIn("Game Mode inactive", status)
        self.assertIn("Quick Access with temporary Steam shortcuts", status)
        self.assertNotIn("Super", status)
        invoke(command, "install", "--keyboard")
        self.assertIn("steamos-gamma run --keyboard\n", unit.read_text())
        self.assertIn("Super + Left/Right", invoke(command, "status"))
        invoke(command, "install", "--passive")
        self.assertNotIn("--keyboard", unit.read_text())
        self.assertIn("passive Quick Access", invoke(command, "status"))
        self.assertNotIn("ExecStopPost=", unit.read_text())
        invoke(command, "install", "--grips")
        self.assertIn(" --grips", unit.read_text())
        self.assertIn("rear grips", invoke(command, "status"))
        self.assertNotIn("ExecStopPost=", unit.read_text())
        invoke(command, "install")
        self.assertIn(" restore-chord", unit.read_text())
        invoke(command, "uninstall")
        self.assertFalse(command.exists())
        self.assertFalse(unit.exists())
