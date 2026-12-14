"""Разбор активности репозитория за полунеделю через LLM: запрос, упаковка и строгая проверка.

Ссылки в ответе (`#123`, `v1.0.0`, sha коммита) обязаны быть из входа этого же
репозитория: пункт без подтверждённой ссылки отбрасывается — это защита от выдуманных
фич. Тексты PR и релизов — чужие данные внутри тега <repo>, не инструкции модели.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from ghtrends.agents.activity import (
    ActivityCounts,
    ActivityItem,
    ItemKind,
    RepoActivity,
    RepoMetrics,
    has_type_prefix,
)
from ghtrends.agents.periods import Period
from ghtrends.jsonutil import as_dict, as_list, as_str

# около 30 тысяч токенов на запрос: openclaw и hermes вдвоём, мелкие репозитории пачкой
REQUEST_CHARS = 120_000
MAX_SUMMARY_CHARS = 800
MAX_TITLE_CHARS = 200
MAX_FEATURES = 12
MAX_BREAKING = 6
MAX_THEMES = 6
MAX_REFS = 8
PERIOD_FORMAT = "%d.%m %H:%M"
NO_ACTIVITY_SUMMARY = "Заметной активности за период нет."
REPORTS_KEY = "repos"  # ключ списка разборов в ответе модели
_REPO_TAG = re.compile(r"</?\s*repo", flags=re.IGNORECASE)


class FindingRef(BaseModel):
    model_config = ConfigDict(frozen=True)

    ref: str
    url: str


class Finding(BaseModel):
    """Фича или breaking change с подтверждающими ссылками на PR, коммиты и релизы."""

    model_config = ConfigDict(frozen=True)

    title: str
    refs: tuple[FindingRef, ...]


class RepoReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    repo: str
    period: Period
    summary: str
    features: tuple[Finding, ...]
    breaking: tuple[Finding, ...]
    themes_of_work: tuple[str, ...]
    metrics: RepoMetrics
    stars_delta: int | None
    counts: ActivityCounts
    analyzed_at: datetime


def render_activity(activity: RepoActivity) -> str:
    """Блок одного репозитория для запроса: объём периода, релизы и изменения."""
    counts = activity.counts
    categories = ", ".join(f"{name} {count}" for name, count in sorted(counts.by_category.items()))
    changes = [item for item in activity.items if item.kind is not ItemKind.RELEASE]
    releases = [item for item in activity.items if item.kind is ItemKind.RELEASE]
    lines = [
        f'<repo name="{activity.repo}">',
        f"Изменений за период: {counts.changes} (ботов {counts.bots}, служебных {counts.service})"
        f"; по категориям: {categories or 'нет'}; авторов {counts.authors}.",
        f"Ниже {len(changes)} изменений по приоритету, ещё {counts.over_budget} не вошли.",
    ]
    if releases:
        lines.append("Релизы:")
        lines += [_render_item(item) for item in releases]
    if changes:
        lines.append("Изменения:")
        lines += [_render_item(item) for item in changes]
    lines.append("</repo>")
    return "\n".join(lines)


def pack(blocks: Sequence[tuple[str, str]], limit: int = REQUEST_CHARS) -> list[list[str]]:
    """Имена репозиториев по запросам: подряд, пока суммарный блок не превысит limit.

    Блок больше limit идёт отдельным запросом — урезать его здесь уже нечем.
    """
    batches: list[list[str]] = []
    size = 0
    for repo, block in blocks:
        if batches and size + len(block) <= limit:
            batches[-1].append(repo)
            size += len(block)
            continue
        batches.append([repo])
        size = len(block)
    return batches


def build_request(period: Period, blocks: Iterable[str]) -> str:
    span = f"{period.start.strftime(PERIOD_FORMAT)} – {period.end.strftime(PERIOD_FORMAT)} UTC"
    return f"Период: {period.label} ({span})\n\n" + "\n\n".join(blocks)


def parse_reports(
    payload: dict[str, object],
    activities: Sequence[RepoActivity],
    previous: dict[str, RepoMetrics],
    analyzed_at: datetime,
) -> dict[str, RepoReport]:
    """Разборы по именам репозиториев запроса; чужие имена и повторы отбрасываются."""
    by_repo = {activity.repo: activity for activity in activities}
    parsed: dict[str, RepoReport] = {}
    for item in as_list(payload.get(REPORTS_KEY)):
        fields = as_dict(item)
        repo = as_str(fields.get("repo")).strip()
        activity = by_repo.get(repo)
        if activity is None or repo in parsed:
            continue
        refs = {item.ref: item.url for item in activity.items}
        parsed[repo] = RepoReport(
            repo=repo,
            period=activity.period,
            summary=as_str(fields.get("summary")).strip()[:MAX_SUMMARY_CHARS],
            features=_findings(fields.get("features"), refs, MAX_FEATURES),
            breaking=_findings(fields.get("breaking"), refs, MAX_BREAKING),
            themes_of_work=_themes(fields.get("themes_of_work")),
            metrics=activity.metrics,
            stars_delta=_stars_delta(activity, previous),
            counts=activity.counts,
            analyzed_at=analyzed_at,
        )
    return parsed


def empty_report(
    activity: RepoActivity, previous: dict[str, RepoMetrics], analyzed_at: datetime
) -> RepoReport:
    """Разбор без LLM: за период нет ни релизов, ни изменений."""
    return RepoReport(
        repo=activity.repo,
        period=activity.period,
        summary=NO_ACTIVITY_SUMMARY,
        features=(),
        breaking=(),
        themes_of_work=(),
        metrics=activity.metrics,
        stars_delta=_stars_delta(activity, previous),
        counts=activity.counts,
        analyzed_at=analyzed_at,
    )


def _render_item(item: ActivityItem) -> str:
    # у `fix(core): …` категория уже в заголовке; иначе она выведена по меткам и нужна модели
    category = f" {item.category}" if item.category and not has_type_prefix(item.title) else ""
    head = f"[{item.ref}]{category} {_clean(item.title)}"
    if not item.text:
        return head
    if item.kind is ItemKind.RELEASE:
        return f"{head}\n{_clean(item.text)}"
    return f"{head} — {_clean(item.text)}"


def _clean(text: str) -> str:
    # чужой текст не должен закрыть наш тег и подменить структуру запроса
    return _REPO_TAG.sub("", text)


def _findings(raw: object, refs: dict[str, str], limit: int) -> tuple[Finding, ...]:
    findings: list[Finding] = []
    for entry in as_list(raw):
        fields = as_dict(entry)
        title = as_str(fields.get("title")).strip()[:MAX_TITLE_CHARS]
        confirmed: list[FindingRef] = []
        for ref in (as_str(value).strip() for value in as_list(fields.get("refs"))):
            if ref in refs and all(known.ref != ref for known in confirmed):
                confirmed.append(FindingRef(ref=ref, url=refs[ref]))
        if title and confirmed:
            findings.append(Finding(title=title, refs=tuple(confirmed[:MAX_REFS])))
    return tuple(findings[:limit])


def _themes(raw: object) -> tuple[str, ...]:
    themes = [as_str(theme).strip()[:MAX_TITLE_CHARS] for theme in as_list(raw)]
    return tuple(theme for theme in themes if theme)[:MAX_THEMES]


def _stars_delta(activity: RepoActivity, previous: dict[str, RepoMetrics]) -> int | None:
    before = previous.get(activity.repo)
    return activity.metrics.stars - before.stars if before is not None else None
