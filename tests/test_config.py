from __future__ import annotations

from pathlib import Path

import pytest

from ghtrends.config import DEFAULT_GEMINI_MODELS, BotSettings, Settings
from ghtrends.jsonutil import parse_json_array, parse_json_object


def test_settings_defaults() -> None:
    # Arrange / Act
    settings = Settings.from_env({})
    # Assert
    assert settings.gemini_models == DEFAULT_GEMINI_MODELS, settings.gemini_models
    assert (settings.min_stars, settings.window_days) == (10, 7), settings
    assert settings.data_dir.name == "data", settings.data_dir


@pytest.mark.parametrize(
    ("env", "field", "expected"),
    [
        ({"GEMINI_MODELS": " a , ,b "}, "gemini_models", ("a", "b")),
        ({"GH_TRENDS_MIN_STARS": "25"}, "min_stars", 25),
        ({"GEMINI_API_KEY": "  k  "}, "gemini_api_key", "k"),
        ({"GH_TRENDS_DATA_DIR": "/x/data"}, "data_dir", Path("/x/data")),
        ({"GEMINI_API_KEY_AGENTS": " a "}, "agents_gemini_api_key", "a"),
        ({}, "agents_gemini_models", ("gemini-3.5-flash",)),
        ({"AGENTS_GEMINI_MODELS": "x, y"}, "agents_gemini_models", ("x", "y")),
    ],
    ids=[
        "model-list",
        "int",
        "trimmed-key",
        "data-dir",
        "agents-key",
        "agents-default",
        "agents-models",
    ],
)
def test_settings_from_env(env: dict[str, str], field: str, expected: object) -> None:
    # Arrange — env из параметров
    # Act
    settings = Settings.from_env(env)
    # Assert
    assert getattr(settings, field) == expected, f"{field}={getattr(settings, field)}"


@pytest.mark.parametrize(
    "env",
    [{"GH_TRENDS_MIN_STARS": "0"}, {"GH_TRENDS_BATCH_SIZE": "abc"}],
    ids=["zero", "not-int"],
)
def test_settings_rejects_bad_numbers(env: dict[str, str]) -> None:
    # Arrange — env из параметров
    # Act / Assert
    with pytest.raises(ValueError):
        Settings.from_env(env)


def test_bot_settings() -> None:
    # Arrange
    env = {
        "TELEGRAM_BOT_TOKEN": "t",
        "TELEGRAM_ALLOWED_CHATS": "1, -200,,3",
        "GH_TRENDS_REPO_DIR": "/srv/app",
    }
    # Act
    settings = BotSettings.from_env(env)
    # Assert
    assert settings.allowed_chats == frozenset({1, -200, 3}), settings.allowed_chats
    assert settings.state_path == Path("/srv/app/.state/bot.json"), settings.state_path


def test_bot_settings_requires_token() -> None:
    # Arrange / Act / Assert
    with pytest.raises(ValueError):
        BotSettings.from_env({})


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"a": 1}', {"a": 1}),
        ('```json\n{"a": 1}\n```', {"a": 1}),
        ('Sure! {"a": 1} hope it helps', {"a": 1}),
        ("[1, 2]", None),
        ("no json", None),
        ("", None),
    ],
    ids=["plain", "fenced", "surrounded", "array", "text", "empty"],
)
def test_parse_json_object(text: str, expected: dict[str, object] | None) -> None:
    # Arrange — text из параметров
    # Act
    parsed = parse_json_object(text)
    # Assert
    assert parsed == expected, f"получили {parsed}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('[{"repo": "a/b"}]', [{"repo": "a/b"}]),
        ("```json\n[1, 2]\n```", [1, 2]),
        ('Вот ответ:\n[{"x": [1]}]\nготово', [{"x": [1]}]),
        ("[]", []),
        ('{"repos": []}', None),
        ("not json", None),
        ("[1, 2", None),
        ('{"repos": [{"repo": "a/b"}]}', None),
        ('ответ {"a": 1} и [1]', None),
    ],
    ids=[
        "array",
        "fenced",
        "surrounded",
        "empty",
        "object",
        "text",
        "broken",
        "object-with-inner-array",
        "object-first",
    ],
)
def test_parse_json_array(text: str, expected: list[object] | None) -> None:
    # Arrange — текст ответа из параметров
    # Act
    parsed = parse_json_array(text)
    # Assert
    assert parsed == expected, f"получили {parsed}"
