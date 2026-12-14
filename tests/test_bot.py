from __future__ import annotations

import asyncio
import re
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from telegram import LinkPreviewOptions

from ghtrends.agents.periods import halves_of
from ghtrends.agents.store import AgentStore
from ghtrends.bot import (
    HELP_TEXT,
    SentState,
    TrendsBot,
    find_repo,
    format_sync_status,
    git_head,
    git_pull,
    pending_agents_weekly,
    pending_digest,
    pending_releases,
    read_release_state,
    read_sent_state,
    write_release_state,
    write_sent_state,
)
from ghtrends.config import BotSettings
from ghtrends.datastore import DataStore
from ghtrends.trends import compute
from tests.factories import (
    DAY,
    make_agent_release,
    make_record,
    make_report,
    make_taxonomy,
    make_weekly,
)


@pytest.mark.parametrize(
    ("sent", "expected_week"),
    [
        (None, "2026-W50"),
        (SentState(week="2026-W49", signature="x"), "2026-W50"),
        ("same-report", None),
        (SentState(week="2026-W50", signature="preliminary"), "2026-W50"),
        (SentState(week="2026-W50"), "2026-W50"),
        (SentState(week="2026-W51", signature="x"), None),
    ],
    ids=[
        "never-sent",
        "older-sent",
        "already-sent",
        "recomputed-same-week",
        "legacy-state-without-signature",
        "newer-sent",
    ],
)
def test_pending_digest(
    tmp_path: Path, sent: SentState | str | None, expected_week: str | None
) -> None:
    # Arrange
    store = DataStore(tmp_path / "data")
    report = compute([make_record()], make_taxonomy(), DAY)
    store.save_trends(report)
    state = tmp_path / "state" / "bot.json"
    if sent == "same-report":
        write_sent_state(state, report)
    elif isinstance(sent, SentState):
        state.parent.mkdir(parents=True)
        state.write_text(sent.model_dump_json())
    # Act
    pending = pending_digest(store, state)
    # Assert
    assert (pending.week if pending else None) == expected_week, f"получили {pending}"


@pytest.mark.parametrize(
    "content",
    [None, "not json", '{"week": 5}', '["x"]'],
    ids=["missing", "broken", "wrong-type", "not-object"],
)
def test_read_sent_state_tolerates_bad_state(tmp_path: Path, content: str | None) -> None:
    # Arrange
    state = tmp_path / "bot.json"
    if content is not None:
        state.write_text(content)
    # Act
    sent = read_sent_state(state)
    # Assert
    assert sent == SentState(), f"получили {sent}"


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


@pytest.mark.parametrize(
    ("state", "expected_pending", "expected_sent"),
    [
        (None, [], {"acme/agent@v1.0.0", "acme/agent@v1.1.0"}),
        ("broken", [], {"acme/agent@v1.0.0", "acme/agent@v1.1.0"}),
        (set(), ["v1.0.0", "v1.1.0"], set()),
        ({"acme/agent@v1.0.0"}, ["v1.1.0"], {"acme/agent@v1.0.0"}),
        (
            {"acme/agent@v1.0.0", "acme/agent@v1.1.0"},
            [],
            {"acme/agent@v1.0.0", "acme/agent@v1.1.0"},
        ),
    ],
    ids=["first-start", "broken-state", "nothing-sent", "one-new", "all-sent"],
)
def test_pending_releases(
    tmp_path: Path,
    state: set[str] | str | None,
    expected_pending: list[str],
    expected_sent: set[str],
) -> None:
    # Arrange
    store = AgentStore(tmp_path / "agents")
    store.append_releases([make_agent_release("v1.0.0"), make_agent_release("v1.1.0")])
    state_path = tmp_path / "state" / "releases.json"
    if state == "broken":
        state_path.parent.mkdir(parents=True)
        state_path.write_text("{")
    elif isinstance(state, set):
        write_release_state(state_path, state)
    # Act
    pending = pending_releases(store, state_path)
    # Assert
    assert [release.tag for release in pending] == expected_pending, pending
    assert read_release_state(state_path) == expected_sent, "первый запуск помечает всё"


def test_sync_data_announces_new_releases_once(tmp_path: Path) -> None:
    # Arrange
    origin, clone, git = make_origin_and_clone(tmp_path)
    settings = BotSettings(
        token="t",
        allowed_chats=frozenset({5}),
        repo_dir=clone,
        state_path=tmp_path / "state" / "bot.json",
        sync_minutes=60,
    )
    bot = TrendsBot(settings)
    sender = FakeSender()
    asyncio.run(bot.sync_data(sender))  # первый запуск: истории релизов ещё нет
    many = [make_agent_release(f"v1.{n}.0") for n in range(12)]
    AgentStore(origin / "data" / "agents").append_releases(many)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "releases"], check=True)
    # Act
    asyncio.run(bot.sync_data(sender))
    asyncio.run(bot.sync_data(sender))
    # Assert
    texts = [text for _, text in sender.sent]
    assert len(texts) == 11, f"10 объявлений и одна сводка остального: {len(texts)}"
    assert "v1.0.0" in texts[0] and "ещё релизов: 2" in texts[-1], texts[-1]
    assert read_release_state(settings.releases_state_path) == {r.key for r in many}, "помечены"


WATCHED = ["openclaw/openclaw", "openai/codex", "anomalyco/opencode", "OpenHands/OpenHands"]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("openai/codex", "openai/codex"),
        ("codex", "openai/codex"),
        ("  CODEX ", "openai/codex"),
        ("opencode", "anomalyco/opencode"),
        ("openhands", "OpenHands/OpenHands"),
        ("claw", "openclaw/openclaw"),
        ("open", "openclaw/openclaw"),
        ("missing", None),
        ("", None),
    ],
    ids=[
        "full-name",
        "name",
        "case-and-spaces",
        "name-before-substring",
        "owner-and-name-same",
        "substring",
        "ambiguous-takes-first",
        "missing",
        "empty",
    ],
)
def test_find_repo(query: str, expected: str | None) -> None:
    # Arrange — запрос из параметров
    # Act
    found = find_repo(WATCHED, query)
    # Assert
    assert found == expected, f"{query!r}: {found}"


@pytest.mark.parametrize(
    ("sent", "expected_week"),
    [
        (None, "2026-W50"),
        (SentState(week="2026-W49", signature="x"), "2026-W50"),
        ("same", None),
        (SentState(week="2026-W50", signature="old"), "2026-W50"),
        (SentState(week="2026-W51", signature="x"), None),
    ],
    ids=["never-sent", "older-sent", "already-sent", "recomputed", "newer-sent"],
)
def test_pending_agents_weekly(
    tmp_path: Path, sent: SentState | str | None, expected_week: str | None
) -> None:
    # Arrange
    store = AgentStore(tmp_path / "agents")
    store.save_weekly(make_weekly("2026-W49"))
    weekly = make_weekly("2026-W50")
    store.save_weekly(weekly)
    state = tmp_path / "state" / "agents.json"
    if sent == "same":
        write_sent_state(state, weekly)
    elif isinstance(sent, SentState):
        state.parent.mkdir(parents=True)
        state.write_text(sent.model_dump_json())
    # Act
    pending = pending_agents_weekly(store, state)
    # Assert
    assert (pending.week if pending else None) == expected_week, f"получили {pending}"


def test_pending_agents_weekly_without_reports(tmp_path: Path) -> None:
    # Arrange
    store = AgentStore(tmp_path / "agents")
    # Act
    pending = pending_agents_weekly(store, tmp_path / "agents.json")
    # Assert
    assert pending is None, "обзоров ещё нет"


def test_sync_data_sends_agents_weekly_once(tmp_path: Path) -> None:
    # Arrange
    origin, clone, git = make_origin_and_clone(tmp_path)
    AgentStore(origin / "data" / "agents").save_weekly(make_weekly())
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "agents weekly"], check=True)
    settings = BotSettings(
        token="t",
        allowed_chats=frozenset({4}),
        repo_dir=clone,
        state_path=tmp_path / "state" / "bot.json",
        sync_minutes=60,
    )
    bot = TrendsBot(settings)
    sender = FakeSender()
    # Act
    asyncio.run(bot.sync_data(sender))
    asyncio.run(bot.sync_data(sender))
    # Assert
    texts = [text for _, text in sender.sent]
    assert len(texts) == 1 and "Агентные системы за 2026-W50" in texts[0], texts
    assert settings.agents_state_path.is_file(), "состояние записано рядом с bot.json"


def test_latest_reports_and_weekly(tmp_path: Path) -> None:
    # Arrange
    store = AgentStore(tmp_path)
    first, second = halves_of(datetime(2026, 12, 7, tzinfo=UTC))
    earlier, _ = halves_of(datetime(2026, 11, 30, tzinfo=UTC))
    for period in (earlier, first, second):
        store.save_report(make_report(period=period))
    store.save_report(make_report("acme/other", period=second))
    store.save_weekly(make_weekly("2026-W49"))
    store.save_weekly(make_weekly("2026-W50"))
    # Act
    latest = store.latest_reports("acme/agent", 2)
    weekly = store.latest_weekly()
    # Assert
    assert [report.period.label for report in latest] == ["2026-W50-a", "2026-W50-b"], latest
    assert store.latest_reports("acme/missing", 2) == [], "нет разборов проекта"
    assert AgentStore(tmp_path / "none").latest_reports("acme/agent", 2) == [], "нет каталога"
    assert weekly is not None and weekly.week == "2026-W50", weekly


def test_help_text_is_valid_html() -> None:
    # Arrange — справка собирается из COMMANDS при импорте
    # Act
    raw_tags = re.findall(r"<[^>]*>", HELP_TEXT)
    # Assert
    assert raw_tags == [], f"неэкранированные теги в справке: {raw_tags}"
    assert "/agent — агентная система подробно: /agent &lt;имя&gt;" in HELP_TEXT, HELP_TEXT
