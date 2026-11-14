"""Settings from the repo's .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

# core/src/monty_core/config.py -> repo root
REPO_ROOT = Path(__file__).resolve().parents[3]
CORE_ROOT = REPO_ROOT / "core"


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    ha_url: str
    # repr=False keeps the token out of logs and tracebacks.
    ha_token: str = field(repr=False)
    db_path: Path


def load_settings(env_file: Path | None = None) -> Settings:
    load_dotenv(env_file or REPO_ROOT / ".env", override=False)
    url = os.environ.get("HA_URL", "").strip()
    token = os.environ.get("HA_TOKEN", "").strip()
    if not url or not token:
        raise ConfigError("HA_URL and HA_TOKEN must be set in .env (see .env.example).")
    db = Path(os.environ.get("MONTY_DB", "data/events.sqlite"))
    if not db.is_absolute():
        db = REPO_ROOT / db
    return Settings(ha_url=url, ha_token=token, db_path=db)
