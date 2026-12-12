from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ghtrends.bot import git_pull, pending_digest, read_last_sent, write_last_sent
from ghtrends.datastore import DataStore
from ghtrends.trends import compute
from tests.factories import DAY, make_record, make_taxonomy


@pytest.mark.parametrize(
    ("last_sent", "expected_week"),
    [(None, "2026-W50"), ("2026-W49", "2026-W50"), ("2026-W50", None), ("2026-W51", None)],
    ids=["never-sent", "older-sent", "already-sent", "newer-sent"],
)
def test_pending_digest(tmp_path: Path, last_sent: str | None, expected_week: str | None) -> None:
    # Arrange
    store = DataStore(tmp_path / "data")
    store.save_trends(compute([make_record()], make_taxonomy(), DAY))
    state = tmp_path / "state" / "bot.json"
    if last_sent:
        write_last_sent(state, last_sent)
    # Act
    report = pending_digest(store, state)
    # Assert
    assert (report.week if report else None) == expected_week, f"получили {report}"


@pytest.mark.parametrize(
    ("content", "expected"),
    [(None, ""), ("not json", ""), ('{"last_sent_week": 5}', ""), ('["x"]', "")],
    ids=["missing", "broken", "wrong-type", "not-object"],
)
def test_read_last_sent_tolerates_bad_state(
    tmp_path: Path, content: str | None, expected: str
) -> None:
    # Arrange
    state = tmp_path / "bot.json"
    if content is not None:
        state.write_text(content)
    # Act
    week = read_last_sent(state)
    # Assert
    assert week == expected, f"получили {week!r}"


def test_git_pull(tmp_path: Path) -> None:
    # Arrange
    origin = tmp_path / "origin"
    subprocess.run(["git", "init", "-q", "-b", "main", str(origin)], check=True)
    git = ["git", "-C", str(origin), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "one"], check=True)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "two"], check=True)
    # Act
    pulled = git_pull(clone)
    failed = git_pull(tmp_path / "not-a-repo")
    # Assert
    log = subprocess.run(
        ["git", "-C", str(clone), "log", "--format=%s"], capture_output=True, text=True, check=True
    ).stdout.split()
    assert pulled and log == ["two", "one"], f"pull={pulled}, log={log}"
    assert not failed, "вне репозитория pull не проходит"
