"""Недельный пересчёт: обновить таксономию по прошедшей неделе и записать тренды.

Запуск: python -m ghtrends.weekly [--week YYYY-MM-DD]  (любой день нужной недели)
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections import Counter
from datetime import UTC, date, datetime, timedelta

from ghtrends.collect import JsonLLM, load_prompt
from ghtrends.config import Settings
from ghtrends.datastore import DataStore
from ghtrends.llm import LLMClient, LLMError
from ghtrends.logs import setup_logging
from ghtrends.records import RepoRecord
from ghtrends.taxonomy import Taxonomy, apply_update, update_request
from ghtrends.trends import DAYS_IN_WEEK, TrendReport, compute, last_complete_week, week_start_of

log = logging.getLogger(__name__)

TAXONOMY_PROMPT = "taxonomy.md"


def run(store: DataStore, llm: JsonLLM, system_prompt: str, week_start: date) -> TrendReport:
    records = list(store.iter_records())
    week = [rec for rec in records if _in_week(rec, week_start) and rec.noise is None]
    taxonomy = store.load_taxonomy()
    proposals, features = _unmapped(week, taxonomy)
    if (proposals or features) and llm.available():
        try:
            payload = llm.complete_json(
                system_prompt, update_request(taxonomy, proposals, features)
            )
        except LLMError as exc:
            log.warning("таксономия не обновлена, тренды по прежней: %s", exc)
        else:
            taxonomy = apply_update(taxonomy, payload, proposals, features)
            store.save_taxonomy(taxonomy)
    report = compute(records, taxonomy, week_start)
    path = store.save_trends(report)
    log.info("тренды %s: %s репозиториев, записано в %s", report.week, report.repos, path.name)
    return report


def _in_week(record: RepoRecord, week_start: date) -> bool:
    return week_start <= record.seen_on < week_start + timedelta(days=DAYS_IN_WEEK)


def _unmapped(records: list[RepoRecord], taxonomy: Taxonomy) -> tuple[Counter[str], Counter[str]]:
    canonical = set(taxonomy.feature_aliases.values())
    proposals = Counter(
        rec.new_theme
        for rec in records
        if rec.new_theme and rec.new_theme.casefold() not in taxonomy.theme_aliases
    )
    features = Counter(
        feature
        for rec in records
        for feature in rec.features
        if feature not in taxonomy.feature_aliases and feature not in canonical
    )
    return proposals, features


def main(argv: list[str] | None = None) -> int:
    setup_logging()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--week", type=date.fromisoformat, help="любой день нужной недели")
    args = parser.parse_args(argv)
    week_arg: date | None = args.week
    week_start = (
        week_start_of(week_arg) if week_arg else last_complete_week(datetime.now(UTC).date())
    )
    settings = Settings.from_env()
    llm = LLMClient(
        settings.gemini_api_key,
        settings.gemini_models,
        settings.openrouter_api_key,
        settings.openrouter_models,
    )
    try:
        run(
            DataStore(settings.data_dir),
            llm,
            load_prompt(settings.prompts_dir, TAXONOMY_PROMPT),
            week_start,
        )
    finally:
        llm.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
