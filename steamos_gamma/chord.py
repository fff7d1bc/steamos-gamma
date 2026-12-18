"""Temporary Steam Input chord adjustment for the current controller.

Steam opens the stock chord VDF when Quick Access goes down. Give its left
stick two empty actions while connected, and put the original file back when
the controller or helper goes away. All writes require control.live_slider's
single-instance lock.
"""

import hashlib
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from textwrap import indent


MODELS = {"neptune": "Deck", "triton": "Puck"}


def layout(model):
    root = Path.home() / ".steam/steam/controller_base"
    if not root.is_dir():
        root = Path.home() / ".local/share/Steam/controller_base"
    return root / f"chord_{model}.vdf"


def backup(path):
    return path.with_name(f".steamos-gamma-{path.name}.original")


def with_chords(original, model):
    """Recognize only the two stock joystick layouts. Preserve all other bytes."""
    if model not in MODELS:
        raise ValueError("Unsupported controller")
    newline = b"\r\n" if b"\r\n" in original else b"\n"
    text = original.replace(newline, b"\n").decode("utf-8")
    if "\r" in text or text.encode().replace(b"\n", newline) != original:
        raise ValueError("Unknown line endings")

    def only(pattern, source, field):
        matches = list(re.finditer(pattern, source, re.MULTILINE | re.DOTALL))
        if len(matches) != 1:
            raise ValueError(f"Unrecognized or ambiguous {field}")
        return matches[0]

    kind = only(r'^\s*"controller_type"\s+"([^"]+)"', text, "controller type")
    if kind[1] != "controller_" + model:
        raise ValueError("Unexpected controller type")
    # 'dpad' is Steam Input's mode for both sticks-as-buttons and the actual
    # D-pad. Locate the group by its source, never by group number alone.
    source = only(r'^\s*"(\d+)"\s+"joystick active"', text, "left stick")
    group = only(r'^\t"group"\s*\{\s*"id"\s*"' + source[1] +
                 r'"\s*"mode"\s*"dpad".*?^\t\}', text, "stick button group")
    inputs = only(r'^\t\t"inputs"\s*\{\n(.*?)^\t\t\}', group[0], "stick inputs")
    up, down = (("brightness_up", "brightness_down") if model == "neptune"
                else ("VOLUME_UP", "VOLUME_DOWN"))
    if not all(token in inputs[1] for token in ('"dpad_north"', '"dpad_south"', up, down)):
        raise ValueError("Unknown vertical shortcut layout")
    # Deck ships empty west/east blocks. Puck omits both. An occupied
    # direction (including a future Valve shortcut) is never replaced.
    vertical = re.sub(r'^\t\t\t"dpad_(?:west|east)"\s*\{\s*\}\n', "", inputs[1],
                      flags=re.MULTILINE)
    directions = re.findall(r'\bdpad_\w+\b', vertical, re.IGNORECASE)
    if directions != ["dpad_north", "dpad_south"]:
        raise ValueError("Horizontal stick bindings are already in use or the layout changed")

    def empty(direction):
        # Same Start_Press action that Steam uses for a short press of B.
        block = '"binding"\t\t"controller_action empty_binding"\n'
        for key in ("bindings", "Start_Press", "activators", "dpad_" + direction):
            block = f'"{key}"\n{{\n' + indent(block, "\t") + "}\n"
        return indent(block, "\t\t\t")

    start, end = group.start() + inputs.start(1), group.start() + inputs.end(1)
    result = text[:start] + empty("west") + empty("east") + vertical + text[end:]
    return result.encode().replace(b"\n", newline)


def read(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > 128 * 1024:
        raise ValueError(f"Expected a regular Steam layout owned by this user at {path}")
    return path.read_bytes()


def restore(model):
    path = layout(model)
    saved = backup(path)
    try:
        original = read(saved)
    except FileNotFoundError:
        return
    current = read(path)
    if current == original:
        saved.unlink()
    elif current == with_chords(original, model):
        os.replace(saved, path)
        print(f"Restored {path.name}.", flush=True)
    else:
        # Keep a Steam update or manual edit. Archive the old original so
        # the new layout can be evaluated afresh on the next connection.
        archive = saved.with_suffix("." + hashlib.sha256(original).hexdigest()[:16] + ".saved")
        if not archive.exists():
            os.link(saved, archive)
        if read(archive) != original:
            raise ValueError(f"Existing archive differs. Kept the original at {saved}")
        saved.unlink()
        raise ValueError(f"{path.name} changed externally. Kept it and saved the old file at {archive}")


def restore_all():
    errors = []
    for model in MODELS:
        try:
            restore(model)
        except (OSError, ValueError) as exc:
            errors.append(str(exc))
    if errors:
        raise RuntimeError("\n".join(errors))


def apply(model):
    path = layout(model)
    original = read(path)
    modified = with_chords(original, model)
    saved = backup(path)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_bytes(modified)
        staged.chmod(stat.S_IMODE(path.stat().st_mode))
        # Keep the actual original inode, including its mode and mtime.
        # link() fails if there is an unresolved backup.
        os.link(path, saved, follow_symlinks=False)
        try:
            if not saved.samefile(path) or read(saved) != original:
                raise ValueError("Steam changed the layout during setup")
            os.replace(staged, path)
        except (OSError, ValueError):
            # Never discard the original after a successful replacement.
            if saved.samefile(path):
                saved.unlink()
            raise


class SteamChord:
    """One connected controller at a time, with passive input as fallback."""

    def __init__(self):
        self.model = None

    def __enter__(self):
        try:
            restore_all()
        except RuntimeError as exc:
            print(exc, file=sys.stderr)
        return self

    def __exit__(self, *_):
        self.disconnect()

    def connect(self, size):
        model = "neptune" if size == 64 else "triton"
        try:
            apply(model)
            self.model = model
            print(f"Enabled Steam shortcut for {MODELS[model]} ({layout(model).name}).",
                  flush=True)
        except (OSError, ValueError) as exc:
            print(f"Leaving Steam's layout alone. The shortcut guide may appear. {exc}", file=sys.stderr)

    def disconnect(self):
        if self.model:
            model, self.model = self.model, None
            try:
                restore(model)
            except (OSError, ValueError) as exc:
                print(f"Steam layout cleanup needs attention. {exc}", file=sys.stderr)
