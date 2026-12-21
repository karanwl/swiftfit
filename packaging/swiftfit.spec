# PyInstaller spec for the desktop builds. Run from the repository root after
# `npm run build` in frontend/:
#
#   cd backend && uv run --extra desktop --with pyinstaller \
#     pyinstaller --noconfirm --distpath ../dist --workpath ../build ../packaging/swiftfit.spec
#
# Produces a one-folder build (faster to start than one-file, and what the
# installers wrap): dist/SwiftFit/ on Windows and Linux, dist/SwiftFit.app on
# macOS.

import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
BACKEND = ROOT / "backend"
UI = ROOT / "frontend" / "out"
VERSION = re.search(r'__version__ = "([^"]+)"', (BACKEND / "app" / "version.py").read_text()).group(1)
if not (UI / "index.html").is_file():
    raise SystemExit("Build the UI first: cd frontend && npm ci && npm run build")

datas = [
    (str(UI), "ui"),
    (str(BACKEND / "alembic.ini"), "."),
    (str(BACKEND / "migrations"), "migrations"),
    (str(BACKEND / "app" / "data"), "app/data"),
    (str(BACKEND / "app" / "api" / "assistant-connector-guide.txt"), "app/api"),
    (str(ROOT / "packaging" / "swiftfit.png"), "."),
]
binaries = []
# The app imports much of itself lazily, inside functions; PyInstaller only
# follows top-level imports, so every module is listed.
hiddenimports = collect_submodules("app") + [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
]
for package in ("tzdata", "mcp", "langgraph", "langchain_core", "alembic", "pystray"):
    try:
        pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    except Exception:
        continue
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(BACKEND)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

icon = ROOT / "packaging" / ("swiftfit.icns" if sys.platform == "darwin" else "swiftfit.ico")
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SwiftFit",
    # No terminal window on Windows/macOS: the tray icon is the interface and
    # logs go to the data folder.
    console=sys.platform.startswith("linux"),
    icon=str(icon) if icon.exists() else None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="SwiftFit")

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="SwiftFit.app",
        icon=str(icon) if icon.exists() else None,
        bundle_identifier="org.swiftfit.desktop",
        info_plist={
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            # A menu-bar app: no Dock icon, the tray is the interface.
            "LSUIElement": True,
            "NSHighResolutionCapable": True,
        },
    )
