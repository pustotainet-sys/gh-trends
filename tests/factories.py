"""Фабрики тестовых данных."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from ghtrends.agents.activity import Change, ItemKind, RepoActivity, RepoMetrics, build_activity
from ghtrends.agents.analysis import Finding, FindingRef, RepoReport
from ghtrends.agents.periods import Period
from ghtrends.agents.store import AgentRelease
from ghtrends.agents.trends import AgentTrend, AgentWeekly, NotableChange, RepoWeek
from ghtrends.agents.watchlist import WatchedRepo
from ghtrends.github import ReleaseInfo, RepoInfo
from ghtrends.records import RepoRecord
from ghtrends.taxonomy import Taxonomy, Theme

DAY = date(2026, 12, 7)  # понедельник
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def make_repo(
    full_name: str = "acme/tool",
    stars: int = 50,
    forks: int = 1,
    description: str = "A useful tool",
    topics: tuple[str, ...] = (),
    size_kb: int = 120,
    is_template: bool = False,
) -> RepoInfo:
    return RepoInfo(
        full_name=full_name,
        url=f"https://github.com/{full_name}",
        description=description,
        language="Python",
        topics=topics,
        stars=stars,
        forks=forks,
        created_at="2026-12-06T10:00:00Z",
        size_kb=size_kb,
        is_template=is_template,
    )


def make_record(
    full_name: str = "acme/tool",
    seen_on: date = DAY,
    theme: str | None = "Agents",
    new_theme: str | None = None,
    features: tuple[str, ...] = (),
    stars: int = 50,
    noise: str | None = None,
) -> RepoRecord:
    return RepoRecord(
        full_name=full_name,
        url=f"https://github.com/{full_name}",
        description="",
        language="Python",
        topics=(),
        stars=stars,
        forks=0,
        created_at="2026-12-06T10:00:00Z",
        seen_on=seen_on,
        noise=noise,
        summary=f"summary of {full_name}",
        theme=theme,
        new_theme=new_theme,
        features=features,
    )


def make_taxonomy(
    names: tuple[str, ...] = ("Agents", "Databases"),
    theme_aliases: dict[str, str] | None = None,
    feature_aliases: dict[str, str] | None = None,
) -> Taxonomy:
    return Taxonomy(
        themes=tuple(Theme(name=name, description=f"{name} projects") for name in names),
        theme_aliases=theme_aliases or {},
        feature_aliases=feature_aliases or {},
    )


def make_release_info(
    tag: str = "v1.0.0",
    published_at: datetime = NOW,
    prerelease: bool = False,
    body: str = "## Highlights\n- new thing",
) -> ReleaseInfo:
    return ReleaseInfo(
        tag=tag,
        name=tag,
        url=f"https://github.com/acme/agent/releases/tag/{tag}",
        published_at=published_at,
        prerelease=prerelease,
        body=body,
    )


def make_agent_release(
    tag: str = "v1.0.0",
    repo: str = "acme/agent",
    published_at: datetime = NOW,
    notes: str = "new thing",
) -> AgentRelease:
    return AgentRelease(
        repo=repo,
        tag=tag,
        name=tag,
        url=f"https://github.com/{repo}/releases/tag/{tag}",
        published_at=published_at,
        prerelease=False,
        notes=notes,
    )


PERIOD_START = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
PERIOD_END = datetime(2026, 12, 14, 0, 0, tzinfo=UTC)


def make_period() -> Period:
    return Period(label="2026-W50-b", start=PERIOD_START, end=PERIOD_END)


def make_change(
    title: str = "feat: add memory",
    at: datetime = PERIOD_START + timedelta(hours=1),
    author: str = "alice",
    is_bot: bool = False,
    labels: tuple[str, ...] = (),
    body: str = "",
    ref: str = "#1",
) -> Change:
    return Change(
        kind=ItemKind.PULL,
        ref=ref,
        title=title,
        body=body,
        author=author,
        is_bot=is_bot,
        labels=labels,
        at=at,
        url=f"https://github.com/acme/agent/pull/{ref.lstrip('#')}",
    )


def make_metrics(stars: int = 100) -> RepoMetrics:
    return RepoMetrics(stars=stars, forks=5, open_issues=3, open_pulls=2, watchers=7)


def make_activity(
    repo: str = "acme/agent",
    changes: tuple[Change, ...] = (),
    releases: tuple[ReleaseInfo, ...] = (),
    stars: int = 100,
    period: Period | None = None,
) -> RepoActivity:
    return build_activity(
        WatchedRepo(repo=repo),
        period or make_period(),
        make_metrics(stars),
        changes,
        releases,
        NOW,
    )


def make_report(
    repo: str = "acme/agent",
    period: Period | None = None,
    summary: str = "Итог периода",
    features: tuple[Finding, ...] = (),
    breaking: tuple[Finding, ...] = (),
    stars_delta: int | None = 5,
) -> RepoReport:
    activity = make_activity(repo, period=period)
    return RepoReport(
        repo=repo,
        period=activity.period,
        summary=summary,
        features=features,
        breaking=breaking,
        themes_of_work=("память", "голос"),
        metrics=activity.metrics,
        stars_delta=stars_delta,
        counts=activity.counts,
        analyzed_at=NOW,
    )


def make_finding(title: str = "Голосовой режим", refs: tuple[str, ...] = ("#1",)) -> Finding:
    return Finding(
        title=title,
        refs=tuple(
            FindingRef(ref=ref, url=f"https://github.com/acme/agent/pull/{ref.lstrip('#')}")
            for ref in refs
        ),
    )


def make_weekly(week: str = "2026-W50", summary: str = "Неделя агентов") -> AgentWeekly:
    return AgentWeekly(
        week=week,
        start=datetime(2026, 12, 7, tzinfo=UTC),
        end=datetime(2026, 12, 14, tzinfo=UTC),
        summary=summary,
        trends=(
            AgentTrend(
                title="Голос <везде>",
                description="Голосовой режим у двух проектов",
                repos=("acme/agent", "acme/other"),
                continues=True,
            ),
        ),
        notable=(NotableChange(repo="acme/agent", title="Релиз 2.0", why="крупный"),),
        repos=(
            RepoWeek(
                repo="acme/agent", stars=150, stars_delta=12, changes=40, releases=2, authors=5
            ),
            RepoWeek(
                repo="acme/other", stars=90, stars_delta=None, changes=3, releases=0, authors=1
            ),
        ),
        generated_at=NOW,
    )
