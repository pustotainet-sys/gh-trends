"""Фабрики тестовых данных."""

from __future__ import annotations

from datetime import date

from ghtrends.github import RepoInfo
from ghtrends.records import RepoRecord
from ghtrends.taxonomy import Taxonomy, Theme

DAY = date(2026, 12, 7)  # понедельник


def make_repo(
    full_name: str = "acme/tool",
    stars: int = 50,
    forks: int = 1,
    description: str = "A useful tool",
    topics: tuple[str, ...] = (),
    size_kb: int = 120,
    is_template: bool = False,
) -> RepoInfo:
    return RepoInfo(
        full_name=full_name,
        url=f"https://github.com/{full_name}",
        description=description,
        language="Python",
        topics=topics,
        stars=stars,
        forks=forks,
        created_at="2026-12-06T10:00:00Z",
        size_kb=size_kb,
        is_template=is_template,
    )


def make_record(
    full_name: str = "acme/tool",
    seen_on: date = DAY,
    theme: str | None = "Agents",
    new_theme: str | None = None,
    features: tuple[str, ...] = (),
    stars: int = 50,
    noise: str | None = None,
) -> RepoRecord:
    return RepoRecord(
        full_name=full_name,
        url=f"https://github.com/{full_name}",
        description="",
        language="Python",
        topics=(),
        stars=stars,
        forks=0,
        created_at="2026-12-06T10:00:00Z",
        seen_on=seen_on,
        noise=noise,
        summary=f"summary of {full_name}",
        theme=theme,
        new_theme=new_theme,
        features=features,
    )


def make_taxonomy(
    names: tuple[str, ...] = ("Agents", "Databases"),
    theme_aliases: dict[str, str] | None = None,
    feature_aliases: dict[str, str] | None = None,
) -> Taxonomy:
    return Taxonomy(
        themes=tuple(Theme(name=name, description=f"{name} projects") for name in names),
        theme_aliases=theme_aliases or {},
        feature_aliases=feature_aliases or {},
    )
