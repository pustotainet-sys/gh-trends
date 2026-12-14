from __future__ import annotations

from datetime import timedelta

import pytest

from ghtrends.agents.activity import (
    ACTIVITY_BUDGET,
    CHANGE_BODY_CHARS,
    ITEM_OVERHEAD,
    RELEASES_BUDGET,
    Category,
    ItemKind,
    build_activity,
    classify,
)
from ghtrends.agents.watchlist import WatchedRepo
from ghtrends.github import ReleaseInfo
from tests.factories import (
    NOW,
    PERIOD_END,
    PERIOD_START,
    make_change,
    make_metrics,
    make_period,
    make_release_info,
)

WATCHED = WatchedRepo(repo="acme/agent")
RC_ALLOWED = WatchedRepo(
    repo="acme/agent", release_tag=r"v\d+\.\d+\.\d+(-rc\.\d+)?", prereleases=True
)
HOUR = timedelta(hours=1)


@pytest.mark.parametrize(
    ("title", "labels", "expected"),
    [
        ("feat(cron): retry once after restart", (), Category.FEAT),
        ("improve: cut tool definitions", (), Category.FEAT),
        ("perf!: faster session search", (), Category.PERF),
        ("fix(telegram): hide tool names", (), Category.FIX),
        ("refactor(cli): simplify status", (), Category.REFACTOR),
        ("chore(deps): bump httpx", (), None),
        ("test(gateway): start polling", (), None),
        ("docs: archive notes", (), None),
        ("CI: diff-aware approvals", (), None),
        ("Bump vite from 5 to 6", (), None),
        ("Merge branch 'main'", (), None),
        ("Add Vim-style yank motions", (), Category.OTHER),
        ("Add Vim-style yank motions", ("enhancement",), Category.FEAT),
        ("Handle Linux sleep", ("Bug",), Category.FIX),
        ("Update README", ("documentation",), None),
        ("weird(scope): something", (), Category.OTHER),
    ],
    ids=[
        "feat-scoped",
        "improve",
        "perf-breaking",
        "fix",
        "refactor",
        "chore-deps",
        "test",
        "docs",
        "ci-uppercase",
        "bump-untyped",
        "merge-untyped",
        "untyped",
        "feature-label",
        "bug-label",
        "docs-label",
        "unknown-type",
    ],
)
def test_classify(title: str, labels: tuple[str, ...], expected: Category | None) -> None:
    # Arrange — заголовок и метки из параметров
    # Act
    category = classify(title, labels)
    # Assert
    assert category == expected, f"{title!r} {labels}: {category}"


def test_build_activity_filters_and_orders() -> None:
    # Arrange
    changes = [
        make_change("refactor: tidy", ref="#1"),
        make_change("fix: crash", ref="#2", at=PERIOD_START + 2 * HOUR),
        make_change("feat: memory", ref="#3", at=PERIOD_START + 3 * HOUR, body="long  body\ntext"),
        make_change("Bump x", ref="#4", author="dependabot", is_bot=True),
        make_change("chore: lint", ref="#5"),
        make_change("feat: too early", ref="#6", at=PERIOD_START - HOUR),
        make_change("feat: at end", ref="#7", at=PERIOD_END),
        make_change("fix: other bug", ref="#8", author="bob", at=PERIOD_START + HOUR),
    ]
    # Act
    activity = build_activity(WATCHED, make_period(), make_metrics(), changes, [], NOW)
    # Assert
    assert [item.ref for item in activity.items] == ["#3", "#8", "#2", "#1"], activity.items
    assert activity.items[0].text == "long body text", "описание feat без лишних пробелов"
    assert all(not item.text for item in activity.items[1:]), "описания только у feat и perf"
    counts = activity.counts
    assert (counts.changes, counts.bots, counts.service, counts.kept) == (6, 1, 1, 4), counts
    assert counts.authors == 2 and counts.over_budget == 0, counts
    assert counts.by_category == {"refactor": 1, "fix": 2, "feat": 1}, counts.by_category


def test_build_activity_budget_titles_before_bodies() -> None:
    # Arrange
    title = "feat: " + "x" * 94
    per_item = len(title) + ITEM_OVERHEAD
    fits = (ACTIVITY_BUDGET // per_item) - 1
    body = "b" * (CHANGE_BODY_CHARS * 2)
    changes = [make_change(title, ref=f"#{n}", body=body) for n in range(fits + 5)]
    changes.append(make_change("fix: " + "y" * 95, ref="#fix"))
    # Act
    activity = build_activity(WATCHED, make_period(), make_metrics(), changes, [], NOW)
    # Assert
    kept = activity.counts.kept
    assert kept == fits + 1, f"оставлено {kept}, влезает {fits + 1} заголовков"
    assert activity.counts.over_budget == len(changes) - kept, activity.counts
    with_body = [item for item in activity.items if item.text]
    assert all(len(item.text) == CHANGE_BODY_CHARS for item in with_body), "описание обрезано"
    assert len(with_body) < kept, "на описания всех feat бюджета не хватает"
    used = sum(len(item.title) + len(item.text) + ITEM_OVERHEAD for item in activity.items)
    assert used <= ACTIVITY_BUDGET, f"бюджет превышен: {used}"


@pytest.mark.parametrize(
    ("watched", "releases", "expected"),
    [
        (WATCHED, [make_release_info("v1.0.0", PERIOD_START + HOUR)], ["v1.0.0"]),
        (WATCHED, [make_release_info("v1.0.1-nightly", PERIOD_START + HOUR, prerelease=True)], []),
        (WATCHED, [make_release_info("cli-v0.6.1", PERIOD_START + HOUR)], ["cli-v0.6.1"]),
        (
            RC_ALLOWED,
            [make_release_info("v1.0.0-rc.1", PERIOD_START + HOUR, prerelease=True)],
            ["v1.0.0-rc.1"],
        ),
        (
            RC_ALLOWED,
            [make_release_info("v1.0.0-alpha.1", PERIOD_START + HOUR, prerelease=True)],
            [],
        ),
        (WATCHED, [make_release_info("v0.9.0", PERIOD_START - HOUR)], []),
        (
            WATCHED,
            [
                make_release_info("v1.1.0", PERIOD_START + 2 * HOUR),
                make_release_info("v1.0.0", PERIOD_START + HOUR),
            ],
            ["v1.0.0", "v1.1.0"],
        ),
    ],
    ids=[
        "stable",
        "nightly",
        "stable-side-component",
        "allowed-rc",
        "alpha-not-allowed",
        "outside-period",
        "chronological",
    ],
)
def test_build_activity_releases(
    watched: WatchedRepo, releases: list[ReleaseInfo], expected: list[str]
) -> None:
    # Arrange — релизы из параметров
    # Act
    activity = build_activity(watched, make_period(), make_metrics(), [], releases, NOW)
    # Assert
    assert [item.ref for item in activity.items] == expected, activity.items
    assert all(item.kind is ItemKind.RELEASE for item in activity.items), activity.items
    assert activity.counts.releases == len(expected), activity.counts


def test_build_activity_release_notes_budget() -> None:
    # Arrange
    notes = "n" * RELEASES_BUDGET
    releases = [
        make_release_info(f"v1.{n}.0", PERIOD_START + n * HOUR, body=notes) for n in range(1, 4)
    ]
    # Act
    activity = build_activity(WATCHED, make_period(), make_metrics(), [], releases, NOW)
    # Assert
    lengths = [len(item.text) for item in activity.items]
    assert lengths[0] > 0 and lengths[-1] == 0, f"поздние релизы без текста: {lengths}"
    assert len(activity.items) == len(releases), "релизы не теряются, теряется только текст"
