"""Запись о репозитории в данных проекта."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict


class RepoRecord(BaseModel):
    """Репозиторий в момент первого появления в выборке и его разметка."""

    model_config = ConfigDict(frozen=True)

    full_name: str
    url: str
    description: str
    language: str
    topics: tuple[str, ...]
    stars: int
    forks: int
    created_at: str
    seen_on: date
    noise: str | None = None
    summary: str = ""
    theme: str | None = None
    new_theme: str | None = None
    features: tuple[str, ...] = ()
