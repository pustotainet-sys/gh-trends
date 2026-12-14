"""Тексты для Telegram (HTML): недельный отчёт, сбор дня и релизы агентных систем."""

from __future__ import annotations

import re
from collections import Counter
from datetime import date
from html import escape

from ghtrends.agents.store import AgentRelease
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
