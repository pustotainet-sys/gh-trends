"""Отсев шума правилами — до README и LLM, чтобы не тратить на него квоту."""

from __future__ import annotations

import re

from ghtrends.github import RepoInfo

NOISE_NAME = re.compile(
    r"(^|[-_.])(awesome|dotfiles|homework|assignment|leetcode|resume|portfolio)([-_.]|$)",
    flags=re.IGNORECASE,
)
NOISE_TOPICS = frozenset({"awesome-list", "awesome", "dotfiles", "homework", "portfolio"})
MIN_README_CHARS = 200
# сети накрутки: звёзды есть, а форков почти нет и у владельца ни одного подписчика
MIN_STARS_FOR_FARM_CHECK = 50
MAX_FARM_FORK_RATIO = 0.02

REASON_NAME = "name"
REASON_TOPIC = "topic"
REASON_PROFILE = "profile"
REASON_PAGES = "pages-site"
REASON_TEMPLATE = "template"
REASON_EMPTY = "empty"
REASON_STAR_FARM = "star-farm"


def rule_noise(repo: RepoInfo) -> str | None:
    """Причина отсева по метаданным или None."""
    if repo.name.casefold() == repo.owner.casefold():
        return REASON_PROFILE
    if repo.name.casefold().endswith(".github.io"):
        return REASON_PAGES
    if NOISE_NAME.search(repo.name):
        return REASON_NAME
    if NOISE_TOPICS.intersection(topic.casefold() for topic in repo.topics):
        return REASON_TOPIC
    if repo.is_template:
        return REASON_TEMPLATE
    if repo.size_kb == 0:
        return REASON_EMPTY
    return None


def needs_farm_check(repo: RepoInfo) -> bool:
    """Мало форков для такого числа звёзд — стоит посмотреть на владельца."""
    return repo.stars >= MIN_STARS_FOR_FARM_CHECK and repo.forks < MAX_FARM_FORK_RATIO * repo.stars


def star_farm(repo: RepoInfo, owner_followers: int | None) -> str | None:
    """Накрученный репозиторий: звёзды без форков у владельца без подписчиков.

    Список stargazers GitHub больше не отдаёт, поэтому пересечение звездящих
    аккаунтов не проверить; эти два признака на реальных данных отделяют сети
    накрутки от проектов с тем же числом звёзд.
    """
    if needs_farm_check(repo) and owner_followers == 0:
        return REASON_STAR_FARM
    return None


def readme_noise(repo: RepoInfo, readme: str) -> str | None:
    """Нечего анализировать: ни описания, ни содержательного README."""
    if not repo.description.strip() and len(readme.strip()) < MIN_README_CHARS:
        return REASON_EMPTY
    return None
