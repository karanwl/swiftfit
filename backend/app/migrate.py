"""Bring the database to the current schema. Run at every start; a no-op when
it is already current."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config

BACKEND_DIR = Path(__file__).resolve().parents[1]


def alembic_config() -> Config:
    config_path = BACKEND_DIR / "alembic.ini"
    config = Config(str(config_path) if config_path.exists() else None)
    config.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    return config


def main() -> None:
    command.upgrade(alembic_config(), "head")


if __name__ == "__main__":
    main()
