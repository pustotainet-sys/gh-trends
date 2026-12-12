"""Telegram-бот на сервере: подтягивает data/ из публичного репозитория и показывает тренды.

Ничего не считает — только читает готовые отчёты. Запуск: python -m ghtrends.bot
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import subprocess
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ValidationError
from telegram import BotCommand, LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes

from ghtrends.config import BotSettings
from ghtrends.datastore import DataStore
from ghtrends.digest import format_day, format_digest, format_theme, format_theme_list
from ghtrends.logs import setup_logging
from ghtrends.trends import TrendReport

log = logging.getLogger(__name__)

GIT_TIMEOUT_S = 120
FIRST_SYNC_DELAY_S = 10
SECONDS_IN_MINUTE = 60
DATA_DIR = "data"
NO_LINK_PREVIEW = LinkPreviewOptions(is_disabled=True)
DATE_FORMAT = "%d.%m.%Y"
COMMANDS = (
    ("today", "сводка последнего ежедневного сбора"),
    ("trends", "дайджест последней недели"),
    ("themes", "все темы недели"),
    ("theme", "тема подробно: /theme <название>"),
    ("sync", "подтянуть свежие данные с GitHub"),
)
HELP_TEXT = "\n".join(f"/{name} — {description}" for name, description in COMMANDS)


class CommandRegistry(Protocol):
    async def set_my_commands(self, commands: Sequence[BotCommand]) -> bool: ...


class BotOwner(Protocol):
    @property
    def bot(self) -> CommandRegistry: ...


class DigestSender(Protocol):
    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        *,
        parse_mode: str | None = None,
        link_preview_options: LinkPreviewOptions | None = None,
    ) -> object: ...


def git_pull(repo_dir: Path) -> bool:
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo_dir), "pull", "--ff-only", "--quiet"],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("git pull не выполнен: %s", type(exc).__name__)
        return False
    if completed.returncode != 0:
        log.warning("git pull: код %s: %s", completed.returncode, completed.stderr.strip()[:200])
    return completed.returncode == 0


def git_head(repo_dir: Path) -> str:
    """Текущий коммит клона; пустая строка, если git недоступен."""
    try:
        completed = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return completed.stdout.strip() if completed.returncode == 0 else ""


def format_sync_status(
    pulled: bool, changed: bool, last_day: date | None, last_week: str | None
) -> str:
    if not pulled:
        headline = "⚠️ Не удалось подтянуть данные с GitHub, подробности в журнале сервера."
    elif changed:
        headline = "✅ Данные обновлены."
    else:
        headline = "✅ Новых данных нет, всё актуально."
    collected = last_day.strftime(DATE_FORMAT) if last_day else "ещё не было"
    return f"{headline}\nПоследний сбор: {collected}\nПоследний отчёт: {last_week or 'ещё не было'}"


class SentState(BaseModel):
    """Какой отчёт уже разослан: неделя и подпись содержимого."""

    week: str = ""
    signature: str = ""


def report_signature(report: TrendReport) -> str:
    return hashlib.sha256(report.model_dump_json().encode()).hexdigest()


def read_sent_state(state_path: Path) -> SentState:
    try:
        return SentState.model_validate_json(state_path.read_text(encoding="utf-8"))
    except (OSError, ValidationError):
        return SentState()


def write_sent_state(state_path: Path, report: TrendReport) -> None:
    state = SentState(week=report.week, signature=report_signature(report))
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(state.model_dump_json(), encoding="utf-8")


def pending_digest(store: DataStore, state_path: Path) -> TrendReport | None:
    """Отчёт, который ещё не рассылали: новая неделя или пересчитанная прежняя.

    Предварительный отчёт по текущей неделе потом пересчитывается целиком, и
    полную версию тоже нужно разослать, поэтому сравнивается и содержимое.
    """
    report = store.latest_trends()
    if report is None:
        return None
    sent = read_sent_state(state_path)
    if report.week < sent.week:
        return None
    if report.week == sent.week and report_signature(report) == sent.signature:
        return None
    return report


class TrendsBot:
    def __init__(self, settings: BotSettings) -> None:
        self._settings = settings
        self._store = DataStore(settings.repo_dir / DATA_DIR)
        # плановая синхронизация и /sync не должны запускать git pull одновременно
        self._sync_lock = asyncio.Lock()

    async def register_commands(self, app: BotOwner) -> None:
        await app.bot.set_my_commands(
            [BotCommand(name, description) for name, description in COMMANDS]
        )

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await self._reply(update, HELP_TEXT)

    async def today(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._allowed(update):
            return
        day = self._store.latest_collection_day()
        if day is None:
            await self._reply(update, "Сборов пока не было.")
            return
        text = format_day(day, self._store.records_on(day), self._store.load_taxonomy())
        await self._reply(update, text)

    async def trends(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._allowed(update):
            return
        report = self._store.latest_trends()
        await self._reply(update, format_digest(report) if report else "Отчётов пока нет.")

    async def themes(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._allowed(update):
            return
        report = self._store.latest_trends()
        await self._reply(update, format_theme_list(report) if report else "Отчётов пока нет.")

    async def theme(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._allowed(update):
            return
        query = " ".join(context.args or [])
        report = self._store.latest_trends()
        if not query or report is None:
            await self._reply(update, "Использование: /theme <часть названия>")
            return
        text = format_theme(report, query)
        await self._reply(update, text or "Такой темы на этой неделе нет. Список: /themes")

    async def sync_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._allowed(update):
            return
        await self._reply(update, "Подтягиваю данные с GitHub…")
        pulled, changed = await self.sync_data(context.bot)
        weeks = self._store.trend_weeks()
        status = format_sync_status(
            pulled, changed, self._store.latest_collection_day(), weeks[-1] if weeks else None
        )
        await self._reply(update, status)

    async def scheduled_sync(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self.sync_data(context.bot)

    async def sync_data(self, sender: DigestSender) -> tuple[bool, bool]:
        """git pull и рассылка нового отчёта. Возвращает (pull прошёл, данные изменились)."""
        async with self._sync_lock:
            before = await asyncio.to_thread(git_head, self._settings.repo_dir)
            pulled = await asyncio.to_thread(git_pull, self._settings.repo_dir)
            after = await asyncio.to_thread(git_head, self._settings.repo_dir)
            await self._send_pending(sender)
        return pulled, before != after

    async def _send_pending(self, sender: DigestSender) -> None:
        report = pending_digest(self._store, self._settings.state_path)
        if report is None:
            return
        text = format_digest(report)
        for chat_id in sorted(self._settings.allowed_chats):
            try:
                await sender.send_message(
                    chat_id, text, parse_mode=ParseMode.HTML, link_preview_options=NO_LINK_PREVIEW
                )
            except TelegramError as exc:
                log.warning("дайджест не доставлен в чат %s: %s", chat_id, exc)
        write_sent_state(self._settings.state_path, report)

    async def _allowed(self, update: Update) -> bool:
        chat = update.effective_chat
        if chat is None:
            return False
        if chat.id in self._settings.allowed_chats:
            return True
        if update.effective_message is not None:
            await update.effective_message.reply_text(
                f"Нет доступа. Ваш chat_id: {chat.id} — его нужно добавить на сервере."
            )
        return False

    async def _reply(self, update: Update, text: str) -> None:
        if update.effective_message is not None:
            await update.effective_message.reply_text(
                text, parse_mode=ParseMode.HTML, link_preview_options=NO_LINK_PREVIEW
            )


def main() -> None:
    setup_logging()
    settings = BotSettings.from_env()
    bot = TrendsBot(settings)
    app = Application.builder().token(settings.token).post_init(bot.register_commands).build()
    app.add_handler(CommandHandler("start", bot.start))
    app.add_handler(CommandHandler("help", bot.start))
    app.add_handler(CommandHandler("today", bot.today))
    app.add_handler(CommandHandler("trends", bot.trends))
    app.add_handler(CommandHandler("themes", bot.themes))
    app.add_handler(CommandHandler("theme", bot.theme))
    app.add_handler(CommandHandler("sync", bot.sync_command))
    if app.job_queue is None:
        raise RuntimeError("нужен python-telegram-bot[job-queue]")
    app.job_queue.run_repeating(
        bot.scheduled_sync,
        interval=settings.sync_minutes * SECONDS_IN_MINUTE,
        first=FIRST_SYNC_DELAY_S,
    )
    log.info("бот запущен, разрешённых чатов: %s", len(settings.allowed_chats))
    app.run_polling()


if __name__ == "__main__":
    main()
