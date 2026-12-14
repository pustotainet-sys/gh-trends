"""Настройки из окружения. Секреты приходят только через env и в репозитории не хранятся."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict

ROOT = Path(__file__).resolve().parents[2]

DEFAULT_GEMINI_MODELS = ("gemini-3.5-flash", "gemini-3.1-flash-lite", "gemini-2.5-flash-lite")
DEFAULT_OPENROUTER_MODELS = (
    "nvidia/nemotron-3-nano-30b-a3b:free",
    "poolside/laguna-xs-2.1:free",
)
# агентам только сильная модель: разбор недели openclaw на lite-модели теряет смысл,
# лучше отложить до следующего дня
DEFAULT_AGENTS_GEMINI_MODELS = ("gemini-3.5-flash",)
DEFAULT_MIN_STARS = 10
DEFAULT_WINDOW_DAYS = 7
DEFAULT_MAX_NEW_PER_RUN = 500
DEFAULT_BATCH_SIZE = 20  # меньше запросов: суточная квота сильной модели около 20
DEFAULT_README_CHARS = 3000
DEFAULT_SYNC_MINUTES = 60
RELEASES_STATE_FILE = "releases.json"
AGENTS_STATE_FILE = "agents.json"


class Settings(BaseModel):
    """Настройки сбора и недельного пересчёта."""

    model_config = ConfigDict(frozen=True)

    github_token: str
    gemini_api_key: str
    openrouter_api_key: str
    gemini_models: tuple[str, ...]
    openrouter_models: tuple[str, ...]
    agents_gemini_api_key: str
    agents_gemini_models: tuple[str, ...]
    min_stars: int
    window_days: int
    max_new_per_run: int
    batch_size: int
    readme_chars: int
    data_dir: Path
    prompts_dir: Path

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        source = os.environ if env is None else env
        return cls(
            github_token=source.get("GITHUB_TOKEN", "").strip(),
            gemini_api_key=source.get("GEMINI_API_KEY", "").strip(),
            openrouter_api_key=source.get("OPENROUTER_API_KEY", "").strip(),
            gemini_models=_names(source.get("GEMINI_MODELS", ""), DEFAULT_GEMINI_MODELS),
            openrouter_models=_names(
                source.get("OPENROUTER_MODELS", ""), DEFAULT_OPENROUTER_MODELS
            ),
            agents_gemini_api_key=source.get("GEMINI_API_KEY_AGENTS", "").strip(),
            agents_gemini_models=_names(
                source.get("AGENTS_GEMINI_MODELS", ""), DEFAULT_AGENTS_GEMINI_MODELS
            ),
            min_stars=_positive(source, "GH_TRENDS_MIN_STARS", DEFAULT_MIN_STARS),
            window_days=_positive(source, "GH_TRENDS_WINDOW_DAYS", DEFAULT_WINDOW_DAYS),
            max_new_per_run=_positive(source, "GH_TRENDS_MAX_NEW_PER_RUN", DEFAULT_MAX_NEW_PER_RUN),
            batch_size=_positive(source, "GH_TRENDS_BATCH_SIZE", DEFAULT_BATCH_SIZE),
            readme_chars=_positive(source, "GH_TRENDS_README_CHARS", DEFAULT_README_CHARS),
            data_dir=Path(source.get("GH_TRENDS_DATA_DIR", "") or ROOT / "data"),
            prompts_dir=ROOT / "prompts",
        )


class BotSettings(BaseModel):
    """Настройки Telegram-бота на сервере."""

    model_config = ConfigDict(frozen=True)

    token: str
    allowed_chats: frozenset[int]
    repo_dir: Path
    state_path: Path
    sync_minutes: int

    @property
    def releases_state_path(self) -> Path:
        """Какие релизы агентных систем уже объявлены: рядом с состоянием дайджеста."""
        return self.state_path.with_name(RELEASES_STATE_FILE)

    @property
    def agents_state_path(self) -> Path:
        """Какой обзор агентных систем уже разослан: рядом с состоянием дайджеста."""
        return self.state_path.with_name(AGENTS_STATE_FILE)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> BotSettings:
        source = os.environ if env is None else env
        token = source.get("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            raise ValueError("TELEGRAM_BOT_TOKEN не задан")
        repo_dir = Path(source.get("GH_TRENDS_REPO_DIR", "") or ROOT)
        return cls(
            token=token,
            allowed_chats=_chat_ids(source.get("TELEGRAM_ALLOWED_CHATS", "")),
            repo_dir=repo_dir,
            state_path=Path(
                source.get("GH_TRENDS_STATE_PATH", "") or repo_dir / ".state" / "bot.json"
            ),
            sync_minutes=_positive(source, "GH_TRENDS_SYNC_MINUTES", DEFAULT_SYNC_MINUTES),
        )


def _names(raw: str, default: tuple[str, ...]) -> tuple[str, ...]:
    names = tuple(part.strip() for part in raw.split(",") if part.strip())
    return names or default


def _positive(source: Mapping[str, str], key: str, default: int) -> int:
    raw = source.get(key, "").strip()
    if not raw:
        return default
    parsed = int(raw)
    if parsed <= 0:
        raise ValueError(f"{key} должен быть больше нуля")
    return parsed


def _chat_ids(raw: str) -> frozenset[int]:
    return frozenset(int(part) for part in raw.replace(" ", "").split(",") if part)
