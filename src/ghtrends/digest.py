"""Тексты для Telegram (HTML) из недельного отчёта."""

from __future__ import annotations

from collections import Counter
from datetime import date
from html import escape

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
