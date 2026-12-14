from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from ghtrends.agents.activity import Change, RepoMetrics
from ghtrends.agents.collect import run
from ghtrends.agents.periods import Period
from ghtrends.agents.store import AgentStore
from ghtrends.agents.watchlist import WatchedRepo, Watchlist
from ghtrends.github import GitHubError, ReleaseInfo
from tests.factories import make_change, make_metrics

NOW = datetime(2026, 12, 14, 6, 0, tzinfo=UTC)
PERIODS = ["2026-W50-a", "2026-W50-b"]


class FakeSource:
    def __init__(self, failing: dict[str, Exception]) -> None:
        self._failing = failing
        self.calls: list[str] = []

    def metrics(self, watched: WatchedRepo) -> RepoMetrics:
        if watched.repo in self._failing:
            raise self._failing[watched.repo]
        return make_metrics()

    def changes(self, watched: WatchedRepo, period: Period) -> list[Change]:
        self.calls.append(f"{period.label} {watched.repo}")
        return [make_change(at=period.start)]

    def releases(self, watched: WatchedRepo) -> list[ReleaseInfo]:
        return []


def make_store(root: Path, repos: list[str]) -> AgentStore:
    root.mkdir(parents=True)
    watchlist = Watchlist(repos=tuple(WatchedRepo(repo=repo) for repo in repos))
    (root / "watchlist.json").write_text(watchlist.model_dump_json(), encoding="utf-8")
    return AgentStore(root)


@pytest.mark.parametrize(
    ("failing", "expected_collected", "expected_failed"),
    [
        ({}, 4, 0),
        ({"a/one": httpx.ConnectError("down")}, 2, 2),
        ({"a/one": GitHubError("GraphQL: boom"), "b/two": httpx.ReadTimeout("slow")}, 0, 4),
    ],
    ids=["all-ok", "one-repo-down", "all-down"],
)
def test_run_collects_missing_periods(
    tmp_path: Path,
    failing: dict[str, Exception],
    expected_collected: int,
    expected_failed: int,
) -> None:
    # Arrange
    store = make_store(tmp_path / "agents", ["a/one", "b/two"])
    # Act
    first = run(store, FakeSource(failing), NOW)
    retry_source = FakeSource({})
    second = run(store, retry_source, NOW)
    # Assert
    assert len(first.collected) == expected_collected, first
    assert len(first.failed) == expected_failed, first
    assert len(second.collected) == expected_failed, "повтор добирает только несобранное"
    assert len(retry_source.calls) == expected_failed, retry_source.calls
    for label in PERIODS:
        for repo in ("a/one", "b/two"):
            activity = store.load_activity(label, repo)
            assert activity is not None and activity.period.label == label, (label, repo)
            assert activity.counts.kept == 1, activity.counts


def test_load_missing_activity(tmp_path: Path) -> None:
    # Arrange
    store = AgentStore(tmp_path)
    # Act
    activity = store.load_activity("2026-W50-a", "a/one")
    # Assert
    assert activity is None and not store.has_activity("2026-W50-a", "a/one"), "файла нет"


def test_empty_store_lists_nothing(tmp_path: Path) -> None:
    # Arrange
    store = AgentStore(tmp_path / "missing")
    # Act
    listed = (
        store.activity_labels(),
        store.activities("2026-W50-a"),
        store.reports("2026-W50-a"),
        store.weekly_weeks(),
    )
    # Assert
    assert listed == ([], [], [], []), listed
    assert store.load_weekly("2026-W50") is None, "трендов нет"
