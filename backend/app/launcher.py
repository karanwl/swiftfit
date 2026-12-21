"""`swiftfit`: start SwiftFit on this computer and open it in the browser.

This is what the desktop installers run, and what `uv run swiftfit` runs from
a checkout. It:

1. picks the data folder (the OS's usual place for app data, or
   `SWIFTFIT_DATA_DIR`), which holds the database, the generated secrets and
   the logs, so copying that folder is a complete backup;
2. refuses to start a second copy: if SwiftFit is already running it just
   opens the browser on it;
3. picks a port (8000, or the next free one) on 127.0.0.1;
4. starts the server (which migrates the database first), opens the browser
   once it answers, and shows a tray icon with Open and Quit when the
   optional `desktop` extra is installed and there is a display.

`swiftfit backup [FOLDER]` writes a consistent copy of the database and the
secrets file, safe to run while SwiftFit is open.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import logging
import logging.handlers
import os
import shutil
import socket
import sqlite3
import sys
import threading
import time
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path

APP_NAME = "SwiftFit"
DEFAULT_PORT = 8000
PORT_ATTEMPTS = 50
INSTANCE_FILE = "instance.json"

logger = logging.getLogger("swiftfit.launcher")


def default_data_dir() -> Path:
    """Where this OS keeps an app's own data."""

    explicit = os.environ.get("SWIFTFIT_DATA_DIR")
    if explicit:
        return Path(explicit).expanduser()
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / APP_NAME
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / APP_NAME
    return Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share") / "swiftfit"


def is_loopback(host: str) -> bool:
    if host in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def port_is_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def pick_port(host: str, preferred: int) -> int:
    for port in range(preferred, preferred + PORT_ATTEMPTS):
        if port_is_free(host, port):
            return port
    raise SystemExit(f"No free port between {preferred} and {preferred + PORT_ATTEMPTS - 1}. Pass --port.")


def health(url: str, timeout: float = 1.0) -> dict | None:
    try:
        with urllib.request.urlopen(f"{url}/_health", timeout=timeout) as response:  # noqa: S310 - loopback only
            body = json.loads(response.read().decode("utf-8"))
    except Exception:
        return None
    return body if isinstance(body, dict) and body.get("service") == "swiftfit" else None


def running_instance(data_dir: Path) -> str | None:
    """The address of a SwiftFit already serving this data folder, if any."""

    try:
        recorded = json.loads((data_dir / INSTANCE_FILE).read_text())
        url = str(recorded["url"])
    except Exception:
        return None
    return url if health(url) else None


def setup_logging(data_dir: Path) -> None:
    logs = data_dir / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(logs / "swiftfit.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    ]
    # A windowed desktop build has no console to write to.
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s", handlers=handlers)


def configure_environment(data_dir: Path, url: str) -> None:
    """Everything the app reads at import time, set before it is imported."""

    os.environ["SWIFTFIT_DATA_DIR"] = str(data_dir)
    # Absolute links the app hands out (PDF downloads, the MCP address, the
    # consent page) must point at this run's port.
    os.environ.setdefault("PUBLIC_API_URL", url)
    os.environ.setdefault("APP_BASE_URL", url)
    origins = {url, url.replace("127.0.0.1", "localhost"), "http://localhost:3000", "http://127.0.0.1:3000"}
    os.environ.setdefault("FRONTEND_ORIGINS", ",".join(sorted(origins)))


def open_when_ready(url: str, stop: threading.Event) -> None:
    for _ in range(600):
        if stop.is_set():
            return
        if health(url, timeout=0.5):
            webbrowser.open(url)
            return
        time.sleep(0.25)
    logger.warning("launcher.never_ready url=%s", url)


def run_tray(url: str, quit_server) -> bool:
    """A tray icon with Open and Quit. Returns False when unavailable."""

    if os.environ.get("SWIFTFIT_NO_TRAY") == "1":
        return False
    try:
        import pystray  # type: ignore[import-not-found]
        from PIL import Image, ImageDraw  # type: ignore[import-not-found]
    except Exception:
        return False
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False

    bundled = Path(getattr(sys, "_MEIPASS", "")) / "swiftfit.png"
    checkout = Path(__file__).resolve().parents[2] / "packaging" / "swiftfit.png"
    icon_file = next((p for p in (bundled, checkout) if p.is_file()), None)
    if icon_file:
        image = Image.open(icon_file).convert("RGBA").resize((64, 64))
    else:
        image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((4, 4, 60, 60), radius=12, fill=(20, 28, 39, 255))
        draw.text((22, 18), "S", fill=(255, 255, 255, 255))

    def on_open(_icon, _item):
        webbrowser.open(url)

    def on_quit(icon, _item):
        icon.stop()
        quit_server()

    icon = pystray.Icon(
        "swiftfit",
        image,
        APP_NAME,
        menu=pystray.Menu(
            pystray.MenuItem(f"Open {APP_NAME}", on_open, default=True),
            pystray.MenuItem(f"Quit {APP_NAME}", on_quit),
        ),
    )
    try:
        icon.run()
    except Exception:
        logger.exception("launcher.tray_failed")
        return False
    return True


def serve(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir).expanduser() if args.data_dir else default_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    setup_logging(data_dir)

    host = args.host or os.environ.get("SWIFTFIT_HOST") or "127.0.0.1"
    if not is_loopback(host) and os.environ.get("SWIFTFIT_IN_CONTAINER") != "1":
        allow = os.environ.get("SWIFTFIT_ALLOW_REMOTE", "").lower() in ("1", "true", "yes")
        if not allow:
            # There is no sign-in. Listening on a network address hands the
            # whole app, keys included, to everyone who can reach it.
            print(
                f"Refusing to listen on {host}: SwiftFit has no login, so anyone who can reach that address "
                "could use it. Set SWIFTFIT_ALLOW_REMOTE=true only behind your own authentication.",
                file=sys.stderr,
            )
            return 2
        logger.warning("launcher.remote_listen host=%s: SwiftFit has no login; protect this address yourself", host)

    existing = running_instance(data_dir)
    if existing:
        print(f"{APP_NAME} is already running at {existing}")
        if not args.no_browser:
            webbrowser.open(existing)
        return 0

    port = pick_port(host, args.port or int(os.environ.get("SWIFTFIT_PORT") or DEFAULT_PORT))
    public_host = "localhost" if is_loopback(host) or host == "0.0.0.0" else host
    url = f"http://{public_host}:{port}"
    configure_environment(data_dir, url)

    import uvicorn

    from app.main import app

    config = uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False)
    server = uvicorn.Server(config)
    stop = threading.Event()

    (data_dir / INSTANCE_FILE).write_text(json.dumps({"url": url, "pid": os.getpid()}))
    print(f"{APP_NAME} is running at {url}  (data: {data_dir})")
    print("Press Ctrl+C to stop.")

    if not args.no_browser and os.environ.get("SWIFTFIT_NO_BROWSER") != "1":
        threading.Thread(target=open_when_ready, args=(url, stop), daemon=True).start()

    def quit_server() -> None:
        stop.set()
        server.should_exit = True

    try:
        if args.no_tray:
            server.run()
        else:
            # The tray must own the main thread on macOS, so the server runs
            # beside it; without a tray the main thread simply waits on it.
            worker = threading.Thread(target=server.run, name="swiftfit-server", daemon=True)
            worker.start()
            if not run_tray(url, quit_server):
                while worker.is_alive():
                    worker.join(0.5)
            else:
                quit_server()
                worker.join(10)
    except KeyboardInterrupt:
        quit_server()
    finally:
        stop.set()
        try:
            recorded = json.loads((data_dir / INSTANCE_FILE).read_text())
            if recorded.get("pid") == os.getpid():
                (data_dir / INSTANCE_FILE).unlink()
        except Exception:
            pass
    return 0


def backup(args: argparse.Namespace) -> int:
    data_dir = Path(args.data_dir).expanduser() if args.data_dir else default_data_dir()
    database = data_dir / "swiftfit.db"
    if not database.is_file():
        print(f"No SwiftFit database in {data_dir}", file=sys.stderr)
        return 1
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    target = Path(args.folder).expanduser() if args.folder else Path.cwd() / f"swiftfit-backup-{stamp}"
    target.mkdir(parents=True, exist_ok=True)
    # The SQLite backup API, not a file copy: a copy taken mid-write can be
    # torn, and the WAL file holds changes the main file does not have yet.
    with sqlite3.connect(database) as source, sqlite3.connect(target / "swiftfit.db") as dest:
        source.backup(dest)
    secrets = data_dir / "secrets.env"
    if secrets.is_file():
        # Without it the saved AI keys cannot be decrypted.
        shutil.copy2(secrets, target / "secrets.env")
    print(f"Backed up to {target}")
    print("Keep it private: it contains your resume and the key that unlocks your saved API keys.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="swiftfit", description="Run SwiftFit on this computer.")
    parser.add_argument("--data-dir", help="Folder for the database, secrets and logs.")
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="Start SwiftFit (the default).")
    for target in (parser, run):
        target.add_argument("--port", type=int, help=f"Port to listen on (default {DEFAULT_PORT}, or the next free one).")
        target.add_argument("--host", help="Address to listen on (default 127.0.0.1).")
        target.add_argument("--no-browser", action="store_true", help="Do not open the browser.")
        target.add_argument("--no-tray", action="store_true", help="Do not show a tray icon.")

    save = sub.add_parser("backup", help="Write a consistent copy of your data.")
    save.add_argument("folder", nargs="?", help="Where to write it (default: a new folder here).")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "backup":
        return backup(args)
    return serve(args)


if __name__ == "__main__":
    raise SystemExit(main())
