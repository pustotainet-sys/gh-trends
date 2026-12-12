"""Разметка репозиториев через LLM: summary, тема, фичи, признак шума."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict

from ghtrends.github import RepoInfo
from ghtrends.jsonutil import as_dict, as_list, as_str
from ghtrends.taxonomy import MAX_THEME_CHARS, Taxonomy, normalize_feature

MAX_SUMMARY_CHARS = 300
MAX_FEATURES = 8

_HTML_TAG = re.compile(r"<[^>]*>")
_MD_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_EMPTY_LINK = re.compile(r"\[\s*\]\([^)]*\)")
_SPACES = re.compile(r"[ \t]+")
_BLANK_LINES = re.compile(r"\n\s*\n\s*\n+")
_REPO_TAG = re.compile(r"</?\s*repo", flags=re.IGNORECASE)


class Annotation(BaseModel):
    model_config = ConfigDict(frozen=True)

    summary: str
    theme: str | None
    new_theme: str | None
    features: tuple[str, ...]
    is_noise: bool


class RepoForAnnotation(BaseModel):
    model_config = ConfigDict(frozen=True)

    repo: RepoInfo
    readme: str


def clean_readme(text: str, limit: int) -> str:
    """README без HTML, картинок и бейджей, обрезанный до limit символов."""
    cleaned = _MD_IMAGE.sub("", text)
    cleaned = _HTML_TAG.sub(" ", cleaned)
    cleaned = _EMPTY_LINK.sub("", cleaned)
    cleaned = _SPACES.sub(" ", cleaned)
    cleaned = _BLANK_LINES.sub("\n\n", cleaned)
    return cleaned.strip()[:limit]


def build_prompt(taxonomy: Taxonomy, batch: Sequence[RepoForAnnotation]) -> str:
    themes = "\n".join(f"- {theme.name}: {theme.description}" for theme in taxonomy.themes)
    blocks = [_repo_block(index, item) for index, item in enumerate(batch)]
    return f"Темы:\n{themes}\n\nРепозитории:\n\n" + "\n\n".join(blocks)


def _repo_block(index: int, item: RepoForAnnotation) -> str:
    meta = {
        "name": item.repo.full_name,
        "description": item.repo.description,
        "language": item.repo.language,
        "topics": list(item.repo.topics),
    }
    # чужой README не должен закрыть наш тег и подменить структуру запроса
    readme = _REPO_TAG.sub("", item.readme)
    return f'<repo i="{index}">\n{json.dumps(meta, ensure_ascii=False)}\nREADME:\n{readme}\n</repo>'


def parse_annotations(
    payload: dict[str, object], size: int, taxonomy: Taxonomy
) -> dict[int, Annotation]:
    """Разметка по индексам батча; некорректные и повторные элементы отбрасываются."""
    parsed: dict[int, Annotation] = {}
    for item in as_list(payload.get("repos")):
        fields = as_dict(item)
        index = fields.get("i")
        if isinstance(index, bool) or not isinstance(index, int):
            continue
        if not 0 <= index < size or index in parsed:
            continue
        parsed[index] = _annotation(fields, taxonomy)
    return parsed


def _annotation(fields: dict[str, object], taxonomy: Taxonomy) -> Annotation:
    raw_theme = as_str(fields.get("theme")).strip()
    raw_new = as_str(fields.get("new_theme")).strip()
    theme = taxonomy.canonical_theme(raw_theme) if raw_theme else None
    if theme is None and raw_theme:
        raw_new = raw_new or raw_theme
    new_theme = None if theme else (raw_new[:MAX_THEME_CHARS] or None)
    features: list[str] = []
    for raw in as_list(fields.get("features")):
        feature = normalize_feature(as_str(raw))
        if feature and feature not in features:
            features.append(feature)
    return Annotation(
        summary=as_str(fields.get("summary")).strip()[:MAX_SUMMARY_CHARS],
        theme=theme,
        new_theme=new_theme,
        features=tuple(features[:MAX_FEATURES]),
        is_noise=fields.get("is_noise") is True,
    )
