"""Полунедели анализа агентных систем: Пн 00:00 → Чт 12:00 и Чт 12:00 → Пн 00:00 UTC.

Границы считаются от понедельника недели, а не от момента запуска: опоздавший или
повторный запуск берёт тот же период, поэтому ничего не теряется и не задваивается.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta

from pydantic import BaseModel, ConfigDict

from ghtrends.trends import DAYS_IN_WEEK, week_label, week_start_of

HALF_WEEK = timedelta(days=DAYS_IN_WEEK) / 2
FIRST_HALF = "a"
SECOND_HALF = "b"


class Period(BaseModel):
    model_config = ConfigDict(frozen=True)

    label: str
    start: datetime
    end: datetime

    def contains(self, moment: datetime) -> bool:
        return self.start <= moment < self.end


def halves_of(monday: datetime) -> tuple[Period, Period]:
    label = week_label(monday.date())
    middle = monday + HALF_WEEK
    return (
        Period(label=f"{label}-{FIRST_HALF}", start=monday, end=middle),
        Period(label=f"{label}-{SECOND_HALF}", start=middle, end=monday + 2 * HALF_WEEK),
    )


def closed_periods(now: datetime, count: int) -> list[Period]:
    """Последние count закрытых полунедель, от старых к новым."""
    picked: list[Period] = []
    for period in _backwards(now):
        if period.end <= now:
            picked.append(period)
        if len(picked) == count:
            break
    return picked[::-1]


def _backwards(now: datetime) -> Iterator[Period]:
    monday = datetime.combine(week_start_of(now.astimezone(UTC).date()), time(), tzinfo=UTC)
    while True:
        first, second = halves_of(monday)
        yield second
        yield first
        monday -= timedelta(days=DAYS_IN_WEEK)
