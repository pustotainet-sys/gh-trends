from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from ghtrends.agents.periods import closed_periods, halves_of

MONDAY = datetime(2026, 12, 7, tzinfo=UTC)


def test_halves_of() -> None:
    # Arrange — понедельник недели 2026-W50
    # Act
    first, second = halves_of(MONDAY)
    # Assert
    assert (first.label, second.label) == ("2026-W50-a", "2026-W50-b"), (first, second)
    assert first.start == MONDAY and first.end == datetime(2026, 12, 10, 12, tzinfo=UTC), first
    assert second.start == first.end and second.end == MONDAY + timedelta(days=7), second
    assert first.contains(first.start) and not first.contains(first.end), "конец не входит"


@pytest.mark.parametrize(
    ("now", "count", "expected"),
    [
        (datetime(2026, 12, 14, 6, tzinfo=UTC), 2, ["2026-W50-a", "2026-W50-b"]),
        (datetime(2026, 12, 14, 0, tzinfo=UTC), 2, ["2026-W50-a", "2026-W50-b"]),
        (datetime(2026, 12, 13, 23, tzinfo=UTC), 2, ["2026-W49-b", "2026-W50-a"]),
        (datetime(2026, 12, 18, 6, tzinfo=UTC), 2, ["2026-W50-b", "2026-W51-a"]),
        (datetime(2026, 12, 17, 12, tzinfo=UTC), 1, ["2026-W51-a"]),
        (datetime(2026, 12, 14, 6, tzinfo=UTC), 3, ["2026-W49-b", "2026-W50-a", "2026-W50-b"]),
        (datetime(2027, 1, 4, 6, tzinfo=UTC), 2, ["2026-W53-a", "2026-W53-b"]),
        (datetime(2026, 12, 14, 9, tzinfo=timezone(timedelta(hours=3))), 1, ["2026-W50-b"]),
    ],
    ids=[
        "monday-morning",
        "exactly-at-boundary",
        "sunday-night",
        "friday-morning",
        "thursday-noon",
        "three-periods",
        "iso-year-boundary",
        "other-timezone",
    ],
)
def test_closed_periods(now: datetime, count: int, expected: list[str]) -> None:
    # Arrange — момент из параметров
    # Act
    periods = closed_periods(now, count)
    # Assert
    assert [period.label for period in periods] == expected, periods
    assert all(period.end <= now for period in periods), "только закрытые"
