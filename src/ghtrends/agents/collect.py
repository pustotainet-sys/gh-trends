"""Сбор активности наблюдаемых агентных систем по закрытым полунеделям, без LLM.

Запускается каждый день и досчитывает только недостающее за последние закрытые
полунедели: опоздавший запуск, сбой GitHub или пропущенный день добирает следующий.
Запуск: python -m ghtrends.agents.collect
"""

from __future__ import annotations

import logging
import sys
from datetime import UTC, datetime
from typing import Protocol

import httpx
from pydantic import BaseModel, ConfigDict

from ghtrends.agents.activity import Change, RepoMetrics, build_activity
from ghtrends.agents.periods import Period, closed_periods
from ghtrends.agents.sources import GitHubActivity
from ghtrends.agents.store import AGENTS_DIR, AgentStore
from ghtrends.agents.watchlist import WatchedRepo
from ghtrends.config import Settings
from ghtrends.github import GitHubClient, GitHubError, ReleaseInfo
from ghtrends.logs import setup_logging

log = logging.getLogger(__name__)

# две закрытые полунедели — последняя неделя целиком; глубже не досчитываем
CATCH_UP_PERIODS = 2


class ActivitySource(Protocol):
    def metrics(self, watched: WatchedRepo) -> RepoMetrics: ...

    def changes(self, watched: WatchedRepo, period: Period) -> list[Change]: ...

    def releases(self, watched: WatchedRepo) -> list[ReleaseInfo]: ...


class CollectResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    collected: tuple[str, ...]
    failed: tuple[str, ...]


def run(store: AgentStore, source: ActivitySource, now: datetime) -> CollectResult:
    watchlist = store.load_watchlist()
    collected: list[str] = []
    failed: list[str] = []
    for period in closed_periods(now, CATCH_UP_PERIODS):
        for watched in watchlist.repos:
            if store.has_activity(period.label, watched.repo):
                continue
            key = f"{period.label} {watched.repo}"
            try:
                activity = build_activity(
                    watched,
                    period,
                    source.metrics(watched),
                    source.changes(watched, period),
                    source.releases(watched),
                    now,
                )
            except (httpx.HTTPError, GitHubError) as exc:
                log.warning("%s: активность не собрана: %s", key, exc)
                failed.append(key)
                continue
            store.save_activity(activity)
            counts = activity.counts
            log.info(
                "%s: изменений %s, оставлено %s, служебных %s, ботов %s, сверх бюджета %s, "
                "релизов %s",
                key,
                counts.changes,
                counts.kept,
                counts.service,
                counts.bots,
                counts.over_budget,
                counts.releases,
            )
            collected.append(key)
    log.info("итог: собрано %s, не собрано %s", len(collected), len(failed))
    return CollectResult(collected=tuple(collected), failed=tuple(failed))


def main() -> int:
    setup_logging()
    settings = Settings.from_env()
    client = GitHubClient(settings.github_token)
    try:
        result = run(
            AgentStore(settings.data_dir / AGENTS_DIR), GitHubActivity(client), datetime.now(UTC)
        )
    finally:
        client.close()
    # частичный сбой не валит запуск: собранное записано, остальное доберёт следующий
    return 1 if result.failed and not result.collected else 0


if __name__ == "__main__":
    sys.exit(main())
