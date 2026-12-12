"""Telegram-бот на сервере: подтягивает data/ из публичного репозитория и показывает тренды.

Ничего не считает — только читает готовые отчёты. Запуск: python -m ghtrends.bot
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
from pathlib import Path

from telegram import LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes

from ghtrends.config import BotSettings
from ghtrends.datastore import DataStore
from ghtrends.digest import format_digest, format_theme, format_theme_list
from ghtrends.jsonutil import as_dict, as_str
from ghtrends.logs import setup_logging
from ghtrends.trends import TrendReport

log = logging.getLogger(__name__)

GIT_TIMEOUT_S = 120
FIRST_SYNC_DELAY_S = 10
SECONDS_IN_MINUTE = 60
STATE_LAST_SENT = "last_sent_week"
DATA_DIR = "data"
NO_LINK_PREVIEW = LinkPreviewOptions(is_disabled=True)
HELP_TEXT = (
    "/trends — дайджест последней недели\n"
    "/themes — все темы недели\n"
    "/theme <название> — тема подробно"
)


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


def read_last_sent(state_path: Path) -> str:
    try:
        return as_str(
            as_dict(json.loads(state_path.read_text(encoding="utf-8"))).get(STATE_LAST_SENT)
        )
    except (OSError, json.JSONDecodeError):
        return ""


def write_last_sent(state_path: Path, week: str) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({STATE_LAST_SENT: week}), encoding="utf-8")


def pending_digest(store: DataStore, state_path: Path) -> TrendReport | None:
    """Отчёт, который ещё не рассылали, или None."""
    report = store.latest_trends()
    if report is None or report.week <= read_last_sent(state_path):
        return None
    return report


class TrendsBot:
    def __init__(self, settings: BotSettings) -> None:
        self._settings = settings
        self._store = DataStore(settings.repo_dir / DATA_DIR)

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await self._reply(update, HELP_TEXT)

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

    async def sync(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        await asyncio.to_thread(git_pull, self._settings.repo_dir)
        report = pending_digest(self._store, self._settings.state_path)
        if report is None:
            return
        text = format_digest(report)
        for chat_id in sorted(self._settings.allowed_chats):
            try:
                await context.bot.send_message(
                    chat_id, text, parse_mode=ParseMode.HTML, link_preview_options=NO_LINK_PREVIEW
                )
            except TelegramError as exc:
                log.warning("дайджест не доставлен в чат %s: %s", chat_id, exc)
        write_last_sent(self._settings.state_path, report.week)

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
    app = Application.builder().token(settings.token).build()
    app.add_handler(CommandHandler("start", bot.start))
    app.add_handler(CommandHandler("help", bot.start))
    app.add_handler(CommandHandler("trends", bot.trends))
    app.add_handler(CommandHandler("themes", bot.themes))
    app.add_handler(CommandHandler("theme", bot.theme))
    if app.job_queue is None:
        raise RuntimeError("нужен python-telegram-bot[job-queue]")
    app.job_queue.run_repeating(
        bot.sync, interval=settings.sync_minutes * SECONDS_IN_MINUTE, first=FIRST_SYNC_DELAY_S
    )
    log.info("бот запущен, разрешённых чатов: %s", len(settings.allowed_chats))
    app.run_polling()


if __name__ == "__main__":
    main()
