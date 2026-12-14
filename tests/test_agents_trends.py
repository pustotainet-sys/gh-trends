from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from ghtrends.agents.analysis import RepoReport, empty_report
from ghtrends.agents.periods import halves_of
from ghtrends.agents.trends import (
    MAX_TRENDS,
    AgentWeekly,
    build_trends_request,
    parse_trends,
    repo_weeks,
)
from tests.factories import NOW, make_activity, make_change, make_metrics

FIRST, SECOND = halves_of(datetime(2026, 12, 7, tzinfo=UTC))


def report(
    repo: str, half: str, stars: int, previous_stars: int | None, changes: int
) -> RepoReport:
    period = FIRST if half == "a" else SECOND
    activity = make_activity(
        repo,
        changes=tuple(make_change(ref=f"#{n}", at=period.start) for n in range(changes)),
        stars=stars,
        period=period,
    )
    previous = {repo: make_metrics(previous_stars)} if previous_stars is not None else {}
    return empty_report(activity, previous, NOW)


REPORTS = [
    report("acme/one", "a", 100, None, 3),
    report("acme/one", "b", 130, 100, 2),
    report("acme/two", "a", 50, 40, 1),
    report("acme/two", "b", 55, 50, 9),
]


def test_repo_weeks() -> None:
    # Arrange — разборы двух репозиториев за обе полунедели
    # Act
    weeks = repo_weeks(REPORTS)
    # Assert
    by_repo = {week.repo: week for week in weeks}
    assert [week.repo for week in weeks] == ["acme/two", "acme/one"], "по числу изменений"
    assert by_repo["acme/two"].stars == 55 and by_repo["acme/two"].stars_delta == 15, by_repo
    assert by_repo["acme/one"].stars_delta is None, "без истории первой полунедели прироста нет"
    assert by_repo["acme/two"].changes == 10, by_repo["acme/two"]


@pytest.mark.parametrize(
    ("trends", "expected"),
    [
        (
            [{"title": "Голос", "description": "d", "repos": ["acme/one", "acme/two"]}],
            [("Голос", ("acme/one", "acme/two"), False)],
        ),
        ([{"title": "Один проект", "repos": ["acme/one"]}], []),
        ([{"title": "Чужой", "repos": ["acme/one", "evil/x"]}], []),
        (
            [{"title": "Повтор", "repos": ["acme/one", "acme/one", "acme/two"], "continues": True}],
            [("Повтор", ("acme/one", "acme/two"), True)],
        ),
        ([{"title": "", "repos": ["acme/one", "acme/two"]}], []),
        ("junk", []),
        (
            [{"title": f"t{n}", "repos": ["acme/one", "acme/two"]} for n in range(MAX_TRENDS + 2)],
            "capped",
        ),
    ],
    ids=["shared", "single-repo", "foreign-repo", "dedup-continues", "no-title", "junk", "capped"],
)
def test_parse_trends(
    trends: object, expected: list[tuple[str, tuple[str, ...], bool]] | str
) -> None:
    # Arrange
    payload: dict[str, object] = {
        "summary": " Неделя ",
        "trends": trends,
        "notable": [
            {"repo": "acme/one", "title": "Релиз 2.0", "why": "крупный"},
            {"repo": "evil/x", "title": "чужой"},
            {"repo": "acme/two", "title": ""},
        ],
    }
    # Act
    weekly = parse_trends(payload, "2026-W50", REPORTS, NOW)
    # Assert
    got = [(trend.title, trend.repos, trend.continues) for trend in weekly.trends]
    if expected == "capped":
        assert len(got) == MAX_TRENDS, len(got)
    else:
        assert got == expected, got
    assert [item.repo for item in weekly.notable] == ["acme/one"], weekly.notable
    assert weekly.summary == "Неделя" and weekly.week == "2026-W50", weekly
    assert (weekly.start, weekly.end) == (FIRST.start, SECOND.end), "границы недели"


@pytest.mark.parametrize(
    "previous",
    [
        None,
        AgentWeekly(
            week="2026-W49",
            start=FIRST.start,
            end=SECOND.end,
            summary="прошлая",
            trends=(),
            notable=(),
            repos=(),
            generated_at=NOW,
        ),
    ],
    ids=["no-history", "with-history"],
)
def test_build_trends_request(previous: AgentWeekly | None) -> None:
    # Arrange — разборы и прошлая неделя из параметров
    # Act
    request = json.loads(build_trends_request("2026-W50", REPORTS, previous))
    # Assert
    assert request["week"] == "2026-W50" and len(request["reports"]) == len(REPORTS), request
    assert request["reports"][0]["period"] == "2026-W50-a", request["reports"][0]
    expected_previous = None if previous is None else "2026-W49"
    got = request["previous_week"]["week"] if request["previous_week"] else None
    assert got == expected_previous, request["previous_week"]
