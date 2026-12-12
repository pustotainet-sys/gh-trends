from __future__ import annotations

import json
from collections import Counter

import pytest

from ghtrends.taxonomy import OTHER_THEME, apply_update, normalize_feature, update_request
from tests.factories import make_taxonomy


@pytest.mark.parametrize(
    ("theme", "new_theme", "aliases", "expected"),
    [
        ("Agents", None, {}, "Agents"),
        (None, "Robot Pets", {"robot pets": "Agents"}, "Agents"),
        (None, "Robot Pets", {}, OTHER_THEME),
        (None, None, {}, OTHER_THEME),
    ],
    ids=["direct", "aliased-proposal", "unmapped-proposal", "nothing"],
)
def test_theme_of(
    theme: str | None, new_theme: str | None, aliases: dict[str, str], expected: str
) -> None:
    # Arrange
    taxonomy = make_taxonomy(theme_aliases=aliases)
    # Act
    resolved = taxonomy.theme_of(theme, new_theme)
    # Assert
    assert resolved == expected, f"получили {resolved}"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("MCP_Server", "mcp server"), ("  Rust. ", "rust"), ("a" * 60, "a" * 40), ("--", "")],
    ids=["underscore", "trim", "cut", "punctuation-only"],
)
def test_normalize_feature(raw: str, expected: str) -> None:
    # Arrange — raw из параметров
    # Act
    normalized = normalize_feature(raw)
    # Assert
    assert normalized == expected, f"получили {normalized!r}"


def test_apply_update_accepts_valid_and_drops_invalid() -> None:
    # Arrange
    taxonomy = make_taxonomy()
    proposals = Counter({"Robot Pets": 4, "Agent Toolkits": 2})
    features = Counter({"model context protocol": 3, "rust": 1})
    payload: dict[str, object] = {
        "new_themes": [
            {"name": "Robotics", "description": "robots"},
            {"name": "agents", "description": "duplicate of existing"},
            {"name": "", "description": "empty"},
            {"name": "Other", "description": "reserved"},
        ],
        "theme_aliases": {
            "Robot Pets": "robotics",
            "Agent Toolkits": "Agents",
            "Never Sent": "Agents",
            "Unknown Target": "Nope",
        },
        "feature_aliases": {
            "model context protocol": "MCP Server",
            "rust": "rust",
            "not sent": "x",
        },
    }
    # Act
    updated = apply_update(taxonomy, payload, proposals, features)
    # Assert
    assert updated.theme_names() == ["Agents", "Databases", "Robotics"], updated.theme_names()
    assert updated.theme_aliases == {"robot pets": "Robotics", "agent toolkits": "Agents"}, (
        updated.theme_aliases
    )
    assert updated.feature_aliases == {"model context protocol": "mcp server"}, (
        updated.feature_aliases
    )


def test_apply_update_caps_new_themes() -> None:
    # Arrange
    payload: dict[str, object] = {
        "new_themes": [{"name": f"T{n}", "description": ""} for n in range(9)]
    }
    # Act
    updated = apply_update(make_taxonomy(), payload, Counter(), Counter())
    # Assert
    assert len(updated.themes) == 2 + 5, f"тем {len(updated.themes)}"


def test_update_request_is_json() -> None:
    # Arrange
    taxonomy = make_taxonomy()
    # Act
    request = json.loads(update_request(taxonomy, Counter({"X": 2}), Counter({"rag": 3})))
    # Assert
    assert request["proposed_themes"] == {"X": 2} and request["features"] == {"rag": 3}, request
    assert [theme["name"] for theme in request["themes"]] == ["Agents", "Databases"], request
