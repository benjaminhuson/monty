"""Local state (.env, the event store) resolves to the main checkout, even from a worktree."""

import shutil
import subprocess

import pytest

from monty_core.config import ConfigError, load_settings, main_checkout

ENV_VARS = ("HA_URL", "HA_TOKEN", "MONTY_DB")


@pytest.fixture
def clean_env(monkeypatch):
    # load_dotenv writes to os.environ; setenv first so teardown removes what it adds.
    for name in ENV_VARS:
        monkeypatch.setenv(name, "unset")
        monkeypatch.delenv(name)


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo_with_worktree(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    main = tmp_path / "monty"
    main.mkdir()
    git("init", "-q", "-b", "main", cwd=main)
    (main / "README.md").write_text("monty\n")
    git("add", ".", cwd=main)
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x", cwd=main)
    worktree = main / ".claude" / "worktrees" / "floorplan"
    git("worktree", "add", "-q", "-b", "claude/floorplan", str(worktree), cwd=main)
    return main.resolve(), worktree


def test_main_checkout_of_a_plain_folder_is_itself(tmp_path):
    assert main_checkout(tmp_path) == tmp_path
    (tmp_path / ".git").mkdir()
    assert main_checkout(tmp_path) == tmp_path


def test_main_checkout_ignores_a_broken_git_file(tmp_path):
    (tmp_path / ".git").write_text("gitdir: /nowhere/.git/worktrees/x\n")
    assert main_checkout(tmp_path) == tmp_path


def test_worktree_resolves_to_main_checkout(repo_with_worktree):
    main, worktree = repo_with_worktree
    assert main_checkout(main) == main
    assert main_checkout(worktree) == main


def test_worktree_uses_main_env_and_event_store(repo_with_worktree, clean_env):
    main, worktree = repo_with_worktree
    (main / ".env").write_text("HA_URL=ws://ha.test/api/websocket\nHA_TOKEN=secret\n")
    assert not (worktree / ".env").exists()

    settings = load_settings(local_root=main_checkout(worktree))
    assert settings.ha_url == "ws://ha.test/api/websocket"
    assert settings.db_path == main / "data" / "events.sqlite"
    assert "secret" not in repr(settings)


def test_missing_token_names_the_env_file(tmp_path, clean_env):
    with pytest.raises(ConfigError, match=str(tmp_path / ".env")):
        load_settings(local_root=tmp_path)
