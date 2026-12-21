"""Write a release version into the source tree before a build.

    python packaging/stamp_version.py 1.2.3

The release workflow runs this with the version from the git tag, so tagging
is the whole release step. It writes backend/app/version.py (which the app,
pyproject.toml and the macOS bundle read) and frontend/package.json.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def stamp(version: str) -> None:
    if not SEMVER.match(version):
        raise SystemExit(f"Not a release version (expected 1.2.3): {version!r}")
    source = ROOT / "backend" / "app" / "version.py"
    text, count = re.subn(r'__version__ = "[^"]*"', f'__version__ = "{version}"', source.read_text())
    if count != 1:
        raise SystemExit(f"Could not find __version__ in {source}")
    source.write_text(text)
    package = ROOT / "frontend" / "package.json"
    data = json.loads(package.read_text())
    data["version"] = version
    package.write_text(json.dumps(data, indent=2) + "\n")
    print(f"Stamped version {version}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    stamp(sys.argv[1])
