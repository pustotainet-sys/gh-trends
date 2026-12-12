"""Ежедневный сбор: новые репозитории → отсев шума → разметка LLM → data/repos/.

Запуск: python -m ghtrends.collect
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel

from ghtrends.annotate import (
    Annotation,
    RepoForAnnotation,
    build_prompt,
    clean_readme,
    parse_annotations,
)
from ghtrends.config import Settings
from ghtrends.datastore import DataStore
from ghtrends.github import GitHubClient, RepoInfo
from ghtrends.llm import LLMClient, LLMError
from ghtrends.logs import setup_logging
from ghtrends.noise import needs_farm_check, readme_noise, rule_noise, star_farm
from ghtrends.records import RepoRecord
from ghtrends.taxonomy import Taxonomy

log = logging.getLogger(__name__)

ANNOTATE_PROMPT = "annotate.md"
NOISE_BY_LLM = "llm"
EXIT_FAILURE = 1


class RepoSource(Protocol):
    def search_created_on(self, day: date, min_stars: int) -> list[RepoInfo]: ...

    def readme(self, full_name: str) -> str: ...

    def owner_followers(self, login: str) -> int | None: ...


class JsonLLM(Protocol):
    def available(self) -> bool: ...

    def complete_json(self, system: str, user: str) -> dict[str, object]: ...


class CollectStats(BaseModel):
    found: int = 0
    new: int = 0
    noise: int = 0
    annotated: int = 0
    failed_batches: int = 0
    batches: int = 0


def run(
    settings: Settings,
    store: DataStore,
    source: RepoSource,
    llm: JsonLLM,
    system_prompt: str,
    today: date,
) -> CollectStats:
    stats = CollectStats()
    seen = store.seen_names()
    taxonomy = store.load_taxonomy()

    candidates: dict[str, RepoInfo] = {}
    for back in range(1, settings.window_days + 1):
        for repo in source.search_created_on(today - timedelta(days=back), settings.min_stars):
            stats.found += 1
            if repo.full_name not in seen:
                candidates.setdefault(repo.full_name, repo)
    queue = sorted(candidates.values(), key=lambda repo: (-repo.stars, repo.full_name))
    queue = queue[: settings.max_new_per_run]
    stats.new = len(queue)
    log.info("найдено %s, новых к обработке %s", stats.found, stats.new)

    pending: list[RepoForAnnotation] = []
    noise_records: list[RepoRecord] = []
    followers: dict[str, int | None] = {}
    for repo in queue:
        reason = rule_noise(repo) or _farm_noise(source, repo, followers)
        readme = (
            "" if reason else clean_readme(source.readme(repo.full_name), settings.readme_chars)
        )
        reason = reason or readme_noise(repo, readme)
        if reason:
            noise_records.append(_record(repo, today, noise=reason))
        else:
            pending.append(RepoForAnnotation(repo=repo, readme=readme))
    stats.noise += store.append(today, noise_records)

    for start in range(0, len(pending), settings.batch_size):
        batch = pending[start : start + settings.batch_size]
        stats.batches += 1
        annotations = _annotate(llm, system_prompt, taxonomy, batch)
        if annotations is None:
            stats.failed_batches += 1
            continue
        records = [
            _annotated_record(item.repo, today, annotations[index])
            for index, item in enumerate(batch)
            if index in annotations
        ]
        stats.noise += sum(1 for record in records if record.noise)
        stats.annotated += store.append(today, records)
    log.info("итог: %s", stats.model_dump())
    return stats


def _farm_noise(source: RepoSource, repo: RepoInfo, followers: dict[str, int | None]) -> str | None:
    """Проверка на накрутку; владельца запрашиваем, только если форков подозрительно мало."""
    if not needs_farm_check(repo):
        return None
    if repo.owner not in followers:
        followers[repo.owner] = source.owner_followers(repo.owner)
    return star_farm(repo, followers[repo.owner])


def _annotate(
    llm: JsonLLM, system_prompt: str, taxonomy: Taxonomy, batch: Sequence[RepoForAnnotation]
) -> dict[int, Annotation] | None:
    try:
        payload = llm.complete_json(system_prompt, build_prompt(taxonomy, batch))
    except LLMError as exc:
        log.warning("батч не размечен, повторим в следующий запуск: %s", exc)
        return None
    return parse_annotations(payload, len(batch), taxonomy)


def _record(repo: RepoInfo, today: date, noise: str | None) -> RepoRecord:
    return RepoRecord(
        full_name=repo.full_name,
        url=repo.url,
        description=repo.description,
        language=repo.language,
        topics=repo.topics,
        stars=repo.stars,
        forks=repo.forks,
        created_at=repo.created_at,
        seen_on=today,
        noise=noise,
    )


def _annotated_record(repo: RepoInfo, today: date, annotation: Annotation) -> RepoRecord:
    base = _record(repo, today, noise=NOISE_BY_LLM if annotation.is_noise else None)
    return base.model_copy(
        update={
            "summary": annotation.summary,
            "theme": annotation.theme,
            "new_theme": annotation.new_theme,
            "features": annotation.features,
        }
    )


def load_prompt(prompts_dir: Path, name: str) -> str:
    return (prompts_dir / name).read_text(encoding="utf-8")


def main() -> int:
    setup_logging()
    settings = Settings.from_env()
    llm = LLMClient(
        settings.gemini_api_key,
        settings.gemini_models,
        settings.openrouter_api_key,
        settings.openrouter_models,
    )
    if not llm.available():
        log.error("нет ключей LLM: задай GEMINI_API_KEY или OPENROUTER_API_KEY")
        return EXIT_FAILURE
    github = GitHubClient(settings.github_token)
    try:
        stats = run(
            settings,
            DataStore(settings.data_dir),
            github,
            llm,
            load_prompt(settings.prompts_dir, ANNOTATE_PROMPT),
            datetime.now(UTC).date(),
        )
    finally:
        github.close()
        llm.close()
    all_failed = stats.batches > 0 and stats.failed_batches == stats.batches
    return EXIT_FAILURE if all_failed else 0


if __name__ == "__main__":
    sys.exit(main())
