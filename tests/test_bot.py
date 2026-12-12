from __future__ import annotations

import asyncio
import subprocess
from datetime import date
from pathlib import Path

import pytest
from telegram import LinkPreviewOptions

from ghtrends.bot import (
    TrendsBot,
    format_sync_status,
    git_head,
    git_pull,
    pending_digest,
    read_last_sent,
    write_last_sent,
)
from ghtrends.config import BotSettings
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


@pytest.mark.parametrize(
    ("pulled", "changed", "last_day", "last_week", "expected"),
    [
        (
            True,
            True,
            date(2026, 12, 12),
            "2026-W50",
            ["Данные обновлены", "12.12.2026", "2026-W50"],
        ),
        (
            True,
            False,
            date(2026, 12, 12),
            None,
            ["Новых данных нет", "Последний отчёт: ещё не было"],
        ),
        (False, False, None, None, ["Не удалось", "Последний сбор: ещё не было"]),
    ],
    ids=["updated", "nothing-new", "pull-failed"],
)
def test_format_sync_status(
    pulled: bool, changed: bool, last_day: date | None, last_week: str | None, expected: list[str]
) -> None:
    # Arrange — данные из параметров
    # Act
    text = format_sync_status(pulled, changed, last_day, last_week)
    # Assert
    missing = [part for part in expected if part not in text]
    assert not missing, f"нет {missing} в {text!r}"


class FakeSender:
    def __init__(self) -> None:
        self.sent: list[tuple[int | str, str]] = []

    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        parse_mode: str | None = None,
        link_preview_options: LinkPreviewOptions | None = None,
    ) -> object:
        self.sent.append((chat_id, text))
        return None


def make_origin_and_clone(tmp_path: Path) -> tuple[Path, Path, list[str]]:
    origin = tmp_path / "origin"
    subprocess.run(["git", "init", "-q", "-b", "main", str(origin)], check=True)
    git = ["git", "-C", str(origin), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "one"], check=True)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    return origin, clone, git


def test_sync_data_pulls_and_sends_new_report_once(tmp_path: Path) -> None:
    # Arrange
    origin, clone, git = make_origin_and_clone(tmp_path)
    DataStore(origin / "data").save_trends(compute([make_record()], make_taxonomy(), DAY))
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "trends"], check=True)
    settings = BotSettings(
        token="t",
        allowed_chats=frozenset({7, 3}),
        repo_dir=clone,
        state_path=tmp_path / "state.json",
        sync_minutes=60,
    )
    bot = TrendsBot(settings)
    sender = FakeSender()
    # Act
    first = asyncio.run(bot.sync_data(sender))
    second = asyncio.run(bot.sync_data(sender))
    # Assert
    assert first == (True, True), f"первый pull приносит данные: {first}"
    assert second == (True, False), f"повторный pull без изменений: {second}"
    assert [chat for chat, _ in sender.sent] == [3, 7], f"отчёт разослан один раз: {sender.sent}"


def test_git_head_and_latest_collection_day(tmp_path: Path) -> None:
    # Arrange
    _, clone, _ = make_origin_and_clone(tmp_path)
    store = DataStore(tmp_path / "data")
    store.append(DAY, [make_record("acme/a")])
    store.append(date(2026, 12, 9), [make_record("acme/b")])
    # Act
    head = git_head(clone)
    missing_head = git_head(tmp_path / "nowhere")
    # Assert
    assert len(head) >= 7 and missing_head == "", (head, missing_head)
    assert store.latest_collection_day() == date(2026, 12, 9), store.latest_collection_day()
    assert DataStore(tmp_path / "empty").latest_collection_day() is None, "нет данных"
