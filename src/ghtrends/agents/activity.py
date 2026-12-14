"""Активность репозитория за период: что из неё отдавать в анализ и в каком порядке.

Изменений у крупных проектов слишком много для одного запроса к LLM (у openclaw около
2000 PR за полунеделю), поэтому отбор идёт правилами, без модели:

- боты зависимостей и CI и служебные изменения (test, ci, docs, chore) отбрасываются;
  остальные боты остаются: codex, например, публикует все PR через бота-приложение;
- остальное по приоритету: релизы, feat, perf, fix, прочее, refactor;
- сначала в бюджет символов укладываются заголовки, затем, пока бюджет остаётся,
  описания feat и perf: широта важнее подробностей; отброшенное и не влезшее
  подсчитывается, чтобы анализ знал настоящий объём.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from ghtrends.agents.periods import Period
from ghtrends.agents.watchlist import ChangeSource, WatchedRepo
from ghtrends.github import ReleaseInfo

# около 12 тысяч токенов на репозиторий за полунеделю: 8 репозиториев — 1–2 запроса к LLM
ACTIVITY_BUDGET = 48_000
RELEASES_BUDGET = 16_000
RELEASE_NOTES_CHARS = 6_000
CHANGE_BODY_CHARS = 280
ITEM_OVERHEAD = 24  # ссылка, категория и разметка элемента в запросе


class Category(StrEnum):
    FEAT = "feat"
    PERF = "perf"
    FIX = "fix"
    OTHER = "other"
    REFACTOR = "refactor"


PRIORITY = (Category.FEAT, Category.PERF, Category.FIX, Category.OTHER, Category.REFACTOR)
WITH_BODY = frozenset({Category.FEAT, Category.PERF})
TYPE_CATEGORY = {
    "feat": Category.FEAT,
    "feature": Category.FEAT,
    "add": Category.FEAT,
    "improve": Category.FEAT,
    "new": Category.FEAT,
    "perf": Category.PERF,
    "fix": Category.FIX,
    "bugfix": Category.FIX,
    "hotfix": Category.FIX,
    "refactor": Category.REFACTOR,
}
SERVICE_TYPES = frozenset(
    {
        "test",
        "tests",
        "ci",
        "build",
        "chore",
        "docs",
        "doc",
        "style",
        "deps",
        "release",
        "revert",
        "bump",
        "merge",
        "wip",
    }
)
SERVICE_STARTS = ("bump ", "merge ", "revert ", "release ", "update dependencies")
SERVICE_LABELS = frozenset({"dependencies", "documentation", "docs", "ci", "tests"})
FEAT_LABELS = frozenset({"feature", "enhancement"})
FIX_LABELS = frozenset({"bug", "bugfix"})
_TYPE = re.compile(r"^\s*([A-Za-z]+)(?:\([^)]*\))?!?:")
_SPACES = re.compile(r"\s+")


class ItemKind(StrEnum):
    RELEASE = "release"
    PULL = "pull"
    COMMIT = "commit"


class Change(BaseModel):
    """Смёрженный PR или коммит основной ветки."""

    model_config = ConfigDict(frozen=True)

    kind: ItemKind
    ref: str
    title: str
    body: str
    author: str
    is_bot: bool
    labels: tuple[str, ...]
    at: datetime
    url: str


class RepoMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    stars: int
    forks: int
    open_issues: int
    open_pulls: int
    watchers: int


class ActivityItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: ItemKind
    ref: str
    title: str
    category: Category | None
    text: str
    url: str
    at: datetime


class ActivityCounts(BaseModel):
    """Настоящий объём периода: сколько было, сколько отброшено и почему."""

    model_config = ConfigDict(frozen=True)

    changes: int
    bots: int
    service: int
    kept: int
    over_budget: int
    authors: int
    releases: int
    by_category: dict[str, int]


class RepoActivity(BaseModel):
    model_config = ConfigDict(frozen=True)

    repo: str
    period: Period
    source: ChangeSource
    collected_at: datetime
    metrics: RepoMetrics
    counts: ActivityCounts
    items: tuple[ActivityItem, ...]


def has_type_prefix(title: str) -> bool:
    """Заголовок уже начинается с conventional-типа: `fix(core): …`."""
    return _TYPE.match(title) is not None


def classify(title: str, labels: Iterable[str]) -> Category | None:
    """Категория изменения по conventional-префиксу или меткам; None — служебное."""
    match = _TYPE.match(title)
    if match is not None:
        kind = match.group(1).casefold()
        if kind in SERVICE_TYPES:
            return None
        return TYPE_CATEGORY.get(kind, Category.OTHER)
    if title.strip().casefold().startswith(SERVICE_STARTS):
        return None
    names = {label.casefold() for label in labels}
    if names & FEAT_LABELS:
        return Category.FEAT
    if names & FIX_LABELS:
        return Category.FIX
    if names & SERVICE_LABELS:
        return None
    return Category.OTHER


def build_activity(
    watched: WatchedRepo,
    period: Period,
    metrics: RepoMetrics,
    changes: Iterable[Change],
    releases: Iterable[ReleaseInfo],
    collected_at: datetime,
) -> RepoActivity:
    release_items = _release_items(watched, period, releases)
    budget = ACTIVITY_BUDGET - sum(_cost(item) for item in release_items)

    in_period = [change for change in changes if period.contains(change.at)]
    humans = [change for change in in_period if not change.is_bot]
    classified = [(change, classify(change.title, change.labels)) for change in humans]
    candidates = [(change, category) for change, category in classified if category is not None]
    candidates.sort(key=lambda pair: (PRIORITY.index(pair[1]), pair[0].at))

    kept: list[ActivityItem] = []
    bodies: list[str] = []
    over_budget = 0
    for change, category in candidates:
        item = _change_item(change, category)
        if _cost(item) > budget:
            over_budget += 1
            continue
        budget -= _cost(item)
        kept.append(item)
        bodies.append(_body(change) if category in WITH_BODY else "")
    for index, body in enumerate(bodies):
        if body and len(body) <= budget:
            budget -= len(body)
            kept[index] = kept[index].model_copy(update={"text": body})

    counts = ActivityCounts(
        changes=len(in_period),
        bots=len(in_period) - len(humans),
        service=len(humans) - len(candidates),
        kept=len(kept),
        over_budget=over_budget,
        authors=len({change.author for change in humans if change.author}),
        releases=len(release_items),
        by_category=dict(Counter(str(category) for _, category in candidates)),
    )
    return RepoActivity(
        repo=watched.repo,
        period=period,
        source=watched.changes,
        collected_at=collected_at,
        metrics=metrics,
        counts=counts,
        items=(*release_items, *kept),
    )


def _release_items(
    watched: WatchedRepo, period: Period, releases: Iterable[ReleaseInfo]
) -> list[ActivityItem]:
    """Стабильные релизы периода и разрешённые pre-release, от старых к новым, в своём бюджете.

    Ночные и alpha-сборки сюда не попадают: их у codex и gemini-cli по несколько в день.
    """
    picked = sorted(
        (
            release
            for release in releases
            if period.contains(release.published_at)
            and (
                not release.prerelease or (watched.prereleases and watched.tag_matches(release.tag))
            )
        ),
        key=lambda release: release.published_at,
    )
    items: list[ActivityItem] = []
    budget = RELEASES_BUDGET
    for release in picked:
        item = ActivityItem(
            kind=ItemKind.RELEASE,
            ref=release.tag,
            title=release.name,
            category=None,
            text=release.body.strip()[:RELEASE_NOTES_CHARS],
            url=release.url,
            at=release.published_at,
        )
        if _cost(item) > budget:
            item = item.model_copy(update={"text": ""})
        budget -= _cost(item)
        items.append(item)
    return items


def _change_item(change: Change, category: Category) -> ActivityItem:
    return ActivityItem(
        kind=change.kind,
        ref=change.ref,
        title=change.title.strip(),
        category=category,
        text="",
        url=change.url,
        at=change.at,
    )


def _body(change: Change) -> str:
    return _SPACES.sub(" ", change.body).strip()[:CHANGE_BODY_CHARS]


def _cost(item: ActivityItem) -> int:
    return len(item.title) + len(item.text) + ITEM_OVERHEAD
