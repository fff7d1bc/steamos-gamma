"""Build the same self-contained Python application for download and installation."""

import hashlib
import io
from pathlib import Path
import zipfile
import zipimport


NAME = "steamos-gamma.pyz"
MARKER = b"steamos-gamma-control"
ENTRY_POINT = b"from manage import main\nraise SystemExit(main())\n"
FILES = (
    "LICENSE",
    "manage.py",
    "steamos_gamma/__init__.py",
    "steamos_gamma/chord.py",
    "steamos_gamma/control.py",
    "steamos_gamma/gamma.py",
    "steamos_gamma/hud.py",
    "steamos_gamma/release.py",
    "steamos_gamma/shortcuts.py",
    "steamos_gamma/steamos-gamma.service",
)


def payload():
    if __spec__ and isinstance(__spec__.loader, zipimport.zipimporter):
        return Path(__spec__.loader.archive).read_bytes()

    root = Path(__file__).resolve().parents[1]
    stream = io.BytesIO()
    stream.write(b"#!/usr/bin/python3 -ISB\n")
    with zipfile.ZipFile(stream, "w") as archive:
        archive.comment = MARKER
        # Fixed member order, metadata and uncompressed bytes make the
        # checksum independent of file dates, permissions and zlib versions.
        for name in ("__main__.py", *FILES):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, ENTRY_POINT if name == "__main__.py" else (root / name).read_bytes())
    return stream.getvalue()


def is_application(path):
    """Recognize previous releases without executing an existing file."""
    try:
        with zipfile.ZipFile(path) as archive:
            return (archive.comment == MARKER and "__main__.py" in archive.namelist()
                    and "steamos_gamma/__init__.py" in archive.namelist())
    except zipfile.BadZipFile:
        return False


def build():
    path = Path(__file__).resolve().parents[1] / "build" / NAME
    data = payload()
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o755)
    checksum = f"{hashlib.sha256(data).hexdigest()}  {NAME}\n"
    manifest = path.with_suffix(".pyz.sha256")
    manifest.write_text(checksum, encoding="ascii")
    manifest.chmod(0o644)
    print(checksum, end="")


if __name__ == "__main__":
    build()
