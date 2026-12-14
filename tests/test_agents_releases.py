from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from ghtrends.agents.releases import (
    ANNOUNCE_WINDOW,
    NOTES_CHARS,
    VersionKey,
    run,
    select_new,
    version_key,
)
from ghtrends.agents.store import AgentRelease, AgentStore
from ghtrends.agents.watchlist import WatchedRepo, Watchlist
from ghtrends.config import ROOT
from ghtrends.github import ReleaseInfo
from tests.factories import NOW, make_agent_release, make_release_info

HOUR = timedelta(hours=1)


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("v1.2.3", ((1, 2, 3), 1, ())),
        ("1.2", ((1, 2), 1, ())),
        ("rust-v0.177.0", ((0, 177, 0), 1, ())),
        ("v2026.12.11", ((2026, 12, 11), 1, ())),
        ("dsh-v0.3.0-rc.2", ((0, 3, 0), 0, (2,))),
        ("autogpt-platform-beta-v0.12.3", ((0, 12, 3), 1, ())),
        ("v0.75.0-nightly.20261214.g1ae374fd5", ((0, 75, 0), 0, (20261214, 1, 374, 5))),
        ("latest", None),
    ],
    ids=[
        "plain",
        "two-parts",
        "prefixed",
        "calver",
        "rc",
        "beta-in-prefix",
        "nightly",
        "no-version",
    ],
)
def test_version_key(tag: str, expected: VersionKey | None) -> None:
    # Arrange — тег из параметров
    # Act
    key = version_key(tag)
    # Assert
    assert key == expected, f"{tag}: {key}"


@pytest.mark.parametrize(
    ("older", "newer"),
    [
        ("dsh-v0.3.0-rc.2", "dsh-v0.3.0"),
        ("dsh-v0.3.0-rc.1", "dsh-v0.3.0-rc.2"),
        ("v1.9.0", "v1.10.0"),
        ("v2026.11.33", "v2026.12.1"),
        ("v1.2", "v1.2.1"),
    ],
    ids=["stable-above-rc", "rc-order", "numeric-not-lexical", "calver-month", "longer-core"],
)
def test_version_key_order(older: str, newer: str) -> None:
    # Arrange — пара тегов из параметров
    # Act
    older_key, newer_key = version_key(older), version_key(newer)
    # Assert
    assert older_key is not None and newer_key is not None, (older_key, newer_key)
    assert older_key < newer_key, f"{older} должен быть ниже {newer}"


CODEX = WatchedRepo(repo="acme/agent", release_tag=r"rust-v\d+\.\d+\.0")
CALVER = WatchedRepo(repo="acme/agent", release_tag=r"v\d{4}\.\d+\.\d+")
RC_ALLOWED = WatchedRepo(
    repo="acme/agent", release_tag=r"dsh-v\d+\.\d+\.\d+(-rc\.\d+)?", prereleases=True
)
DEFAULT = WatchedRepo(repo="acme/agent")


@pytest.mark.parametrize(
    ("watched", "fetched", "announced", "expected"),
    [
        (DEFAULT, [make_release_info("v1.0.0")], [], ["v1.0.0"]),
        (
            CODEX,
            [
                make_release_info("rust-v0.177.0", NOW - 3 * HOUR),
                make_release_info("rust-v0.177.4", NOW - 2 * HOUR),
                make_release_info("rust-v0.178.0-alpha.5", NOW - HOUR, prerelease=True),
            ],
            [],
            ["rust-v0.177.0"],
        ),
        (DEFAULT, [make_release_info("v2.0.0-beta.1", prerelease=True)], [], []),
        (DEFAULT, [make_release_info("v2.0.0", prerelease=True)], [], []),
        (
            RC_ALLOWED,
            [
                make_release_info("dsh-v0.3.0-alpha.1", NOW - 2 * HOUR, prerelease=True),
                make_release_info("dsh-v0.3.0-rc.1", NOW - HOUR, prerelease=True),
            ],
            [],
            ["dsh-v0.3.0-rc.1"],
        ),
        (
            CALVER,
            [
                make_release_info("v2026.12.10", NOW - 5 * HOUR),
                make_release_info("v2026.11.33", NOW - 2 * HOUR),
                make_release_info("v2026.12.11", NOW - HOUR),
            ],
            [],
            ["v2026.12.10", "v2026.12.11"],
        ),
        (
            CALVER,
            [make_release_info("v2026.11.33", NOW - HOUR)],
            [make_agent_release("v2026.12.10", published_at=NOW - 30 * HOUR)],
            [],
        ),
        (
            DEFAULT,
            [make_release_info("v1.0.0")],
            [make_agent_release("v1.0.0", repo="other/agent")],
            ["v1.0.0"],
        ),
        (DEFAULT, [make_release_info("v1.0.0")], [make_agent_release("v1.0.0")], []),
        (DEFAULT, [make_release_info("v1.0.0", NOW - ANNOUNCE_WINDOW - HOUR)], [], []),
        (
            DEFAULT,
            [make_release_info("v1.1.0", NOW - HOUR), make_release_info("v1.0.0", NOW - 2 * HOUR)],
            [],
            ["v1.0.0", "v1.1.0"],
        ),
    ],
    ids=[
        "stable",
        "patch-and-alpha-filtered",
        "prerelease-tag",
        "prerelease-flag",
        "rc-allowed-alpha-not",
        "backport-after-newer",
        "backport-after-announced",
        "same-tag-other-repo-is-new",
        "already-announced",
        "outside-window",
        "oldest-first",
    ],
)
def test_select_new(
    watched: WatchedRepo,
    fetched: list[ReleaseInfo],
    announced: list[AgentRelease],
    expected: list[str],
) -> None:
    # Arrange — релизы и история из параметров
    # Act
    picked = select_new(watched, fetched, announced, NOW)
    # Assert
    assert [release.tag for release in picked] == expected, f"получили {picked}"
    assert all(release.repo == watched.repo for release in picked), picked


def test_select_new_trims_notes() -> None:
    # Arrange
    fetched = [make_release_info(body="  " + "x" * (NOTES_CHARS * 2))]
    # Act
    picked = select_new(DEFAULT, fetched, [], NOW)
    # Assert
    assert len(picked[0].notes) == NOTES_CHARS, len(picked[0].notes)


class FakeReleases:
    def __init__(self, by_repo: dict[str, list[ReleaseInfo]], failing: set[str]) -> None:
        self._by_repo = by_repo
        self._failing = failing
        self.calls: list[str] = []

    def releases(self, full_name: str) -> list[ReleaseInfo]:
        self.calls.append(full_name)
        if full_name in self._failing:
            raise httpx.ConnectError("down")
        return self._by_repo.get(full_name, [])


def write_watchlist(root: Path, repos: list[str]) -> AgentStore:
    root.mkdir(parents=True, exist_ok=True)
    watchlist = Watchlist(repos=tuple(WatchedRepo(repo=repo) for repo in repos))
    (root / "watchlist.json").write_text(watchlist.model_dump_json(), encoding="utf-8")
    return AgentStore(root)


@pytest.mark.parametrize(
    ("failing", "expected_new", "expected_failed"),
    [
        (set(), ["a/one@v1.0.0", "b/two@v2.0.0"], ()),
        ({"a/one"}, ["b/two@v2.0.0"], ("a/one",)),
        ({"a/one", "b/two"}, [], ("a/one", "b/two")),
    ],
    ids=["all-ok", "one-down", "all-down"],
)
def test_run_appends_new_releases_once(
    tmp_path: Path, failing: set[str], expected_new: list[str], expected_failed: tuple[str, ...]
) -> None:
    # Arrange
    store = write_watchlist(tmp_path / "agents", ["a/one", "b/two"])
    published = {"a/one": [make_release_info("v1.0.0")], "b/two": [make_release_info("v2.0.0")]}
    source = FakeReleases(published, failing)
    # Act
    first = run(store, source, NOW)
    second = run(store, FakeReleases(published, set()), NOW)
    # Assert
    assert [release.key for release in first.announced] == expected_new, first
    assert first.failed == expected_failed, first.failed
    assert source.calls == ["a/one", "b/two"], "каждый репозиторий проверен"
    stored = [release.key for release in store.releases()]
    assert sorted(stored) == ["a/one@v1.0.0", "b/two@v2.0.0"], "второй запуск добрал остальное"
    assert len(second.announced) == len(stored) - len(expected_new), "повторов нет"


def test_store_without_releases(tmp_path: Path) -> None:
    # Arrange
    store = AgentStore(tmp_path / "missing")
    # Act
    written = store.append_releases([])
    # Assert
    assert store.releases() == [] and written == 0, "пустое хранилище"


@pytest.mark.parametrize(
    "fields",
    [
        {"repo": "noslash"},
        {"repo": "a/b/c"},
        {"repo": "/name"},
        {"repo": "a/b", "release_tag": "v(\\d+"},
    ],
    ids=["no-slash", "too-deep", "no-owner", "bad-regex"],
)
def test_watched_repo_rejects_bad_config(fields: dict[str, str]) -> None:
    # Arrange — поля из параметров
    # Act / Assert
    with pytest.raises(ValidationError):
        WatchedRepo.model_validate(fields)


def test_project_watchlist_is_valid() -> None:
    # Arrange
    path = ROOT / "data" / "agents" / "watchlist.json"
    # Act
    watchlist = AgentStore(path.parent).load_watchlist()
    # Assert
    names = [watched.repo for watched in watchlist.repos]
    assert len(names) == len(set(names)) and names, f"повторы или пусто: {names}"
    assert json.loads(path.read_text(encoding="utf-8"))["repos"], "файл читается как JSON"
