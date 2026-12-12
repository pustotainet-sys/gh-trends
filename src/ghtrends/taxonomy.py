"""Таксономия тем и канон фич: её ведёт LLM вместо кластеризации на эмбеддингах."""

from __future__ import annotations

import json
from collections import Counter

from pydantic import BaseModel, ConfigDict, Field

from ghtrends.jsonutil import as_dict, as_list, as_str

OTHER_THEME = "Other"
MAX_THEME_CHARS = 60
MAX_DESCRIPTION_CHARS = 200
MAX_FEATURE_CHARS = 40
MAX_NEW_THEMES_PER_UPDATE = 5
MAX_PROPOSALS_PER_UPDATE = 100
MAX_FEATURES_PER_UPDATE = 300


class Theme(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    description: str


class Taxonomy(BaseModel):
    """Темы и словари синонимов. Ключи словарей — в casefold."""

    model_config = ConfigDict(frozen=True)

    themes: tuple[Theme, ...]
    theme_aliases: dict[str, str] = Field(default_factory=dict)
    feature_aliases: dict[str, str] = Field(default_factory=dict)

    def theme_names(self) -> list[str]:
        return [theme.name for theme in self.themes]

    def canonical_theme(self, raw: str) -> str | None:
        wanted = raw.strip().casefold()
        return next((name for name in self.theme_names() if name.casefold() == wanted), None)

    def theme_of(self, theme: str | None, new_theme: str | None) -> str:
        """Итоговая тема репозитория с учётом сопоставлений, сделанных позже разметки."""
        if theme:
            return theme
        if new_theme:
            return self.theme_aliases.get(new_theme.casefold(), OTHER_THEME)
        return OTHER_THEME

    def feature_of(self, feature: str) -> str:
        return self.feature_aliases.get(feature.casefold(), feature)


def normalize_feature(raw: str) -> str:
    collapsed = " ".join(raw.replace("_", " ").split()).strip(" .,;:-").casefold()
    return collapsed[:MAX_FEATURE_CHARS]


def update_request(taxonomy: Taxonomy, proposals: Counter[str], features: Counter[str]) -> str:
    """Входные данные для недельного обновления таксономии."""
    return json.dumps(
        {
            "themes": [theme.model_dump() for theme in taxonomy.themes],
            "proposed_themes": dict(proposals.most_common(MAX_PROPOSALS_PER_UPDATE)),
            "features": dict(features.most_common(MAX_FEATURES_PER_UPDATE)),
        },
        ensure_ascii=False,
        indent=1,
    )


def apply_update(
    taxonomy: Taxonomy,
    payload: dict[str, object],
    proposals: Counter[str],
    features: Counter[str],
) -> Taxonomy:
    """Принять ответ LLM, отбросив всё, что не прошло проверку."""
    themes = list(taxonomy.themes)
    known = {theme.name.casefold(): theme.name for theme in themes}
    for item in as_list(payload.get("new_themes"))[:MAX_NEW_THEMES_PER_UPDATE]:
        fields = as_dict(item)
        name = as_str(fields.get("name")).strip()[:MAX_THEME_CHARS]
        if not name or name.casefold() in known or name == OTHER_THEME:
            continue
        description = as_str(fields.get("description")).strip()[:MAX_DESCRIPTION_CHARS]
        themes.append(Theme(name=name, description=description))
        known[name.casefold()] = name

    sent_proposals = {proposal.casefold() for proposal in proposals}
    theme_aliases = dict(taxonomy.theme_aliases)
    for raw, target in as_dict(payload.get("theme_aliases")).items():
        key = raw.strip().casefold()
        canonical = known.get(as_str(target).strip().casefold())
        if key in sent_proposals and canonical:
            theme_aliases[key] = canonical

    sent_features = {feature.casefold() for feature in features}
    feature_aliases = dict(taxonomy.feature_aliases)
    for raw, target in as_dict(payload.get("feature_aliases")).items():
        key = raw.strip().casefold()
        canonical = normalize_feature(as_str(target))
        if key in sent_features and canonical and canonical != key:
            feature_aliases[key] = canonical

    return Taxonomy(
        themes=tuple(themes), theme_aliases=theme_aliases, feature_aliases=feature_aliases
    )
