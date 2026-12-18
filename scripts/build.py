#!/usr/bin/env python3
"""Build the plugin's release zip, or print a version's release notes.

    python scripts/build.py              # dist/eddb2-edmc-plugin-<version>.zip
    python scripts/build.py --version    # the version in eddb2/load.py
    python scripts/build.py --notes      # its section of CHANGELOG.md

The zip holds an eddb2/ folder (load.py, LICENSE, README.md) to unzip into
EDMC's plugins folder. Its entries have fixed timestamps, so building the
same source twice gives the same file. Standard library only.
"""

import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = {"eddb2/load.py": ROOT / "eddb2" / "load.py", "eddb2/LICENSE": ROOT / "LICENSE", "eddb2/README.md": ROOT / "README.md"}


def version() -> str:
    m = re.search(r'^VERSION\s*=\s*"(\d+\.\d+\.\d+)"', (ROOT / "eddb2" / "load.py").read_text(encoding="utf-8"), re.M)
    if not m:
        sys.exit('no VERSION = "x.y.z" in eddb2/load.py')
    return m.group(1)


def notes(v: str) -> str:
    """The CHANGELOG.md section for version v (between its heading and the next)."""
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    m = re.search(rf"^## \[?{re.escape(v)}\]?[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not m or not m.group(1).strip():
        sys.exit(f"CHANGELOG.md has no notes for {v}")
    return m.group(1).strip() + "\n"


def build(v: str) -> Path:
    out = ROOT / "dist" / f"eddb2-edmc-plugin-{v}.zip"
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, path in FILES.items():
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, path.read_bytes())
    return out


if __name__ == "__main__":
    v = version()
    if "--version" in sys.argv:
        print(v)
    elif "--notes" in sys.argv:
        sys.stdout.write(notes(v))
    else:
        notes(v)  # every release needs notes
        print(build(v).relative_to(ROOT))
