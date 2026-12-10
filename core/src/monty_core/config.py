"""Settings from the repo's .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


def main_checkout(root: Path) -> Path:
    """The main checkout of the repo that `root` belongs to.

    In a git worktree, `.git` is a file pointing at `<main>/.git/worktrees/<name>`,
    whose `commondir` leads back to `<main>/.git`. Anything else (the main checkout
    itself, no git at all, an unusual layout) returns `root` unchanged.
    """
    dot_git = root / ".git"
    if not dot_git.is_file():
        return root
    try:
        text = dot_git.read_text().strip()
        if not text.startswith("gitdir:"):
            return root
        gitdir = Path(text.removeprefix("gitdir:").strip())
        if not gitdir.is_absolute():
            gitdir = root / gitdir
        common = Path((gitdir / "commondir").read_text().strip())
    except OSError:
        return root
    if not common.is_absolute():
        common = gitdir / common
    common = common.resolve()
    if common.name != ".git" or not common.parent.is_dir():
        return root
    return common.parent


# core/src/monty_core/config.py -> repo root. Code and tracked config come from here.
REPO_ROOT = Path(__file__).resolve().parents[3]
CORE_ROOT = REPO_ROOT / "core"
# Untracked local state (.env, the event store) always lives in the main checkout, so
# a worktree session gets the same token and writes to the same history.
LOCAL_ROOT = main_checkout(REPO_ROOT)


DEFAULT_HOST = "127.0.0.1"  # no API auth yet, so localhost unless told otherwise
DEFAULT_PORT = 8765


class ConfigError(RuntimeError):
    pass


def load_env(env_file: Path | None = None) -> None:
    load_dotenv(env_file or LOCAL_ROOT / ".env", override=False)


def api_address() -> tuple[str, int]:
    """Where Monty's own API listens (MONTY_HOST, MONTY_PORT)."""
    load_env()
    return os.environ.get("MONTY_HOST", DEFAULT_HOST), int(
        os.environ.get("MONTY_PORT", DEFAULT_PORT)
    )


@dataclass(frozen=True)
class Settings:
    ha_url: str
    # repr=False keeps the token out of logs and tracebacks.
    ha_token: str = field(repr=False)
    db_path: Path


def load_settings(env_file: Path | None = None, *, local_root: Path | None = None) -> Settings:
    root = local_root or LOCAL_ROOT
    load_env(env_file or root / ".env")
    url = os.environ.get("HA_URL", "").strip()
    token = os.environ.get("HA_TOKEN", "").strip()
    if not url or not token:
        raise ConfigError(f"HA_URL and HA_TOKEN must be set in {root / '.env'} (see .env.example).")
    db = Path(os.environ.get("MONTY_DB", "data/events.sqlite"))
    if not db.is_absolute():
        db = root / db
    return Settings(ha_url=url, ha_token=token, db_path=db)
