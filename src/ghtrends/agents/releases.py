"""Ежечасная проверка релизов наблюдаемых агентных систем, без LLM.

Новые заметные релизы дописываются в data/agents/releases.jsonl, бот их объявляет.
Запуск: python -m ghtrends.agents.releases
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Protocol

import httpx
from pydantic import BaseModel, ConfigDict

from ghtrends.agents.store import AGENTS_DIR, AgentRelease, AgentStore
from ghtrends.agents.watchlist import WatchedRepo
from ghtrends.config import Settings
from ghtrends.github import GitHubClient, ReleaseInfo
from ghtrends.logs import setup_logging

log = logging.getLogger(__name__)

# старше этого релиз не объявляется: первый запуск не вываливает историю,
# а запаздывающий запуск по расписанию всё равно ничего не пропускает
ANNOUNCE_WINDOW = timedelta(hours=48)
NOTES_CHARS = 1000
_VERSION = re.compile(r"(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.]+))?$")
_NUMBER = re.compile(r"\d+")
STABLE = 1
PRERELEASE = 0

VersionKey = tuple[tuple[int, ...], int, tuple[int, ...]]


class ReleaseSource(Protocol):
    def releases(self, full_name: str) -> list[ReleaseInfo]: ...


class CheckResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    announced: tuple[AgentRelease, ...]
    failed: tuple[str, ...]


def version_key(tag: str) -> VersionKey | None:
    """Порядок версий по тегу: числа версии, затем стабильная выше своих rc и alpha.

    `rust-v0.177.0`, `v2026.12.11`, `dsh-v0.3.0-rc.2`; тег без версии — None.
    """
    match = _VERSION.search(tag)
    if match is None:
        return None
    core = tuple(int(part) for part in match.group(1).split("."))
    suffix = match.group(2)
    if suffix is None:
        return core, STABLE, ()
    return core, PRERELEASE, tuple(int(part) for part in _NUMBER.findall(suffix))


def select_new(
    watched: WatchedRepo,
    fetched: Iterable[ReleaseInfo],
    announced: Iterable[AgentRelease],
    now: datetime,
) -> list[AgentRelease]:
    """Заметные релизы, которых ещё нет в объявленных, от старых к новым.

    Бэкпорт в старую ветку (`v2026.11.33` после `v2026.12.10`) не объявляется: раньше
    него уже вышла или была объявлена версия выше.
    """
    eligible = sorted(
        (
            release
            for release in fetched
            if watched.tag_matches(release.tag) and (watched.prereleases or not release.prerelease)
        ),
        key=lambda release: release.published_at,
    )
    history = [release for release in announced if release.repo == watched.repo]
    known = {release.tag for release in history}
    dated_tags = [(release.published_at, release.tag) for release in history] + [
        (release.published_at, release.tag) for release in eligible
    ]
    earlier = [(when, key) for when, tag in dated_tags if (key := version_key(tag)) is not None]
    picked: list[AgentRelease] = []
    for release in eligible:
        if release.tag in known or release.published_at < now - ANNOUNCE_WINDOW:
            continue
        key = version_key(release.tag)
        if key is not None and any(
            when < release.published_at and other > key for when, other in earlier
        ):
            log.info("%s %s: бэкпорт, не объявляю", watched.repo, release.tag)
            continue
        picked.append(_announced(watched.repo, release))
    return picked


def run(store: AgentStore, source: ReleaseSource, now: datetime) -> CheckResult:
    announced = store.releases()
    found: list[AgentRelease] = []
    failed: list[str] = []
    for watched in store.load_watchlist().repos:
        try:
            fetched = source.releases(watched.repo)
        except httpx.HTTPError as exc:
            log.warning("%s: релизы не получены: %s", watched.repo, type(exc).__name__)
            failed.append(watched.repo)
            continue
        found.extend(select_new(watched, fetched, announced, now))
    store.append_releases(found)
    for release in found:
        log.info("новый релиз %s", release.key)
    log.info("итог: новых релизов %s, не проверено %s", len(found), len(failed))
    return CheckResult(announced=tuple(found), failed=tuple(failed))


def _announced(repo: str, release: ReleaseInfo) -> AgentRelease:
    return AgentRelease(
        repo=repo,
        tag=release.tag,
        name=release.name,
        url=release.url,
        published_at=release.published_at,
        prerelease=release.prerelease,
        notes=release.body.strip()[:NOTES_CHARS],
    )


def main() -> int:
    setup_logging()
    settings = Settings.from_env()
    store = AgentStore(settings.data_dir / AGENTS_DIR)
    github = GitHubClient(settings.github_token)
    try:
        result = run(store, github, datetime.now(UTC))
    finally:
        github.close()
    watched = len(store.load_watchlist().repos)
    # частичный сбой не валит запуск: найденное записано, остальное проверит следующий
    return 1 if watched and len(result.failed) == watched else 0


if __name__ == "__main__":
    sys.exit(main())
