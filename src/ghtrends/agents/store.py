"""Данные наблюдения за агентами, отдельно от данных трендов.

data/agents/watchlist.json                         наблюдаемые репозитории и правила релизов
data/agents/releases.jsonl                         объявленные релизы, только дописываются
data/agents/activity/<полунеделя>/<owner>__<name>.json   отобранная активность за период
data/agents/reports/<полунеделя>/<owner>__<name>.json    разбор активности через LLM
data/agents/weekly/YYYY-Www.json                         общие тренды недели
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from ghtrends.agents.activity import RepoActivity
from ghtrends.agents.analysis import RepoReport
from ghtrends.agents.trends import AgentWeekly
from ghtrends.agents.watchlist import Watchlist

AGENTS_DIR = "agents"
WATCHLIST_FILE = "watchlist.json"
RELEASES_FILE = "releases.jsonl"
ACTIVITY_DIR = "activity"
REPORTS_DIR = "reports"
WEEKLY_DIR = "weekly"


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
        self._reports = root / REPORTS_DIR
        self._weekly = root / WEEKLY_DIR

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

    def activity_labels(self) -> list[str]:
        """Полунедели с собранной активностью, от старых к новым."""
        if not self._activity.is_dir():
            return []
        return sorted(path.name for path in self._activity.iterdir() if path.is_dir())

    def activities(self, period_label: str) -> list[RepoActivity]:
        folder = self._activity / period_label
        if not folder.is_dir():
            return []
        return [
            RepoActivity.model_validate_json(path.read_text(encoding="utf-8"))
            for path in sorted(folder.glob("*.json"))
        ]

    def has_report(self, period_label: str, repo: str) -> bool:
        return _repo_file(self._reports, period_label, repo).is_file()

    def save_report(self, report: RepoReport) -> Path:
        path = _repo_file(self._reports, report.period.label, report.repo)
        _write(path, report.model_dump_json(indent=1))
        return path

    def reports(self, period_label: str) -> list[RepoReport]:
        folder = self._reports / period_label
        if not folder.is_dir():
            return []
        return [
            RepoReport.model_validate_json(path.read_text(encoding="utf-8"))
            for path in sorted(folder.glob("*.json"))
        ]

    def latest_reports(self, repo: str, halves: int) -> list[RepoReport]:
        """Разборы проекта за последние halves полунеделей, где они есть, от старых к новым."""
        if not self._reports.is_dir():
            return []
        labels = sorted(
            path.name
            for path in self._reports.iterdir()
            if _repo_file(self._reports, path.name, repo).is_file()
        )
        return [
            RepoReport.model_validate_json(
                _repo_file(self._reports, label, repo).read_text(encoding="utf-8")
            )
            for label in labels[-halves:]
        ]

    def latest_weekly(self) -> AgentWeekly | None:
        weeks = self.weekly_weeks()
        return self.load_weekly(weeks[-1]) if weeks else None

    def save_weekly(self, weekly: AgentWeekly) -> Path:
        path = self._weekly / f"{weekly.week}.json"
        _write(path, weekly.model_dump_json(indent=1))
        return path

    def weekly_weeks(self) -> list[str]:
        if not self._weekly.is_dir():
            return []
        return sorted(path.stem for path in self._weekly.glob("*.json"))

    def load_weekly(self, week: str) -> AgentWeekly | None:
        path = self._weekly / f"{week}.json"
        if not path.is_file():
            return None
        return AgentWeekly.model_validate_json(path.read_text(encoding="utf-8"))

    def _activity_path(self, period_label: str, repo: str) -> Path:
        return _repo_file(self._activity, period_label, repo)


def _repo_file(root: Path, period_label: str, repo: str) -> Path:
    return root / period_label / f"{repo.replace('/', '__')}.json"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")
