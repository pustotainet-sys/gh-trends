"""Данные в репозитории текстом: по JSONL-файлу на день, чтобы git хранил их компактно.

data/repos/YYYY-MM-DD.jsonl   репозитории, впервые увиденные в этот день
data/taxonomy.json           темы и словари синонимов
data/trends/YYYY-Www.json    недельные снимки трендов
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from datetime import date
from pathlib import Path

from ghtrends.records import RepoRecord
from ghtrends.taxonomy import Taxonomy
from ghtrends.trends import TrendReport

REPOS_DIR = "repos"
TRENDS_DIR = "trends"
TAXONOMY_FILE = "taxonomy.json"


class DataStore:
    def __init__(self, root: Path) -> None:
        self._repos = root / REPOS_DIR
        self._trends = root / TRENDS_DIR
        self._taxonomy = root / TAXONOMY_FILE

    def seen_names(self) -> set[str]:
        return {record.full_name for record in self.iter_records()}

    def iter_records(self) -> Iterator[RepoRecord]:
        if not self._repos.is_dir():
            return
        for path in sorted(self._repos.glob("*.jsonl")):
            with path.open(encoding="utf-8") as lines:
                for line in lines:
                    if line.strip():
                        yield RepoRecord.model_validate_json(line)

    def records_on(self, day: date) -> list[RepoRecord]:
        """Записи одного дня сбора: читается только файл этого дня."""
        path = self._repos / f"{day.isoformat()}.jsonl"
        if not path.is_file():
            return []
        with path.open(encoding="utf-8") as lines:
            return [RepoRecord.model_validate_json(line) for line in lines if line.strip()]

    def append(self, day: date, records: Iterable[RepoRecord]) -> int:
        rows = [record.model_dump_json() + "\n" for record in records]
        if not rows:
            return 0
        self._repos.mkdir(parents=True, exist_ok=True)
        with (self._repos / f"{day.isoformat()}.jsonl").open("a", encoding="utf-8") as out:
            out.writelines(rows)
        return len(rows)

    def load_taxonomy(self) -> Taxonomy:
        return Taxonomy.model_validate_json(self._taxonomy.read_text(encoding="utf-8"))

    def save_taxonomy(self, taxonomy: Taxonomy) -> None:
        _write_json(self._taxonomy, taxonomy.model_dump(mode="json"))

    def save_trends(self, report: TrendReport) -> Path:
        path = self._trends / f"{report.week}.json"
        _write_json(path, report.model_dump(mode="json"))
        return path

    def latest_collection_day(self) -> date | None:
        if not self._repos.is_dir():
            return None
        days = sorted(path.stem for path in self._repos.glob("*.jsonl"))
        return date.fromisoformat(days[-1]) if days else None

    def trend_weeks(self) -> list[str]:
        if not self._trends.is_dir():
            return []
        return sorted(path.stem for path in self._trends.glob("*.json"))

    def load_trends(self, week: str) -> TrendReport | None:
        path = self._trends / f"{week}.json"
        if not path.is_file():
            return None
        return TrendReport.model_validate_json(path.read_text(encoding="utf-8"))

    def latest_trends(self) -> TrendReport | None:
        weeks = self.trend_weeks()
        return self.load_trends(weeks[-1]) if weeks else None


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8")
