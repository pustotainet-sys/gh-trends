"""Данные наблюдения за агентами, отдельно от данных трендов.

data/agents/watchlist.json                         наблюдаемые репозитории и правила релизов
data/agents/releases.jsonl                         объявленные релизы, только дописываются
data/agents/activity/<полунеделя>/<owner>__<name>.json   отобранная активность за период
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from ghtrends.agents.activity import RepoActivity
from ghtrends.agents.watchlist import Watchlist

AGENTS_DIR = "agents"
WATCHLIST_FILE = "watchlist.json"
RELEASES_FILE = "releases.jsonl"
ACTIVITY_DIR = "activity"


class AgentRelease(BaseModel):
    """Релиз, прошедший фильтры: его объявляет бот."""

    model_config = ConfigDict(frozen=True)

    repo: str
    tag: str
    name: str
    url: str
    published_at: datetime
    prerelease: bool
    notes: str

    @property
    def key(self) -> str:
        return f"{self.repo}@{self.tag}"


class AgentStore:
    def __init__(self, root: Path) -> None:
        self._watchlist = root / WATCHLIST_FILE
        self._releases = root / RELEASES_FILE
        self._activity = root / ACTIVITY_DIR

    def load_watchlist(self) -> Watchlist:
        return Watchlist.model_validate_json(self._watchlist.read_text(encoding="utf-8"))

    def releases(self) -> list[AgentRelease]:
        """Все объявленные релизы в порядке записи."""
        if not self._releases.is_file():
            return []
        with self._releases.open(encoding="utf-8") as lines:
            return [AgentRelease.model_validate_json(line) for line in lines if line.strip()]

    def append_releases(self, releases: Iterable[AgentRelease]) -> int:
        rows = [release.model_dump_json() + "\n" for release in releases]
        if not rows:
            return 0
        self._releases.parent.mkdir(parents=True, exist_ok=True)
        with self._releases.open("a", encoding="utf-8") as out:
            out.writelines(rows)
        return len(rows)

    def has_activity(self, period_label: str, repo: str) -> bool:
        return self._activity_path(period_label, repo).is_file()

    def save_activity(self, activity: RepoActivity) -> Path:
        path = self._activity_path(activity.period.label, activity.repo)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(activity.model_dump_json() + "\n", encoding="utf-8")
        return path

    def load_activity(self, period_label: str, repo: str) -> RepoActivity | None:
        path = self._activity_path(period_label, repo)
        if not path.is_file():
            return None
        return RepoActivity.model_validate_json(path.read_text(encoding="utf-8"))

    def _activity_path(self, period_label: str, repo: str) -> Path:
        return self._activity / period_label / f"{repo.replace('/', '__')}.json"
