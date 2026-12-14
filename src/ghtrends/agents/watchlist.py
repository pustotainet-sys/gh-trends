"""Список наблюдаемых агентных репозиториев и правила их релизов."""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, field_validator

# стабильная версия вида 1.2.3 или v1.2.3: префиксы компонентов и сборки отсекаются
DEFAULT_RELEASE_TAG = r"v?\d+\.\d+\.\d+"


class ChangeSource(StrEnum):
    """Откуда брать изменения периода: смёрженные PR или коммиты основной ветки."""

    PULLS = "pulls"
    COMMITS = "commits"


class WatchedRepo(BaseModel):
    """Репозиторий и то, какие его релизы считать заметными.

    release_tag — регулярное выражение на весь тег: им отсекаются побочные компоненты,
    патчи и сборки. prereleases — объявлять ли релизы с флагом prerelease, для проектов
    без стабильных версий. changes — коммиты для проектов, которые не мержат PR в
    этом репозитории.
    """

    model_config = ConfigDict(frozen=True)

    repo: str
    release_tag: str = DEFAULT_RELEASE_TAG
    prereleases: bool = False
    changes: ChangeSource = ChangeSource.PULLS

    @property
    def owner(self) -> str:
        return self.repo.split("/", 1)[0]

    @property
    def name(self) -> str:
        return self.repo.split("/", 1)[1]

    @field_validator("repo")
    @classmethod
    def _full_name(cls, repo: str) -> str:
        owner, _, name = repo.partition("/")
        if not owner or not name or "/" in name:
            raise ValueError(f"нужен owner/name, получили {repo!r}")
        return repo

    @field_validator("release_tag")
    @classmethod
    def _compiles(cls, pattern: str) -> str:
        # re.error не наследует ValueError: без перехвата pydantic не считает его ошибкой поля
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"release_tag не регулярное выражение: {exc}") from exc
        return pattern

    def tag_matches(self, tag: str) -> bool:
        return re.fullmatch(self.release_tag, tag) is not None


class Watchlist(BaseModel):
    model_config = ConfigDict(frozen=True)

    repos: tuple[WatchedRepo, ...]
