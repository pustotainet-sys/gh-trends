from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta

import pytest

from ghtrends.agents.sources import COMMITS_QUERY, PULLS_QUERY, GitHubActivity, is_automation
from ghtrends.agents.watchlist import ChangeSource, WatchedRepo
from ghtrends.github import GitHubError, ReleaseInfo
from tests.factories import PERIOD_END, PERIOD_START, make_period, make_release_info

HOUR = timedelta(hours=1)
PULLS = WatchedRepo(repo="acme/agent")
COMMITS = WatchedRepo(repo="acme/agent", changes=ChangeSource.COMMITS)


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def pull_node(number: int, merged: datetime, updated: datetime, login: str = "alice") -> object:
    return {
        "number": number,
        "title": f"feat: change {number}",
        "bodyText": "body",
        "url": f"https://github.com/acme/agent/pull/{number}",
        "mergedAt": stamp(merged),
        "updatedAt": stamp(updated),
        "author": {"login": login},
        "labels": {"nodes": [{"name": "enhancement"}, {"name": ""}]},
    }


def commit_node(
    oid: str, committed: datetime, parents: int = 1, login: str | None = "bob"
) -> object:
    return {
        "oid": oid * 40,
        "messageHeadline": f"fix: commit {oid}",
        "messageBody": "details",
        "url": f"https://github.com/acme/agent/commit/{oid}",
        "committedDate": stamp(committed),
        "parents": {"totalCount": parents},
        "author": {"name": "Bob B", "user": {"login": login} if login else None},
    }


def page(nodes: list[object], cursor: str | None) -> dict[str, object]:
    return {"pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor}, "nodes": nodes}


class FakeApi:
    def __init__(self, pages: list[dict[str, object]]) -> None:
        self._pages = pages
        self.calls: list[tuple[str, dict[str, object]]] = []

    def graphql(self, query: str, variables: Mapping[str, object]) -> dict[str, object]:
        self.calls.append((query, dict(variables)))
        return self._pages.pop(0)

    def releases(self, full_name: str, limit: int) -> list[ReleaseInfo]:
        self.calls.append(("releases", {"repo": full_name, "limit": limit}))
        return [make_release_info()]


def pulls_page(nodes: list[object], cursor: str | None) -> dict[str, object]:
    return {"repository": {"pullRequests": page(nodes, cursor)}}


def commits_page(nodes: list[object], cursor: str | None) -> dict[str, object]:
    history = page(nodes, cursor)
    return {"repository": {"defaultBranchRef": {"target": {"history": history}}}}


@pytest.mark.parametrize(
    ("pages", "expected_refs", "expected_calls"),
    [
        (
            [pulls_page([pull_node(1, PERIOD_START + HOUR, PERIOD_START + HOUR)], None)],
            ["#1"],
            1,
        ),
        (
            [
                pulls_page([pull_node(2, PERIOD_END + HOUR, PERIOD_END + HOUR)], "c1"),
                pulls_page(
                    [
                        pull_node(3, PERIOD_START + HOUR, PERIOD_END + HOUR),
                        pull_node(4, PERIOD_START - HOUR, PERIOD_START - HOUR),
                        pull_node(5, PERIOD_START + HOUR, PERIOD_START + HOUR),
                    ],
                    "c2",
                ),
            ],
            ["#3"],
            2,
        ),
        (
            [pulls_page([pull_node(6, PERIOD_START - 9 * HOUR, PERIOD_START + HOUR)], None)],
            [],
            1,
        ),
        ([pulls_page([], None)], [], 1),
    ],
    ids=["one-page", "stops-at-older-update", "merged-before-period", "empty"],
)
def test_merged_pulls(
    pages: list[dict[str, object]], expected_refs: list[str], expected_calls: int
) -> None:
    # Arrange
    api = FakeApi(pages)
    # Act
    changes = GitHubActivity(api).changes(PULLS, make_period())
    # Assert
    assert [change.ref for change in changes] == expected_refs, changes
    assert len(api.calls) == expected_calls, f"запросов {len(api.calls)}"
    assert api.calls[0][0] == PULLS_QUERY and api.calls[0][1]["after"] is None, api.calls[0]
    if expected_calls > 1:
        assert api.calls[1][1]["after"] == "c1", "вторая страница по курсору"
    if changes:
        assert changes[0].labels == ("enhancement",) and not changes[0].is_bot, changes[0]


def test_merged_pulls_marks_automation() -> None:
    # Arrange
    node = pull_node(1, PERIOD_START + HOUR, PERIOD_START + HOUR, login="dependabot")
    api = FakeApi([pulls_page([node], None)])
    # Act
    changes = GitHubActivity(api).changes(PULLS, make_period())
    # Assert
    assert changes[0].is_bot, changes[0]


def test_commits_skip_merges_and_paginate() -> None:
    # Arrange
    api = FakeApi(
        [
            commits_page(
                [commit_node("a", PERIOD_START + HOUR), commit_node("m", PERIOD_START, parents=2)],
                "c1",
            ),
            commits_page([commit_node("b", PERIOD_START + 2 * HOUR, login=None)], None),
        ]
    )
    # Act
    changes = GitHubActivity(api).changes(COMMITS, make_period())
    # Assert
    assert [change.ref for change in changes] == ["aaaaaaaaa", "bbbbbbbbb"], changes
    assert [change.author for change in changes] == ["bob", "Bob B"], "без аккаунта — имя"
    assert api.calls[0][0] == COMMITS_QUERY, "запрос истории коммитов"
    assert api.calls[0][1]["since"] == PERIOD_START.isoformat(), api.calls[0][1]
    assert api.calls[1][1]["after"] == "c1", api.calls[1][1]


def test_metrics_and_releases() -> None:
    # Arrange
    repo = {
        "stargazerCount": 10,
        "forkCount": 2,
        "issues": {"totalCount": 3},
        "pullRequests": {"totalCount": 4},
        "watchers": {"totalCount": 5},
    }
    api = FakeApi([{"repository": repo}])
    activity = GitHubActivity(api)
    # Act
    metrics = activity.metrics(PULLS)
    releases = activity.releases(PULLS)
    # Assert
    got = (metrics.stars, metrics.forks, metrics.open_issues, metrics.open_pulls, metrics.watchers)
    assert got == (10, 2, 3, 4, 5), metrics
    assert api.calls[0][1] == {"owner": "acme", "name": "agent"}, api.calls[0]
    assert len(releases) == 1 and api.calls[1][1] == {"repo": "acme/agent", "limit": 100}, api.calls


def test_missing_repository_raises() -> None:
    # Arrange
    api = FakeApi([{"repository": None}])
    # Act / Assert
    with pytest.raises(GitHubError):
        GitHubActivity(api).metrics(PULLS)


@pytest.mark.parametrize(
    ("login", "expected"),
    [
        ("dependabot", True),
        ("dependabot[bot]", True),
        ("Renovate[bot]", True),
        ("github-actions", True),
        ("copyberry", False),
        ("roboclaw-bot", False),
        ("alice", False),
    ],
    ids=["dependabot", "suffixed", "case", "actions", "codex-app", "content-bot", "human"],
)
def test_is_automation(login: str, expected: bool) -> None:
    # Arrange — логин из параметров
    # Act
    automation = is_automation(login)
    # Assert
    assert automation is expected, login
