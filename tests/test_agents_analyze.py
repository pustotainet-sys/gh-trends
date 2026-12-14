from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ghtrends.agents.analyze import AgentPrompts, run
from ghtrends.agents.periods import halves_of
from ghtrends.agents.store import AgentStore
from ghtrends.llm import LLMError
from tests.factories import NOW, make_activity, make_change

WEEK = "2026-W50"
FIRST, SECOND = halves_of(datetime(2026, 12, 7, tzinfo=UTC))
PROMPTS = AgentPrompts(repo="REPO-PROMPT", trends="TRENDS-PROMPT")
_REPO_NAME = re.compile(r'<repo name="([^"]+)">')


class FakeLLM:
    """Разбирает каждый репозиторий запроса; на запрос трендов отвечает общим трендом.

    fail_after — сколько запросов пройдёт до LLMError (модель недоступна).
    """

    def __init__(self, fail_after: int | None = None, skip: str = "") -> None:
        self._fail_after = fail_after
        self._skip = skip
        self.calls: list[str] = []
        self.list_keys: list[str | None] = []

    def complete_json(
        self, system: str, user: str, list_key: str | None = None
    ) -> dict[str, object]:
        if self._fail_after is not None and len(self.calls) >= self._fail_after:
            raise LLMError("квота")
        self.calls.append(system)
        self.list_keys.append(list_key)
        if system == PROMPTS.trends:
            repos = [item["repo"] for item in json.loads(user)["reports"]]
            trend = {"title": "Общее", "repos": sorted(set(repos))}
            return {"summary": "Неделя", "trends": [trend], "notable": []}
        repos = [name for name in _REPO_NAME.findall(user) if name != self._skip]
        return {"repos": [{"repo": name, "summary": f"итог {name}"} for name in repos]}


def make_store(root: Path, quiet: tuple[str, ...] = ()) -> AgentStore:
    store = AgentStore(root)
    for period in (FIRST, SECOND):
        for repo in ("acme/one", "acme/two", "acme/three"):
            changes = () if repo in quiet else (make_change(ref="#1", at=period.start),)
            store.save_activity(make_activity(repo, changes=changes, period=period))
    return store


def test_run_analyzes_halves_then_week(tmp_path: Path) -> None:
    # Arrange
    store = make_store(tmp_path, quiet=("acme/three",))
    llm = FakeLLM()
    # Act
    result = run(store, llm, PROMPTS, NOW)
    again = run(store, llm, PROMPTS, NOW)
    # Assert
    assert result.reports == 6 and result.weeks == [WEEK], result
    assert llm.calls == [PROMPTS.repo, PROMPTS.repo, PROMPTS.trends], "пачка на полунеделю"
    assert llm.list_keys == ["repos", "repos", None], "массив принимается только у разборов"
    assert again.requests == 0 and again.reports == 0, "повтор ничего не делает"
    by_repo = {report.repo: report for report in store.reports(SECOND.label)}
    assert by_repo["acme/three"].summary.startswith("Заметной"), "тихий репозиторий без LLM"
    one = by_repo["acme/one"]
    assert one.stars_delta == 0, "прирост от прошлой полунедели"
    weekly = store.load_weekly(WEEK)
    assert weekly is not None and weekly.trends[0].repos == ("acme/one", "acme/three", "acme/two")


@pytest.mark.parametrize(
    ("fail_after", "max_requests", "expected_reports", "expected_weeks"),
    [
        (0, 5, 0, []),
        (1, 5, 3, []),
        (2, 5, 6, []),
        (None, 1, 3, []),
        (None, 2, 6, []),
        (None, 3, 6, [WEEK]),
    ],
    ids=[
        "model-down",
        "down-after-first-half",
        "down-before-trends",
        "limit-one",
        "limit-before-trends",
        "limit-enough",
    ],
)
def test_run_stops_and_resumes(
    tmp_path: Path,
    fail_after: int | None,
    max_requests: int,
    expected_reports: int,
    expected_weeks: list[str],
) -> None:
    # Arrange
    store = make_store(tmp_path)
    # Act
    first = run(store, FakeLLM(fail_after), PROMPTS, NOW, max_requests)
    resumed = run(store, FakeLLM(), PROMPTS, NOW)
    # Assert
    assert first.reports == expected_reports and first.weeks == expected_weeks, first
    assert first.stopped == (expected_weeks == []), first
    assert resumed.reports == 6 - expected_reports, "следующий запуск добирает разборы"
    assert store.load_weekly(WEEK) is not None, "и считает тренды"


def test_run_retries_repo_missing_from_answer(tmp_path: Path) -> None:
    # Arrange
    store = make_store(tmp_path)
    # Act
    first = run(store, FakeLLM(skip="acme/two"), PROMPTS, NOW)
    resumed = run(store, FakeLLM(), PROMPTS, NOW)
    # Assert
    assert first.reports == 4 and first.weeks == [], "без разбора acme/two трендов нет"
    assert resumed.reports == 2 and resumed.weeks == [WEEK], resumed


def test_run_waits_for_second_half(tmp_path: Path) -> None:
    # Arrange
    store = AgentStore(tmp_path)
    store.save_activity(
        make_activity("acme/one", changes=(make_change(at=FIRST.start),), period=FIRST)
    )
    llm = FakeLLM()
    # Act
    result = run(store, llm, PROMPTS, NOW)
    # Assert
    assert result.reports == 1 and result.weeks == [], result
    assert llm.calls == [PROMPTS.repo], "трендов по половине недели нет"
