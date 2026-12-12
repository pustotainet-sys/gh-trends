from __future__ import annotations

from datetime import timedelta

import pytest

from ghtrends.digest import MAX_MESSAGE_CHARS, format_digest, format_theme, format_theme_list
from ghtrends.trends import TrendReport, compute
from tests.factories import DAY, make_record, make_taxonomy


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
