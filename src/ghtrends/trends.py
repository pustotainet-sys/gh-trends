"""Недельные тренды: доли тем и фич (DF) среди новых репозиториев против прошлых недель.

DF фичи — доля новых репозиториев недели, у которых она есть. Движение считаем в
процентных пунктах (п.п.) относительно среднего за предыдущие недели с данными.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable
from datetime import date, timedelta
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from ghtrends.records import RepoRecord
from ghtrends.taxonomy import Taxonomy

BASELINE_WEEKS = 4
DAYS_IN_WEEK = 7
MIN_COUNT = 3  # меньше — не считаем ни ростом, ни новой темой: шум
RISE_PP = 1.0
PERCENT = 100.0
MIN_FEATURE_COUNT = 2
MAX_FEATURES = 50
TOP_REPOS_PER_THEME = 3


LabelsOf = Callable[[RepoRecord, Taxonomy], list[str]]


class Status(StrEnum):
    NEW = "new"
    RISING = "rising"
    FALLING = "falling"
    STEADY = "steady"


class TopRepo(BaseModel):
    model_config = ConfigDict(frozen=True)

    full_name: str
    url: str
    stars: int
    summary: str


class ThemeTrend(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    count: int
    share: float
    baseline_share: float
    delta_pp: float
    stars: int
    status: Status
    top: tuple[TopRepo, ...]


class FeatureTrend(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    count: int
    share: float
    baseline_share: float
    delta_pp: float
    status: Status


class TrendReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    week: str
    start: date
    end: date
    repos: int
    baseline_weeks: int
    themes: tuple[ThemeTrend, ...]
    features: tuple[FeatureTrend, ...]


def week_start_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def week_label(start: date) -> str:
    year, week, _ = start.isocalendar()
    return f"{year}-W{week:02d}"


def last_complete_week(today: date) -> date:
    return week_start_of(today) - timedelta(days=DAYS_IN_WEEK)


def compute(records: Iterable[RepoRecord], taxonomy: Taxonomy, week_start: date) -> TrendReport:
    starts = [
        week_start - timedelta(days=DAYS_IN_WEEK * back) for back in range(BASELINE_WEEKS + 1)
    ]
    by_week: dict[date, list[RepoRecord]] = {start: [] for start in starts}
    for record in records:
        bucket = by_week.get(week_start_of(record.seen_on))
        if bucket is not None and record.noise is None:
            bucket.append(record)

    current = by_week[week_start]
    baseline = [by_week[start] for start in starts[1:] if by_week[start]]
    has_baseline = bool(baseline)

    theme_now = _shares(current, taxonomy, _theme_labels)
    theme_base = _mean_shares([_shares(week, taxonomy, _theme_labels) for week in baseline])
    feature_now = _shares(current, taxonomy, _features)
    feature_base = _mean_shares([_shares(week, taxonomy, _features) for week in baseline])
    theme_counts = Counter(_theme(rec, taxonomy) for rec in current)
    feature_counts = Counter(feature for rec in current for feature in _features(rec, taxonomy))

    themes = [
        ThemeTrend(
            name=name,
            count=count,
            share=theme_now[name],
            baseline_share=theme_base.get(name, 0.0),
            delta_pp=_delta(theme_now[name], theme_base.get(name, 0.0)),
            stars=sum(rec.stars for rec in current if _theme(rec, taxonomy) == name),
            status=_status(count, theme_now[name], theme_base.get(name, 0.0), has_baseline),
            top=_top_repos([rec for rec in current if _theme(rec, taxonomy) == name]),
        )
        for name, count in theme_counts.most_common()
    ]
    features = [
        FeatureTrend(
            name=name,
            count=count,
            share=feature_now[name],
            baseline_share=feature_base.get(name, 0.0),
            delta_pp=_delta(feature_now[name], feature_base.get(name, 0.0)),
            status=_status(count, feature_now[name], feature_base.get(name, 0.0), has_baseline),
        )
        for name, count in feature_counts.most_common(MAX_FEATURES)
        if count >= MIN_FEATURE_COUNT
    ]
    return TrendReport(
        week=week_label(week_start),
        start=week_start,
        end=week_start + timedelta(days=DAYS_IN_WEEK - 1),
        repos=len(current),
        baseline_weeks=len(baseline),
        themes=tuple(themes),
        features=tuple(features),
    )


def _theme(record: RepoRecord, taxonomy: Taxonomy) -> str:
    return taxonomy.theme_of(record.theme, record.new_theme)


def _theme_labels(record: RepoRecord, taxonomy: Taxonomy) -> list[str]:
    return [_theme(record, taxonomy)]


def _features(record: RepoRecord, taxonomy: Taxonomy) -> list[str]:
    return sorted({taxonomy.feature_of(feature) for feature in record.features})


def _shares(records: list[RepoRecord], taxonomy: Taxonomy, labels_of: LabelsOf) -> dict[str, float]:
    if not records:
        return {}
    counts = Counter(label for record in records for label in labels_of(record, taxonomy))
    return {label: count / len(records) for label, count in counts.items()}


def _mean_shares(weeks: list[dict[str, float]]) -> dict[str, float]:
    if not weeks:
        return {}
    labels = {label for week in weeks for label in week}
    return {label: sum(week.get(label, 0.0) for week in weeks) / len(weeks) for label in labels}


def _delta(now: float, base: float) -> float:
    return round(PERCENT * (now - base), 2)


def _status(count: int, now: float, base: float, has_baseline: bool) -> Status:
    if not has_baseline or count < MIN_COUNT:
        return Status.STEADY
    if base == 0.0:
        return Status.NEW
    delta = _delta(now, base)
    if delta >= RISE_PP:
        return Status.RISING
    if delta <= -RISE_PP:
        return Status.FALLING
    return Status.STEADY


def _top_repos(records: list[RepoRecord]) -> tuple[TopRepo, ...]:
    best = sorted(records, key=lambda rec: (-rec.stars, rec.full_name))[:TOP_REPOS_PER_THEME]
    return tuple(
        TopRepo(full_name=rec.full_name, url=rec.url, stars=rec.stars, summary=rec.summary)
        for rec in best
    )
