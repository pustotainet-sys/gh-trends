from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from ghtrends.agents.analysis import RepoReport
from ghtrends.agents.periods import halves_of
from ghtrends.agents.trends import AgentWeekly
from ghtrends.digest import (
    MAX_MESSAGE_CHARS,
    RECENT_RELEASES,
    RELEASE_NOTES_CHARS,
    format_agent,
    format_agent_list,
    format_agents_weekly,
    format_day,
    format_digest,
    format_release,
    format_release_list,
    format_theme,
    format_theme_list,
)
from ghtrends.records import RepoRecord
from ghtrends.trends import TrendReport, compute
from tests.factories import (
    DAY,
    NOW,
    make_agent_release,
    make_finding,
    make_record,
    make_report,
    make_taxonomy,
    make_weekly,
)


def report_with_history() -> TrendReport:
    prev = DAY - timedelta(days=7)
    records = [make_record(f"acme/old{n}", seen_on=prev, features=("rag",)) for n in range(10)]
    records += [make_record(f"acme/a{n}", features=("mcp server", "rag")) for n in range(5)]
    records += [
        make_record(f"acme/<b>{n}", theme="Databases", features=("mcp server",), stars=99)
        for n in range(5)
    ]
    return compute(records, make_taxonomy(), DAY)


@pytest.mark.parametrize(
    "expected",
    [
        "Тренды GitHub за 2026-W50",
        "🆕 <b>Новые темы</b>",
        "Databases — 5 репо",
        "📈 <b>Растущие фичи</b>",
        "mcp server",
        "acme/&lt;b&gt;0",
    ],
    ids=["title", "new-themes", "new-theme-line", "rising-features", "feature", "escaped-name"],
)
def test_format_digest_sections(expected: str) -> None:
    # Arrange
    report = report_with_history()
    # Act
    text = format_digest(report)
    # Assert
    assert expected in text, text


def test_format_digest_without_history_and_limit() -> None:
    # Arrange
    records = [make_record(f"acme/{'x' * 300}{n}", theme=f"T{n}") for n in range(40)]
    report = compute(records, make_taxonomy(tuple(f"T{n}" for n in range(40))), DAY)
    # Act
    text = format_digest(report)
    # Assert
    assert "Истории для сравнения пока нет" in text, text
    assert len(text) <= MAX_MESSAGE_CHARS, len(text)


@pytest.mark.parametrize(
    ("query", "expected"),
    [("data", "<b>Databases</b>"), ("AGENTS", "<b>Agents</b>"), ("nope", None)],
    ids=["substring", "case-insensitive", "missing"],
)
def test_format_theme(query: str, expected: str | None) -> None:
    # Arrange
    report = report_with_history()
    # Act
    text = format_theme(report, query)
    # Assert
    if expected is None:
        assert text is None, text
    else:
        assert text is not None and expected in text, text


def test_format_theme_list() -> None:
    # Arrange
    report = report_with_history()
    # Act
    text = format_theme_list(report)
    # Assert
    assert "• Agents — 5" in text and "• Databases — 5" in text, text


@pytest.mark.parametrize(
    ("records", "expected", "absent"),
    [
        (
            [
                make_record("acme/big", stars=900),
                make_record("acme/small", stars=20, theme="Databases"),
                make_record("acme/spam", stars=5000, noise="star-farm"),
                make_record("acme/new", theme=None, new_theme="Robot Pets"),
            ],
            [
                "Сбор за 07.12.2026",
                "Новых проектов: 3 (ещё 1 отсеяно как шум)",
                "• Agents — 1",
                "• Other — 1",
                "acme/big</a> ★900 · Agents",
            ],
            ["acme/spam"],
        ),
        (
            [make_record("acme/spam", noise="llm")],
            ["Новых проектов: 0 (ещё 1 отсеяно как шум)"],
            ["Темы", "Самые звёздные"],
        ),
        (
            [make_record("acme/<x>", stars=10)],
            ["acme/&lt;x&gt;"],
            ["acme/<x>"],
        ),
    ],
    ids=["mixed", "only-noise", "escaped"],
)
def test_format_day(records: list[RepoRecord], expected: list[str], absent: list[str]) -> None:
    # Arrange — записи из параметров
    # Act
    text = format_day(DAY, records, make_taxonomy())
    # Assert
    assert all(part in text for part in expected), text
    assert not any(part in text for part in absent), text


def test_format_day_fits_limit() -> None:
    # Arrange
    records = [make_record(f"acme/r{n}", stars=n) for n in range(50)]
    records = [rec.model_copy(update={"summary": "x" * 900}) for rec in records]
    # Act
    text = format_day(DAY, records, make_taxonomy())
    # Assert
    assert len(text) <= MAX_MESSAGE_CHARS, len(text)


@pytest.mark.parametrize(
    ("notes", "expected", "absent"),
    [
        ("## Highlights\n\n- MCP <tools>", ["Highlights", "- MCP &lt;tools&gt;"], ["##"]),
        ("", ["acme/agent", "14.12.2026"], ["…"]),
        ("\n".join(f"line {n}" for n in range(20)), ["line 7", "…"], ["line 8"]),
        ("x" * (RELEASE_NOTES_CHARS + 1), ["…"], ["x" * 10]),
        (
            '[CN](#cn) | [EN](#en)\n<h3 id="en">Added</h3>\n<br>\n- see [docs](https://x.dev)',
            ["CN | EN", "Added", "- see docs"],
            ["#cn", "h3", "br", "x.dev"],
        ),
    ],
    ids=["markdown-escaped", "no-notes", "line-limit", "char-limit", "html-and-links"],
)
def test_format_release(notes: str, expected: list[str], absent: list[str]) -> None:
    # Arrange
    release = make_agent_release("v1.2.0", notes=notes)
    # Act
    text = format_release(release)
    # Assert
    missing = [part for part in expected if part not in text]
    present = [part for part in absent if part in text]
    assert not missing and not present, f"нет {missing}, лишнее {present} в {text!r}"
    assert '<a href="https://github.com/acme/agent/releases/tag/v1.2.0">v1.2.0</a>' in text, text


@pytest.mark.parametrize(
    ("name", "expected_title"),
    [
        ("v1.2.0", ">v1.2.0<"),
        ("Hermes Agent v1.2.0", ">Hermes Agent v1.2.0<"),
        ("Olympus", ">Olympus (v1.2.0)<"),
        ("1.2.0", ">1.2.0<"),
        ("agent 1.2.0", ">agent 1.2.0<"),
    ],
    ids=["tag-only", "name-with-tag", "name-without-tag", "name-inside-tag", "product-and-version"],
)
def test_format_release_title(name: str, expected_title: str) -> None:
    # Arrange
    release = make_agent_release("v1.2.0").model_copy(update={"name": name})
    # Act
    text = format_release(release)
    # Assert
    assert expected_title in text, text


@pytest.mark.parametrize(
    ("count", "expected_lines"),
    [(0, 1), (1, 2), (RECENT_RELEASES + 5, RECENT_RELEASES + 1)],
    ids=["empty", "one", "capped"],
)
def test_format_release_list(count: int, expected_lines: int) -> None:
    # Arrange
    releases = [
        make_agent_release(f"v1.{n}.0", published_at=NOW - timedelta(days=count - n))
        for n in range(count)
    ]
    # Act
    text = format_release_list(releases)
    # Assert
    assert len(text.splitlines()) == expected_lines, text
    if count:
        assert text.splitlines()[1].endswith(f">v1.{count - 1}.0</a>"), "новые сверху"


@pytest.mark.parametrize(
    ("weekly", "expected", "absent"),
    [
        (
            make_weekly(),
            [
                "Агентные системы за 2026-W50</b> (07.12–13.12)",
                "Неделя агентов",
                "<b>Голос &lt;везде&gt;</b> <i>(продолжается)</i>",
                "↳ agent, other",
                "• agent: Релиз 2.0 — крупный",
                "• agent ★150 (+12) · изменений 40, релизов 2",
                "• other ★90 · изменений 3, релизов 0",
                "/agent &lt;имя&gt;",
            ],
            ["<везде>"],
        ),
        (
            make_weekly().model_copy(update={"trends": (), "notable": (), "summary": ""}),
            ["Агентные системы за 2026-W50", "📊"],
            ["🔭", "⭐"],
        ),
    ],
    ids=["full", "no-trends"],
)
def test_format_agents_weekly(weekly: AgentWeekly, expected: list[str], absent: list[str]) -> None:
    # Arrange — обзор из параметров
    # Act
    text = format_agents_weekly(weekly)
    # Assert
    missing = [part for part in expected if part not in text]
    present = [part for part in absent if part in text]
    assert not missing and not present, f"нет {missing}, лишнее {present} в {text!r}"


FIRST, SECOND = halves_of(datetime(2026, 12, 7, tzinfo=UTC))


@pytest.mark.parametrize(
    ("reports", "expected", "absent"),
    [
        (
            [
                make_report(period=FIRST, summary="первая", stars_delta=3),
                make_report(
                    period=SECOND,
                    summary="вторая <b>",
                    features=(make_finding("Голос", ("#1", "#2")),),
                    breaking=(make_finding("Удалён флаг", ("#3",)),),
                    stars_delta=7,
                ),
            ],
            [
                "<b>acme/agent</b> ★100 (+7)",
                "2026-W50-b · 10.12 12:00–14.12 00:00",
                "вторая &lt;b&gt;",
                '• Голос (<a href="https://github.com/acme/agent/pull/1">#1</a>, ',
                "<b>Несовместимо</b>",
                "Направления: память, голос",
            ],
            [],
        ),
        ([make_report(stars_delta=None)], ["<b>acme/agent</b> ★100\n"], ["Новое", "(+"]),
        ([], ["Разборов этого проекта пока нет."], []),
    ],
    ids=["two-halves", "no-delta-no-features", "empty"],
)
def test_format_agent(reports: list[RepoReport], expected: list[str], absent: list[str]) -> None:
    # Arrange — разборы из параметров
    # Act
    text = format_agent(reports)
    # Assert
    missing = [part for part in expected if part not in text]
    present = [part for part in absent if part in text]
    assert not missing and not present, f"нет {missing}, лишнее {present} в {text!r}"
    if len(reports) == 2:
        assert text.index("W50-b") < text.index("W50-a"), "свежая полунеделя первой"


def test_format_agent_list() -> None:
    # Arrange
    repos = ["openai/codex", "acme/<x>"]
    # Act
    text = format_agent_list(repos)
    # Assert
    assert "• openai/codex" in text and "acme/&lt;x&gt;" in text, text
