from __future__ import annotations

from datetime import date, timedelta

import pytest

from ghtrends.records import RepoRecord
from ghtrends.taxonomy import OTHER_THEME
from ghtrends.trends import (
    Status,
    compute,
    last_complete_week,
    week_label,
    week_start_of,
)
from tests.factories import DAY, make_record, make_taxonomy

PREV = DAY - timedelta(days=7)


def week_of(seen_on: date, themes: list[str], prefix: str) -> list[RepoRecord]:
    return [
        make_record(f"acme/{prefix}{n}", seen_on=seen_on, theme=theme)
        for n, theme in enumerate(themes)
    ]


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2026, 12, 7), date(2026, 12, 7)),
        (date(2026, 12, 13), date(2026, 12, 7)),
        (date(2026, 12, 9), date(2026, 12, 7)),
    ],
    ids=["monday", "sunday", "wednesday"],
)
def test_week_start_of(day: date, expected: date) -> None:
    # Arrange — day из параметров
    # Act
    start = week_start_of(day)
    # Assert
    assert start == expected, f"получили {start}"


def test_week_label_and_last_complete_week() -> None:
    # Arrange
    today = date(2026, 12, 14)
    # Act
    start = last_complete_week(today)
    # Assert
    assert (start, week_label(start)) == (DAY, "2026-W50"), f"получили {start}"


@pytest.mark.parametrize(
    ("current", "previous", "expected"),
    [
        (
            ["Agents"] * 6 + ["Databases"] * 4,
            ["Agents"] * 5 + ["Databases"] * 5,
            {"Agents": Status.RISING, "Databases": Status.FALLING},
        ),
        (
            ["Agents"] * 5 + ["Databases"] * 5,
            ["Agents"] * 5 + ["Databases"] * 5,
            {"Agents": Status.STEADY, "Databases": Status.STEADY},
        ),
        (
            ["Agents"] * 7 + ["Databases"] * 3,
            ["Agents"] * 10,
            {"Agents": Status.FALLING, "Databases": Status.NEW},
        ),
        (
            ["Agents"] * 8 + ["Databases"] * 2,
            ["Agents"] * 10,
            {"Agents": Status.FALLING, "Databases": Status.STEADY},
        ),
        (
            ["Agents"] * 6 + ["Databases"] * 4,
            [],
            {"Agents": Status.STEADY, "Databases": Status.STEADY},
        ),
    ],
    ids=["rise-and-fall", "steady", "new-theme", "too-small-for-new", "no-baseline"],
)
def test_theme_status(current: list[str], previous: list[str], expected: dict[str, Status]) -> None:
    # Arrange
    records = week_of(DAY, current, "now") + week_of(PREV, previous, "old")
    # Act
    report = compute(records, make_taxonomy(), DAY)
    # Assert
    statuses = {theme.name: theme.status for theme in report.themes}
    assert statuses == expected, f"получили {statuses}"


def test_compute_counts_and_excludes_noise() -> None:
    # Arrange
    records = [
        make_record("acme/a", features=("rag", "Rust"), stars=30),
        make_record("acme/b", features=("rag",), stars=20),
        make_record("acme/c", theme=None, new_theme="Robot Pets", features=("rag",)),
        make_record("acme/d", features=("rag",), noise="llm"),
        make_record("acme/e", seen_on=DAY + timedelta(days=7)),
    ]
    taxonomy = make_taxonomy(feature_aliases={"rust": "rust lang"})
    # Act
    report = compute(records, taxonomy, DAY)
    # Assert
    themes = {theme.name: (theme.count, theme.stars) for theme in report.themes}
    features = {feature.name: feature.count for feature in report.features}
    assert report.repos == 3 and report.week == "2026-W50", report
    assert themes == {"Agents": (2, 50), OTHER_THEME: (1, 50)}, themes
    assert features == {"rag": 3}, f"фичи с count<2 отброшены: {features}"
    assert report.themes[0].top[0].full_name == "acme/a", report.themes[0].top
