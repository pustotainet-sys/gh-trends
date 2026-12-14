"""Анализ активности агентных систем через LLM: разборы полунедель и тренды недели.

Работает только с уже собранной активностью и досчитывает недостающее:

- полунедели, у которых есть активность без разбора, — пачками репозиториев в запросе;
- недели, у которых разобраны обе полунедели целиком, а трендов ещё нет, — одним запросом.

Квота Gemini общая с ежедневным сбором трендов. Поэтому запросов за запуск не больше
MAX_REQUESTS_PER_RUN (GitHub запускает расписание и с опозданием на часы — после сброса
квоты такой запуск не должен её выесть), а если модель недоступна, запуск останавливается
и не переходит на слабую: недоделанное доберёт следующий день.
Запуск: python -m ghtrends.agents.analyze
"""

from __future__ import annotations

import logging
import sys
from datetime import UTC, datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from ghtrends.agents.activity import RepoActivity, RepoMetrics
from ghtrends.agents.analysis import (
    REPORTS_KEY,
    RepoReport,
    build_request,
    empty_report,
    pack,
    parse_reports,
    render_activity,
)
from ghtrends.agents.periods import FIRST_HALF, SECOND_HALF
from ghtrends.agents.store import AGENTS_DIR, AgentStore
from ghtrends.agents.trends import build_trends_request, parse_trends
from ghtrends.collect import load_prompt
from ghtrends.config import Settings
from ghtrends.llm import LLMClient, LLMError
from ghtrends.logs import setup_logging

log = logging.getLogger(__name__)

REPO_PROMPT = "agents_repo.md"
TRENDS_PROMPT = "agents_trends.md"
MAX_REQUESTS_PER_RUN = 5
# у агентов нет запасной модели: «высокая нагрузка» (503) лучше переждать, чем терять день
SERVER_ERROR_BACKOFF_S = 30.0
HALF_SUFFIX_CHARS = 2  # "-a" / "-b" в метке полунедели


class AgentLLM(Protocol):
    def complete_json(
        self, system: str, user: str, list_key: str | None = None
    ) -> dict[str, object]: ...


class AgentPrompts(BaseModel):
    model_config = ConfigDict(frozen=True)

    repo: str
    trends: str


class AnalyzeResult(BaseModel):
    reports: int = 0
    weeks: list[str] = []
    requests: int = 0
    stopped: bool = False


def run(
    store: AgentStore,
    llm: AgentLLM,
    prompts: AgentPrompts,
    now: datetime,
    max_requests: int = MAX_REQUESTS_PER_RUN,
) -> AnalyzeResult:
    result = AnalyzeResult()
    labels = store.activity_labels()
    for index, label in enumerate(labels):
        previous = _metrics(store.activities(labels[index - 1])) if index else {}
        if not _analyze_period(
            store, llm, prompts.repo, label, previous, now, max_requests, result
        ):
            return result
    for week in _weeks_ready(store, labels):
        if result.requests >= max_requests:
            log.info("лимит запросов за запуск исчерпан, тренды %s — в следующий раз", week)
            result.stopped = True
            return result
        if not _weekly(store, llm, prompts.trends, week, now, result):
            return result
    log.info(
        "итог: разборов %s, недель %s, запросов %s%s",
        result.reports,
        len(result.weeks),
        result.requests,
        ", остановлено" if result.stopped else "",
    )
    return result


def _analyze_period(
    store: AgentStore,
    llm: AgentLLM,
    system: str,
    label: str,
    previous: dict[str, RepoMetrics],
    now: datetime,
    max_requests: int,
    result: AnalyzeResult,
) -> bool:
    """Разборы одной полунедели; False — дальше в этом запуске не продолжать."""
    pending = [
        activity
        for activity in store.activities(label)
        if not store.has_report(label, activity.repo)
    ]
    quiet = [activity for activity in pending if not activity.items]
    for activity in quiet:
        store.save_report(empty_report(activity, previous, now))
        result.reports += 1
    active = {activity.repo: activity for activity in pending if activity.items}
    blocks = [(repo, render_activity(activity)) for repo, activity in active.items()]
    rendered = dict(blocks)
    for batch in pack(blocks):
        if result.requests >= max_requests:
            log.info("лимит запросов за запуск исчерпан, %s — в следующий раз", label)
            result.stopped = True
            return False
        activities = [active[repo] for repo in batch]
        period = activities[0].period
        result.requests += 1
        try:
            payload = llm.complete_json(
                system,
                build_request(period, (rendered[repo] for repo in batch)),
                list_key=REPORTS_KEY,
            )
        except LLMError as exc:
            log.warning("%s: разбор не получен, остановка до следующего запуска: %s", label, exc)
            result.stopped = True
            return False
        reports = parse_reports(payload, activities, previous, now)
        for report in reports.values():
            store.save_report(report)
        result.reports += len(reports)
        missing = [repo for repo in batch if repo not in reports]
        if missing:
            log.warning("%s: модель не разобрала %s, повтор в следующий раз", label, missing)
        log.info("%s: разобрано %s из %s", label, len(reports), len(batch))
    return True


def _weeks_ready(store: AgentStore, labels: list[str]) -> list[str]:
    """Недели, у которых обе полунедели разобраны целиком, а трендов ещё нет."""
    done = set(store.weekly_weeks())
    weeks = sorted({label[:-HALF_SUFFIX_CHARS] for label in labels})
    ready = []
    for week in weeks:
        halves = [f"{week}-{FIRST_HALF}", f"{week}-{SECOND_HALF}"]
        if week in done or any(half not in labels for half in halves):
            continue
        if all(
            store.has_report(half, activity.repo)
            for half in halves
            for activity in store.activities(half)
        ):
            ready.append(week)
    return ready


def _weekly(
    store: AgentStore,
    llm: AgentLLM,
    system: str,
    week: str,
    now: datetime,
    result: AnalyzeResult,
) -> bool:
    reports: list[RepoReport] = [
        report for half in (FIRST_HALF, SECOND_HALF) for report in store.reports(f"{week}-{half}")
    ]
    earlier = [known for known in store.weekly_weeks() if known < week]
    previous = store.load_weekly(earlier[-1]) if earlier else None
    result.requests += 1
    try:
        payload = llm.complete_json(system, build_trends_request(week, reports, previous))
    except LLMError as exc:
        log.warning("%s: тренды не получены, остановка до следующего запуска: %s", week, exc)
        result.stopped = True
        return False
    weekly = parse_trends(payload, week, reports, now)
    store.save_weekly(weekly)
    result.weeks.append(week)
    log.info("%s: трендов %s, заметных изменений %s", week, len(weekly.trends), len(weekly.notable))
    return True


def _metrics(activities: list[RepoActivity]) -> dict[str, RepoMetrics]:
    return {activity.repo: activity.metrics for activity in activities}


def main() -> int:
    setup_logging()
    settings = Settings.from_env()
    if not settings.agents_gemini_api_key:
        log.warning("GEMINI_API_KEY_AGENTS не задан, анализ пропущен")
        return 0
    prompts = AgentPrompts(
        repo=load_prompt(settings.prompts_dir, REPO_PROMPT),
        trends=load_prompt(settings.prompts_dir, TRENDS_PROMPT),
    )
    llm = LLMClient(
        settings.agents_gemini_api_key,
        settings.agents_gemini_models,
        "",
        (),
        retry_backoff_s=SERVER_ERROR_BACKOFF_S,
    )
    try:
        run(AgentStore(settings.data_dir / AGENTS_DIR), llm, prompts, datetime.now(UTC))
    finally:
        llm.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
