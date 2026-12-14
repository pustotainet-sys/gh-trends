"""Тексты для Telegram (HTML): недельный отчёт, сбор дня и агентные системы."""

from __future__ import annotations

import re
from collections import Counter
from datetime import date, datetime, timedelta
from html import escape

from ghtrends.agents.analysis import Finding, RepoReport
from ghtrends.agents.store import AgentRelease
from ghtrends.agents.trends import AgentWeekly, RepoWeek
from ghtrends.records import RepoRecord
from ghtrends.taxonomy import Taxonomy
from ghtrends.trends import FeatureTrend, Status, ThemeTrend, TrendReport

MAX_MESSAGE_CHARS = 4000  # лимит Telegram 4096, с запасом
TOP_THEMES = 8
MOVERS = 6
PERCENT = 100.0
DATE_FORMAT = "%d.%m"
DAY_FORMAT = "%d.%m.%Y"
DAY_TOP_THEMES = 10
DAY_TOP_REPOS = 7
RELEASE_NOTES_CHARS = 500
RELEASE_NOTES_LINES = 8
RECENT_RELEASES = 10
# только разметка из release notes: `Vec<String>` и `<tools>` в тексте остаются
_HTML_TAG = re.compile(
    r"</?(?:h[1-6]|p|br|hr|div|span|a|img|details|summary|b|i|em|strong|code|pre|"
    r"ul|ol|li|table|thead|tbody|tr|td|th|sub|sup|picture|source)\b[^>]*>",
    flags=re.IGNORECASE,
)
_TAG_PREFIX = re.compile(r"^\D*")
PERIOD_FORMAT = "%d.%m %H:%M"
MAX_FINDINGS_PER_HALF = 8
MAX_FINDING_REFS = 3
# конец периода не входит в него: неделя до понедельника 00:00 — это по воскресенье
_LAST_MOMENT = timedelta(seconds=1)
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def format_digest(report: TrendReport) -> str:
    lines = [
        f"<b>Тренды GitHub за {report.week}</b> "
        f"({report.start.strftime(DATE_FORMAT)}–{report.end.strftime(DATE_FORMAT)})",
        f"Новых репозиториев: {report.repos}",
    ]
    if report.baseline_weeks == 0:
        lines.append("<i>Истории для сравнения пока нет — тренды появятся со следующих недель.</i>")
    else:
        lines.append(f"Сравнение со средним за {report.baseline_weeks} нед.")

    new_themes = [theme for theme in report.themes if theme.status is Status.NEW]
    rising = _by_delta(report.themes, Status.RISING)
    rising_features = _by_delta(report.features, Status.RISING) + [
        feature for feature in report.features if feature.status is Status.NEW
    ]
    if new_themes:
        lines += ["", "🆕 <b>Новые темы</b>"]
        lines += [f"• {escape(theme.name)} — {theme.count} репо" for theme in new_themes[:MOVERS]]
    if rising:
        lines += ["", "🚀 <b>Растущие темы</b>"]
        lines += [_mover(theme) for theme in rising[:MOVERS]]
    if rising_features:
        lines += ["", "📈 <b>Растущие фичи</b>"]
        lines += [_mover(feature) for feature in rising_features[:MOVERS]]

    lines += ["", "<b>Топ тем недели</b>"]
    for place, theme in enumerate(report.themes[:TOP_THEMES], start=1):
        lines.append(
            f"{place}. {escape(theme.name)} — {theme.count} репо, "
            f"{_pct(theme.share)}, ★{theme.stars}"
        )
        if theme.top:
            best = theme.top[0]
            lines.append(f"   ↳ {_link(best.url, best.full_name)} ★{best.stars}")
    return _fit(lines)


def format_theme(report: TrendReport, query: str) -> str | None:
    wanted = query.strip().casefold()
    theme = next((theme for theme in report.themes if wanted in theme.name.casefold()), None)
    if theme is None:
        return None
    lines = [
        f"<b>{escape(theme.name)}</b> · {report.week}",
        f"{theme.count} репо, {_pct(theme.share)} ({_signed(theme.delta_pp)} п.п.), ★{theme.stars}",
        "",
    ]
    for repo in theme.top:
        lines.append(f"• {_link(repo.url, repo.full_name)} ★{repo.stars}")
        if repo.summary:
            lines.append(f"  {escape(repo.summary)}")
    return _fit(lines)


def format_day(day: date, records: list[RepoRecord], taxonomy: Taxonomy) -> str:
    """Сводка одного сбора: без сравнения с прошлым, только что появилось."""
    projects = [record for record in records if record.noise is None]
    lines = [
        f"<b>Сбор за {day.strftime(DAY_FORMAT)}</b>",
        f"Новых проектов: {len(projects)} (ещё {len(records) - len(projects)} отсеяно как шум)",
    ]
    if not projects:
        return _fit(lines)
    themes = Counter(taxonomy.theme_of(rec.theme, rec.new_theme) for rec in projects)
    lines += ["", "<b>Темы</b>"]
    lines += [f"• {escape(name)} — {count}" for name, count in themes.most_common(DAY_TOP_THEMES)]
    lines += ["", "<b>Самые звёздные</b>"]
    for record in sorted(projects, key=lambda rec: (-rec.stars, rec.full_name))[:DAY_TOP_REPOS]:
        theme = taxonomy.theme_of(record.theme, record.new_theme)
        lines.append(f"• {_link(record.url, record.full_name)} ★{record.stars} · {escape(theme)}")
        if record.summary:
            lines.append(f"  {escape(record.summary)}")
    return _fit(lines)


def format_theme_list(report: TrendReport) -> str:
    lines = [f"<b>Темы {report.week}</b>"]
    lines += [f"• {escape(theme.name)} — {theme.count}" for theme in report.themes]
    return _fit(lines)


def format_release(release: AgentRelease) -> str:
    """Объявление релиза: проект, версия со ссылкой и начало release notes."""
    # `rust-v0.177.0` и `0.177.0`, `v2026.12.11` и `openclaw 2026.12.11` — одна версия
    version = _TAG_PREFIX.sub("", release.tag)
    title = release.name if version in release.name else f"{release.name} ({release.tag})"
    lines = [
        f"🚀 <b>{escape(release.repo)}</b> — {_link(release.url, title)}",
        f"{release.published_at.strftime(DAY_FORMAT)}"
        + (" · pre-release" if release.prerelease else ""),
    ]
    notes = _notes_excerpt(release.notes)
    if notes:
        lines += ["", *map(escape, notes)]
    return _fit(lines)


def format_release_list(releases: list[AgentRelease]) -> str:
    """Последние объявленные релизы, новые сверху."""
    if not releases:
        return "Релизов пока не было."
    recent = sorted(releases, key=lambda release: release.published_at, reverse=True)
    lines = ["<b>Последние релизы агентных систем</b>"]
    lines += [
        f"• {release.published_at.strftime(DATE_FORMAT)} {escape(release.repo)} — "
        f"{_link(release.url, release.tag)}"
        for release in recent[:RECENT_RELEASES]
    ]
    return _fit(lines)


def format_agents_weekly(weekly: AgentWeekly) -> str:
    """Обзор агентных систем за неделю: итог, общие тренды, заметное и цифры."""
    lines = [
        f"<b>Агентные системы за {weekly.week}</b> ({_span(weekly.start, weekly.end)})",
    ]
    if weekly.summary:
        lines += ["", escape(weekly.summary)]
    if weekly.trends:
        lines += ["", "🔭 <b>Общие тренды</b>"]
        for trend in weekly.trends:
            mark = " <i>(продолжается)</i>" if trend.continues else ""
            lines.append(f"• <b>{escape(trend.title)}</b>{mark}")
            if trend.description:
                lines.append(f"  {escape(trend.description)}")
            lines.append(f"  ↳ {escape(', '.join(_short(repo) for repo in trend.repos))}")
    if weekly.notable:
        lines += ["", "⭐ <b>Заметное</b>"]
        for item in weekly.notable:
            why = f" — {escape(item.why)}" if item.why else ""
            lines.append(f"• {escape(_short(item.repo))}: {escape(item.title)}{why}")
    if weekly.repos:
        lines += ["", "📊 <b>Активность</b>"]
        lines += [_repo_week(week) for week in weekly.repos]
    lines += ["", "Подробно о проекте: /agent &lt;имя&gt;"]
    return _fit(lines)


def format_agent(reports: list[RepoReport]) -> str:
    """Разбор одного проекта по полунеделям, от новых к старым."""
    if not reports:
        return "Разборов этого проекта пока нет."
    ordered = sorted(reports, key=lambda report: report.period.start, reverse=True)
    latest = ordered[0]
    delta = f" ({latest.stars_delta:+d})" if latest.stars_delta is not None else ""
    lines = [f"<b>{escape(latest.repo)}</b> ★{latest.metrics.stars}{delta}"]
    for report in ordered:
        counts = report.counts
        span = _span(report.period.start, report.period.end, PERIOD_FORMAT)
        lines += [
            "",
            f"<i>{report.period.label} · {span}"
            f" · изменений {counts.changes}, релизов {counts.releases}</i>",
            escape(report.summary),
        ]
        lines += _findings("Новое", report.features)
        lines += _findings("Несовместимо", report.breaking)
        if report.themes_of_work:
            lines.append(f"Направления: {escape(', '.join(report.themes_of_work))}")
    return _fit(lines)


def format_agent_list(repos: list[str]) -> str:
    lines = ["Использование: /agent &lt;часть имени&gt;", "", "<b>Наблюдаемые проекты</b>"]
    lines += [f"• {escape(repo)}" for repo in repos]
    return _fit(lines)


def _findings(title: str, findings: tuple[Finding, ...]) -> list[str]:
    if not findings:
        return []
    lines = [f"<b>{title}</b>"]
    for finding in findings[:MAX_FINDINGS_PER_HALF]:
        refs = ", ".join(_link(ref.url, ref.ref) for ref in finding.refs[:MAX_FINDING_REFS])
        lines.append(f"• {escape(finding.title)} ({refs})")
    return lines


def _repo_week(week: RepoWeek) -> str:
    delta = f" ({week.stars_delta:+d})" if week.stars_delta is not None else ""
    return (
        f"• {escape(_short(week.repo))} ★{week.stars}{delta} · изменений {week.changes}"
        f", релизов {week.releases}"
    )


def _short(repo: str) -> str:
    return repo.rsplit("/", 1)[-1]


def _span(start: datetime, end: datetime, fmt: str = DATE_FORMAT) -> str:
    last = end if fmt == PERIOD_FORMAT else end - _LAST_MOMENT
    return f"{start.strftime(fmt)}–{last.strftime(fmt)}"


def _notes_excerpt(notes: str) -> list[str]:
    """Первые строки release notes как текст: без HTML-тегов, разметки ссылок и заголовков."""
    picked: list[str] = []
    size = 0
    for raw in notes.splitlines():
        line = _MD_LINK.sub(r"\1", _HTML_TAG.sub("", raw)).strip().lstrip("#").strip()
        if not line:
            continue
        if size + len(line) > RELEASE_NOTES_CHARS or len(picked) == RELEASE_NOTES_LINES:
            picked.append("…")
            break
        picked.append(line)
        size += len(line)
    return picked


def _by_delta(
    items: tuple[ThemeTrend, ...] | tuple[FeatureTrend, ...], status: Status
) -> list[ThemeTrend | FeatureTrend]:
    picked: list[ThemeTrend | FeatureTrend] = [item for item in items if item.status is status]
    return sorted(picked, key=lambda item: -item.delta_pp)


def _mover(item: ThemeTrend | FeatureTrend) -> str:
    return f"• {escape(item.name)} — {_pct(item.share)} ({_signed(item.delta_pp)} п.п.)"


def _pct(share: float) -> str:
    return f"{PERCENT * share:.1f}%"


def _signed(value: float) -> str:
    return f"{value:+.1f}"


def _link(url: str, text: str) -> str:
    return f'<a href="{escape(url, quote=True)}">{escape(text)}</a>'


def _fit(lines: list[str]) -> str:
    """Склеить строки, не превышая лимит сообщения: лишние строки отбрасываются целиком."""
    kept: list[str] = []
    size = 0
    for line in lines:
        if size + len(line) + 1 > MAX_MESSAGE_CHARS:
            break
        kept.append(line)
        size += len(line) + 1
    return "\n".join(kept)
