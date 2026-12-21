"""`swiftfit`, the command the desktop installers run."""

from __future__ import annotations

import socket
import sqlite3
from pathlib import Path

import pytest

from app import launcher


def test_data_lives_where_each_os_keeps_app_data(monkeypatch, tmp_path):
    monkeypatch.delenv("SWIFTFIT_DATA_DIR", raising=False)
    monkeypatch.setattr(launcher.Path, "home", classmethod(lambda cls: tmp_path))

    monkeypatch.setattr(launcher.sys, "platform", "darwin")
    assert launcher.default_data_dir() == tmp_path / "Library" / "Application Support" / "SwiftFit"

    monkeypatch.setattr(launcher.sys, "platform", "linux")
    monkeypatch.setattr(launcher.os, "name", "posix")
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert launcher.default_data_dir() == tmp_path / ".local" / "share" / "swiftfit"


def test_an_explicit_data_folder_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("SWIFTFIT_DATA_DIR", str(tmp_path / "mine"))
    assert launcher.default_data_dir() == tmp_path / "mine"


@pytest.mark.parametrize("host,local", [("127.0.0.1", True), ("localhost", True), ("::1", True), ("0.0.0.0", False), ("192.168.1.5", False)])
def test_loopback_detection(host, local):
    assert launcher.is_loopback(host) is local


def test_a_taken_port_is_skipped():
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        held.listen()
        taken = held.getsockname()[1]
        assert launcher.pick_port("127.0.0.1", taken) != taken


def test_listening_on_the_network_is_refused_without_an_explicit_opt_in(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("SWIFTFIT_ALLOW_REMOTE", raising=False)
    monkeypatch.delenv("SWIFTFIT_IN_CONTAINER", raising=False)
    code = launcher.main(["--data-dir", str(tmp_path), "--host", "0.0.0.0", "--no-browser", "--no-tray"])
    assert code == 2
    assert "no login" in capsys.readouterr().err


def test_a_second_launch_opens_the_running_copy(monkeypatch, tmp_path):
    opened: list[str] = []
    monkeypatch.setattr(launcher, "running_instance", lambda _dir: "http://localhost:8123")
    monkeypatch.setattr(launcher.webbrowser, "open", opened.append)
    assert launcher.main(["--data-dir", str(tmp_path), "--no-tray"]) == 0
    assert opened == ["http://localhost:8123"]


def test_backup_is_a_consistent_copy_with_the_secrets(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    with sqlite3.connect(data / "swiftfit.db") as db:
        db.execute("create table t (x)")
        db.execute("insert into t values (42)")
    (data / "secrets.env").write_text("SECRETS_KEY=abc\n")

    out = tmp_path / "out"
    assert launcher.main(["--data-dir", str(data), "backup", str(out)]) == 0
    with sqlite3.connect(out / "swiftfit.db") as db:
        assert db.execute("select x from t").fetchone() == (42,)
    assert Path(out / "secrets.env").read_text() == "SECRETS_KEY=abc\n"
