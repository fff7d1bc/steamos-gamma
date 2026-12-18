#!/usr/bin/python3 -ISB
"""Manage the gamma shortcut on this SteamOS device."""

import argparse
from contextlib import contextmanager
from importlib import resources
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

# Isolated Python omits the script directory when run from a source checkout.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from steamos_gamma import __version__, chord, control, gamma, hud, release


UNIT = "steamos-gamma.service"
TARGET = "gamescope-session.target"
MARKER = "# Installed by steamos-gamma-control"
SYSTEM_PATH = "/bin:/usr/bin:/sbin:/usr/sbin"
UNSET = ("LD_LIBRARY_PATH", "LD_PRELOAD", "PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV")
LEGACY_START = "%h/.local/share/steamos-gamma/control.py"
LEGACY_SCRIPTS = ("control.py", "gamma.py", "chord.py")


def systemctl(*args, check=True):
    return subprocess.run(["/usr/bin/systemctl", "--user", *args], check=check, text=True,
                          stdout=subprocess.PIPE)


def active(unit):
    return systemctl("is-active", "--quiet", unit, check=False).returncode == 0


def installed_paths():
    home = Path.home()
    return home / ".local/bin/steamos-gamma", home / ".config/systemd/user" / UNIT


@contextmanager
def replace_file(path, body, mode):
    """Keep the original inode available for rollback, even on a full disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        previous = Path(tmp) / "previous"
        staged.write_bytes(body)
        staged.chmod(mode)
        if path.exists():
            os.link(path, previous, follow_symlinks=False)
        staged.replace(path)
        try:
            yield
        except BaseException:
            if previous.exists():
                previous.replace(path)
            else:
                path.unlink(missing_ok=True)
            raise


def check_paths():
    command, unit = installed_paths()
    if command.is_symlink() or (command.exists() and
                                (not command.is_file() or not release.is_application(command))):
        raise RuntimeError(f"Unrecognized command at {command}. Leaving it alone.")
    if unit.is_symlink() or (unit.exists() and not unit.is_file()):
        raise RuntimeError(f"Unrecognized unit at {unit}. Leaving it alone.")
    body = unit.read_text() if unit.exists() else ""
    legacy = any(line.startswith("ExecStart=/usr/bin/python3 ") and LEGACY_START in line.split()
                 for line in body.splitlines())
    if unit.exists() and not (body.startswith(MARKER + "\n") or legacy):
        raise RuntimeError(f"Unrecognized unit at {unit}. Leaving it alone.")
    if legacy:
        folder = Path.home() / ".local/share/steamos-gamma"
        files = [folder / name for name in LEGACY_SCRIPTS]
        if folder.is_symlink() or any(p.is_symlink() or (p.exists() and not p.is_file()) for p in files):
            raise RuntimeError(f"Unexpected file or symlink in {folder}. Leaving it alone.")
        return command, unit, folder
    return command, unit, None


def remove_legacy(folder):
    # Only migrate a directory identified by its previous service definition.
    if folder is not None:
        for name in LEGACY_SCRIPTS:
            (folder / name).unlink(missing_ok=True)
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()


def service_definition(args):
    template = resources.files("steamos_gamma").joinpath(UNIT).read_text(encoding="utf-8")
    lines = [MARKER]
    for line in template.splitlines():
        if line.startswith("ExecStart="):
            if args.mode != "chord":
                line += f" --{args.mode}"
            if args.keyboard:
                line += " --keyboard"
            if args.no_hud:
                line += " --no-hud"
        elif line.startswith("ExecStopPost=") and args.mode != "chord":
            # Only the default mode changes a Steam layout.
            continue
        lines.append(line)
    return ("\n".join(lines) + "\n").encode()


def uses_steam_shortcuts(service):
    # Older units ran passively unless they explicitly set --steam-chord.
    return "--steam-chord" in service or " restore-chord" in service


def install_files(command, unit, body):
    """Keep the previous launch command usable if staging or enablement fails."""
    link = unit.parent / (TARGET + ".wants") / UNIT
    had_link = link.exists() or link.is_symlink()
    loaded = False
    try:
        with replace_file(command, release.payload(), 0o755), replace_file(unit, body, 0o644):
            loaded = True
            systemctl("daemon-reload")
            systemctl("enable", UNIT)
    except (OSError, subprocess.SubprocessError, KeyboardInterrupt):
        if not had_link and link.is_symlink() and link.resolve() == unit.resolve():
            link.unlink()
        if loaded:
            systemctl("daemon-reload", check=False)
        raise


def install(args):
    command, unit, legacy = check_paths()
    target = systemctl("show", TARGET, "--property=LoadState", "--value").stdout.strip()
    if target != "loaded":
        raise RuntimeError(f"{TARGET} is unavailable. Check this machine's Game Mode startup.")
    if not shutil.which("/usr/bin/xprop"):
        raise RuntimeError("The target needs the SteamOS copy of /usr/bin/xprop.")
    if not args.no_hud:
        hud.load_libraries()
    start = not args.next_session and active(TARGET)
    if start:
        # Leave an existing installation intact if this session cannot use it.
        print(gamma.wayland_info(gamma.inspect_display(), keyboard=args.keyboard))
    install_files(command, unit, service_definition(args))
    remove_legacy(legacy)
    if start and active(TARGET):
        systemctl("restart", UNIT)
        if not active(UNIT):
            raise RuntimeError(f"Check journalctl --user -u {UNIT}.")
        print(f"Enabled steamos-gamma {__version__} in Game Mode.")
    else:
        print(f"Enabled steamos-gamma {__version__} for the next Game Mode session.")
    print(f"To remove it, run {shlex.quote(str(command))} uninstall")


def reset_service_gamma():
    if active(TARGET):
        try:
            state = gamma.inspect_display()
            missing_slider = (state.owner == "missing" and
                              Path(state.look[1]).parent == gamma.slider_dir(state.display))
            if state.owner == "slider" or missing_slider:
                print(gamma.reset(state))
            elif state.owner == "trial":
                # A trial may be about to restore one of the service's curves.
                return
        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
            # Leave recovery metadata intact when the compositor is unavailable.
            print(f"Could not verify color reset. Keeping the session curves. {exc}", file=sys.stderr)
            return
    gamma.clear_slider_cache()


def uninstall():
    command, unit, legacy = check_paths()
    if unit.exists():
        restore = uses_steam_shortcuts(unit.read_text())
        systemctl("disable", "--now", UNIT)
        if restore:
            try:
                control.restore_chord()
            except (OSError, RuntimeError, ValueError) as exc:
                print(f"Could not verify shortcut recovery. Saved originals were kept. {exc}", file=sys.stderr)
        reset_service_gamma()
        remove_legacy(legacy)
        unit.unlink()
        systemctl("daemon-reload")
    elif not command.exists():
        print("No user service installed.")
        return
    # The running Python application can remove its own archive last.
    command.unlink(missing_ok=True)
    print("Removed the user service and helper.")


def status():
    command, unit = installed_paths()
    keyboard = False
    enabled = unit.exists() and systemctl("is-enabled", "--quiet", UNIT, check=False).returncode == 0
    running = active(UNIT)
    print(f"steamos-gamma {__version__}")
    print(f"Python {sys.version.split()[0]} at {sys.executable}, PATH={os.environ['PATH']}")
    print("User service", "running" if running else "stopped",
          "(enabled)" if enabled else "(disabled)" if unit.exists() else "(not installed)")
    if unit.is_file():
        service = unit.read_text()
        mode = ("Quick Access with temporary Steam shortcuts" if uses_steam_shortcuts(service) else
                "rear grips" if "--grips" in service else "passive Quick Access")
        keyboard = "--keyboard" in service
        if keyboard:
            mode += " and Super + Left/Right"
        print("Installed controls", mode)
        if not command.is_file() or command.read_bytes() != release.payload():
            print("The installed helper differs from this copy. Re-run install to update it.")
    for model, label in chord.MODELS.items():
        if chord.backup(chord.layout(model)).exists():
            print(f"{label} Steam shortcut layout has a saved original (active or pending recovery).")
    if not active(TARGET):
        print("Game Mode inactive. Start Game Mode to check the controller and gamma.")
        return
    print("Game Mode active")
    print("Supported HID interfaces open in Steam", len(control.steam_devices()))
    state = gamma.inspect_display()
    print(f"Gamescope {state.display} — {state.describe()}")
    for item in gamma.color_info(state.display):
        print(item)
    print(gamma.wayland_info(state, keyboard=keyboard))


def execute(args):
    try:
        if args.action == "status":
            status()
        elif args.action == "install":
            install(args)
        elif args.action == "uninstall":
            uninstall()
        elif args.action == "reset":
            print(gamma.reset(gamma.inspect_display()))
        elif args.action == "restore-chord":
            control.restore_chord()
        elif args.action == "demo":
            control.demo()
        else:
            control.start(args)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as exc:
        sys.stdout.flush()
        sys.exit(f"steamos-gamma: {exc}")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog="https://github.com/fff7d1bc/steamos-gamma")
    parser.add_argument("--version", action="version", version=f"steamos-gamma {__version__}")
    parser.add_argument("--keep-path", action="store_true",
                        help="keep PATH for this invocation only. The installed service uses system paths")
    actions = parser.add_subparsers(dest="action", required=True)
    for action, description in (
        ("install", "enable the user service or update it with the selected options"),
        ("uninstall", "stop the service, restore its changes and remove it"),
        ("trial", "try live gamma for two minutes and restore automatically"),
        ("status", "check the service, controller and Gamescope color settings"),
        ("reset", "clear the gamma adjustment in Game Mode"),
        ("demo", "show a three-second preview without changing gamma"),
        ("restore-chord", "recover a saved Steam layout after an interrupted trial"),
        ("run", "run the Game Mode service in the foreground"),
    ):
        sub = actions.add_parser(action, help=description, description=description.capitalize())
        if action in ("install", "trial", "run"):
            sub.epilog = ("Quick Access + left stick is the default. The helper temporarily adjusts "
                          "Steam's global shortcuts to keep menus closed. Per-game bindings stay unchanged.")
            buttons = sub.add_mutually_exclusive_group()
            buttons.add_argument("--passive", dest="mode", action="store_const", const="passive",
                                 default="chord", help="use Quick Access without changing Steam files")
            buttons.add_argument("--grips", dest="mode", action="store_const", const="grips",
                                 help="use L5 with R4/R5 without changing Steam files")
            # Accept existing service units and commands without advertising a redundant option.
            buttons.add_argument("--steam-chord", dest="mode", action="store_const", const="chord",
                                 help=argparse.SUPPRESS)
            sub.add_argument("--keyboard", action="store_true",
                             help="also use Super + Left/Right, one step per tap")
            sub.add_argument("--no-hud", action="store_true", help="skip the on-screen bar")
        if action == "trial":
            sub.add_argument("--seconds", type=int, default=120, help="duration including controller wake-up")
            sub.add_argument("--trace", action="store_true", help="log backlight, stick direction and gamma")
        elif action == "install":
            sub.add_argument("--next-session", action="store_true", help="enable without starting now")
        elif action == "run":
            sub.set_defaults(trace=False, seconds=None)
    args = parser.parse_args(argv)
    if args.action == "trial" and args.seconds < 1:
        parser.error("--seconds requires a positive duration")
    return args


def use_system_python(keep_path=False):
    if sys.platform != "linux":
        sys.exit("Run this command on the SteamOS device as the logged-in user.")
    # Also cover a local 'python3 manage.py ...' launched from Homebrew.
    clean = {k: v for k, v in os.environ.items() if k not in UNSET}
    if not keep_path or not clean.get("PATH"):
        clean["PATH"] = SYSTEM_PATH
    if (not os.path.samefile(sys.executable, "/usr/bin/python3") or not sys.flags.isolated
            or not sys.flags.no_site or not sys.flags.dont_write_bytecode or clean != dict(os.environ)):
        os.execve("/usr/bin/python3", ["/usr/bin/python3", "-ISBu", str(Path(sys.argv[0]).resolve()),
                                      *sys.argv[1:]], clean)


def main():
    args = parse_args()
    use_system_python(args.keep_path)
    execute(args)


if __name__ == "__main__":
    sys.exit(main())
