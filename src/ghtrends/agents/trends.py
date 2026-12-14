"""Общие тренды агентных систем за неделю: один запрос к LLM по готовым разборам полунедель.

На вход идут не сырые PR, а компактные разборы — около 30 тысяч символов на неделю,
и тренды прошлой недели, чтобы модель видела, что продолжается, а что ново.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from ghtrends.agents.analysis import RepoReport
from ghtrends.jsonutil import as_dict, as_list, as_str

MAX_WEEK_SUMMARY_CHARS = 1000
MAX_TREND_TITLE_CHARS = 150
MAX_TREND_TEXT_CHARS = 600
MAX_TRENDS = 8
MAX_NOTABLE = 8
MIN_TREND_REPOS = 2  # общий тренд — у нескольких проектов, одиночное идёт в notable


class AgentTrend(BaseModel):
    model_config = ConfigDict(frozen=True)

    title: str
    description: str
    repos: tuple[str, ...]
    continues: bool


class NotableChange(BaseModel):
    model_config = ConfigDict(frozen=True)

    repo: str
    title: str
    why: str


class RepoWeek(BaseModel):
    """Неделя репозитория в цифрах: считает код, не модель."""

    model_config = ConfigDict(frozen=True)

    repo: str
    stars: int
    stars_delta: int | None
    changes: int
    releases: int
    authors: int


class AgentWeekly(BaseModel):
    model_config = ConfigDict(frozen=True)

    week: str
    start: datetime
    end: datetime
    summary: str
    trends: tuple[AgentTrend, ...]
    notable: tuple[NotableChange, ...]
    repos: tuple[RepoWeek, ...]
    generated_at: datetime


def build_trends_request(
    week: str, reports: Sequence[RepoReport], previous: AgentWeekly | None
) -> str:
    payload = {
        "week": week,
        "reports": [
            {
                "repo": report.repo,
                "period": report.period.label,
                "summary": report.summary,
                "features": [finding.title for finding in report.features],
                "breaking": [finding.title for finding in report.breaking],
                "themes_of_work": list(report.themes_of_work),
                "changes": report.counts.changes,
            }
            for report in reports
        ],
        "previous_week": (
            {
                "week": previous.week,
                "summary": previous.summary,
                "trends": [trend.title for trend in previous.trends],
            }
            if previous is not None
            else None
        ),
    }
    return json.dumps(payload, ensure_ascii=False, indent=1)


def parse_trends(
    payload: dict[str, object],
    week: str,
    reports: Sequence[RepoReport],
    generated_at: datetime,
) -> AgentWeekly:
    """Тренды недели; репозитории вне разборов и тренды одного проекта отбрасываются."""
    known = {report.repo for report in reports}
    trends: list[AgentTrend] = []
    for entry in as_list(payload.get("trends")):
        fields = as_dict(entry)
        repos = tuple(
            dict.fromkeys(
                repo
                for repo in (as_str(r).strip() for r in as_list(fields.get("repos")))
                if repo in known
            )
        )
        title = as_str(fields.get("title")).strip()[:MAX_TREND_TITLE_CHARS]
        if title and len(repos) >= MIN_TREND_REPOS:
            trends.append(
                AgentTrend(
                    title=title,
                    description=as_str(fields.get("description")).strip()[:MAX_TREND_TEXT_CHARS],
                    repos=repos,
                    continues=fields.get("continues") is True,
                )
            )
    notable: list[NotableChange] = []
    for entry in as_list(payload.get("notable")):
        fields = as_dict(entry)
        repo = as_str(fields.get("repo")).strip()
        title = as_str(fields.get("title")).strip()[:MAX_TREND_TITLE_CHARS]
        if repo in known and title:
            why = as_str(fields.get("why")).strip()[:MAX_TREND_TEXT_CHARS]
            notable.append(NotableChange(repo=repo, title=title, why=why))
    periods = [report.period for report in reports]
    return AgentWeekly(
        week=week,
        start=min(period.start for period in periods),
        end=max(period.end for period in periods),
        summary=as_str(payload.get("summary")).strip()[:MAX_WEEK_SUMMARY_CHARS],
        trends=tuple(trends[:MAX_TRENDS]),
        notable=tuple(notable[:MAX_NOTABLE]),
        repos=repo_weeks(reports),
        generated_at=generated_at,
    )


def repo_weeks(reports: Sequence[RepoReport]) -> tuple[RepoWeek, ...]:
    """Сумма двух полунедель по репозиторию; звёзды — на конец недели."""
    by_repo: dict[str, list[RepoReport]] = {}
    for report in sorted(reports, key=lambda report: report.period.start):
        by_repo.setdefault(report.repo, []).append(report)
    weeks = []
    for repo, halves in by_repo.items():
        deltas = [half.stars_delta for half in halves]
        weeks.append(
            RepoWeek(
                repo=repo,
                stars=halves[-1].metrics.stars,
                stars_delta=None if None in deltas else sum(d for d in deltas if d is not None),
                changes=sum(half.counts.changes for half in halves),
                releases=sum(half.counts.releases for half in halves),
                authors=max(half.counts.authors for half in halves),
            )
        )
    return tuple(sorted(weeks, key=lambda week: -week.changes))
