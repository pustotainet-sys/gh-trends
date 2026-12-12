from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import pytest

from ghtrends.collect import ANNOTATE_PROMPT, CollectStats, load_prompt, run
from ghtrends.config import ROOT, Settings
from ghtrends.datastore import DataStore
from ghtrends.github import RepoInfo
from ghtrends.llm import LLMError
from tests.factories import DAY, make_record, make_repo, make_taxonomy

TODAY = date(2026, 12, 10)
REPO_INDEX = re.compile(r'<repo i="(\d+)">')


class FakeSource:
    def __init__(
        self, by_day: dict[date, list[RepoInfo]], followers: dict[str, int] | None = None
    ) -> None:
        self.by_day = by_day
        self.followers = followers or {}
        self.readmes: list[str] = []
        self.owners: list[str] = []

    def search_created_on(self, day: date, min_stars: int) -> list[RepoInfo]:
        return self.by_day.get(day, [])

    def readme(self, full_name: str) -> str:
        self.readmes.append(full_name)
        return f"# {full_name}\n\n" + "Readme text. " * 30

    def owner_followers(self, login: str) -> int | None:
        self.owners.append(login)
        return self.followers.get(login, 10)


class FakeLLM:
    def __init__(self, fail_calls: set[int] | None = None) -> None:
        self.fail_calls = fail_calls or set()
        self.calls = 0

    def available(self) -> bool:
        return True

    def complete_json(self, system: str, user: str) -> dict[str, object]:
        self.calls += 1
        if self.calls in self.fail_calls:
            raise LLMError("down")
        repos = [
            {
                "i": int(index),
                "summary": "s",
                "theme": "Agents",
                "features": ["rag"],
                "is_noise": index == "1",
            }
            for index in REPO_INDEX.findall(user)
        ]
        return {"repos": repos}


def make_settings(data_dir: Path, batch_size: int = 2, max_new: int = 300) -> Settings:
    return Settings.from_env(
        {
            "GH_TRENDS_DATA_DIR": str(data_dir),
            "GH_TRENDS_BATCH_SIZE": str(batch_size),
            "GH_TRENDS_MAX_NEW_PER_RUN": str(max_new),
            "GH_TRENDS_WINDOW_DAYS": "3",
        }
    )


@pytest.fixture
def store(tmp_path: Path) -> DataStore:
    data = DataStore(tmp_path)
    data.save_taxonomy(make_taxonomy())
    data.append(DAY, [make_record("acme/seen")])
    return data


@pytest.mark.parametrize(
    ("fail_calls", "max_new", "expected"),
    [
        (set(), 300, CollectStats(found=6, new=4, noise=2, annotated=3, batches=2)),
        ({1}, 300, CollectStats(found=6, new=4, noise=1, annotated=1, failed_batches=1, batches=2)),
        ({1, 2}, 300, CollectStats(found=6, new=4, noise=1, failed_batches=2, batches=2)),
        (set(), 2, CollectStats(found=6, new=2, noise=1, annotated=2, batches=1)),
    ],
    ids=["all-ok", "one-batch-fails", "all-fail", "capped"],
)
def test_run(
    store: DataStore, tmp_path: Path, fail_calls: set[int], max_new: int, expected: CollectStats
) -> None:
    # Arrange
    source = FakeSource(
        {
            date(2026, 12, 9): [make_repo("acme/top", stars=500), make_repo("acme/seen")],
            date(2026, 12, 8): [make_repo("acme/mid", stars=100), make_repo("acme/top", stars=500)],
            date(2026, 12, 7): [
                make_repo("acme/awesome-x", stars=1),
                make_repo("acme/low", stars=20),
            ],
            date(2026, 12, 1): [make_repo("acme/outside-window")],
        }
    )
    # Act
    stats = run(
        make_settings(tmp_path, max_new=max_new),
        store,
        source,
        FakeLLM(fail_calls),
        "system",
        TODAY,
    )
    # Assert
    assert stats == expected, f"получили {stats}"
    assert "acme/awesome-x" not in source.readmes, "шум по правилам не тянет README"


def test_run_writes_records(store: DataStore, tmp_path: Path) -> None:
    # Arrange
    source = FakeSource(
        {date(2026, 12, 9): [make_repo("acme/a", stars=9), make_repo("acme/b", stars=8)]}
    )
    # Act
    run(make_settings(tmp_path), store, source, FakeLLM(), "system", TODAY)
    # Assert
    records = {rec.full_name: rec for rec in store.iter_records() if rec.seen_on == TODAY}
    assert records["acme/a"].theme == "Agents" and records["acme/a"].noise is None, records
    assert records["acme/b"].noise == "llm", "LLM отметила второй репозиторий шумом"
    saved = (tmp_path / "repos" / "2026-12-10.jsonl").read_text().splitlines()
    assert json.loads(saved[0])["seen_on"] == "2026-12-10", saved[0]


def test_prompts_exist() -> None:
    # Arrange / Act
    prompt = load_prompt(ROOT / "prompts", ANNOTATE_PROMPT)
    # Assert
    assert '"repos"' in prompt, "промпт описывает формат ответа"


def test_run_drops_star_farms_before_readme(store: DataStore, tmp_path: Path) -> None:
    # Arrange
    source = FakeSource(
        {
            date(2026, 12, 9): [
                make_repo("farm/cracked-a", stars=108, forks=0),
                make_repo("farm/cracked-b", stars=109, forks=0),
                make_repo("real/tool", stars=109, forks=8),
                make_repo("lonely/tool", stars=108, forks=0),
            ]
        },
        followers={"farm": 0, "lonely": 3},
    )
    # Act
    stats = run(make_settings(tmp_path), store, source, FakeLLM(), "system", TODAY)
    # Assert
    noise = {rec.full_name: rec.noise for rec in store.iter_records() if rec.seen_on == TODAY}
    assert noise["farm/cracked-a"] == "star-farm" and noise["farm/cracked-b"] == "star-farm", noise
    assert noise["lonely/tool"] != "star-farm", "у владельца есть подписчики"
    assert source.owners == ["farm", "lonely"], f"владелец запрошен один раз: {source.owners}"
    assert "farm/cracked-a" not in source.readmes, "README накрутки не скачивается"
    assert stats.noise == 2 + 1, f"две накрутки + один шум по LLM: {stats}"
