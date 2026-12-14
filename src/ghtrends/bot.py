"""Telegram-бот на сервере: подтягивает data/ из публичного репозитория и показывает тренды.

Ничего не считает — только читает готовые отчёты. Запуск: python -m ghtrends.bot
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import subprocess
from collections.abc import Iterable, Sequence
from datetime import date
from html import escape
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ValidationError
from telegram import BotCommand, LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes

from ghtrends.agents.store import AGENTS_DIR, AgentRelease, AgentStore
from ghtrends.agents.trends import AgentWeekly
from ghtrends.config import BotSettings
from ghtrends.datastore import DataStore
from ghtrends.digest import (
    format_agent,
    format_agent_list,
    format_agents_weekly,
    format_day,
    format_digest,
    format_release,
    format_release_list,
    format_theme,
    format_theme_list,
)
from ghtrends.logs import setup_logging
from ghtrends.trends import TrendReport

log = logging.getLogger(__name__)

GIT_TIMEOUT_S = 120
FIRST_SYNC_DELAY_S = 10
SECONDS_IN_MINUTE = 60
DATA_DIR = "data"
NO_LINK_PREVIEW = LinkPreviewOptions(is_disabled=True)
DATE_FORMAT = "%d.%m.%Y"
MAX_RELEASE_MESSAGES = 10
AGENT_HALVES = 2  # /agent показывает последнюю неделю: две полунедели
COMMANDS = (
    ("today", "сводка последнего ежедневного сбора"),
    ("trends", "дайджест последней недели"),
    ("themes", "все темы недели"),
    ("theme", "тема подробно: /theme <название>"),
    ("agents", "агентные системы: обзор недели"),
    ("agent", "агентная система подробно: /agent <имя>"),
    ("releases", "последние релизы агентных систем"),
    ("sync", "подтянуть свежие данные с GitHub"),
)
# справка уходит с разметкой HTML: `<название>` без экранирования Telegram отвергает
HELP_TEXT = "\n".join(f"/{name} — {escape(description)}" for name, description in COMMANDS)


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


def report_signature(report: TrendReport | AgentWeekly) -> str:
    return hashlib.sha256(report.model_dump_json().encode()).hexdigest()


def read_sent_state(state_path: Path) -> SentState:
    try:
        return SentState.model_validate_json(state_path.read_text(encoding="utf-8"))
    except (OSError, ValidationError):
        return SentState()


def write_sent_state(state_path: Path, report: TrendReport | AgentWeekly) -> None:
    state = SentState(week=report.week, signature=report_signature(report))
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(state.model_dump_json(), encoding="utf-8")


def pending_digest(store: DataStore, state_path: Path) -> TrendReport | None:
    """Отчёт, который ещё не рассылали: новая неделя или пересчитанная прежняя.

    Предварительный отчёт по текущей неделе потом пересчитывается целиком, и
    полную версию тоже нужно разослать, поэтому сравнивается и содержимое.
    """
    report = store.latest_trends()
    return report if report is not None and _unsent(report, state_path) else None


def pending_agents_weekly(store: AgentStore, state_path: Path) -> AgentWeekly | None:
    """Обзор агентных систем, который ещё не рассылали; правила те же, что у дайджеста."""
    weekly = store.latest_weekly()
    return weekly if weekly is not None and _unsent(weekly, state_path) else None


def find_repo(repos: Sequence[str], query: str) -> str | None:
    """Проект по запросу из /agent: полное имя, имя без владельца или часть имени."""
    wanted = query.strip().casefold()
    if not wanted:
        return None
    for matches in (
        lambda repo: repo.casefold() == wanted,
        lambda repo: repo.casefold().rsplit("/", 1)[-1] == wanted,
        lambda repo: wanted in repo.casefold(),
    ):
        found = next((repo for repo in repos if matches(repo)), None)
        if found is not None:
            return found
    return None


def _unsent(report: TrendReport | AgentWeekly, state_path: Path) -> bool:
    sent = read_sent_state(state_path)
    if report.week < sent.week:
        return False
    return not (report.week == sent.week and report_signature(report) == sent.signature)


class ReleaseState(BaseModel):
    """Ключи `repo@tag` релизов, которые бот уже объявил."""

    sent: list[str]


def read_release_state(state_path: Path) -> set[str] | None:
    """Объявленные релизы; None, если состояния ещё нет или оно испорчено."""
    try:
        state = ReleaseState.model_validate_json(state_path.read_text(encoding="utf-8"))
    except (OSError, ValidationError):
        return None
    return set(state.sent)


def write_release_state(state_path: Path, keys: Iterable[str]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(ReleaseState(sent=sorted(keys)).model_dump_json(), encoding="utf-8")


def pending_releases(store: AgentStore, state_path: Path) -> list[AgentRelease]:
    """Релизы, которые ещё не объявлены.

    Без состояния (первый запуск бота) все записанные релизы считаются объявленными:
    иначе бот разослал бы всю историю разом.
    """
    releases = store.releases()
    sent = read_release_state(state_path)
    if sent is None:
        write_release_state(state_path, (release.key for release in releases))
        return []
    return [release for release in releases if release.key not in sent]


class TrendsBot:
    def __init__(self, settings: BotSettings) -> None:
        self._settings = settings
        self._store = DataStore(settings.repo_dir / DATA_DIR)
        self._agents = AgentStore(settings.repo_dir / DATA_DIR / AGENTS_DIR)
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

    async def agents(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._allowed(update):
            return
        weekly = self._agents.latest_weekly()
        await self._reply(
            update, format_agents_weekly(weekly) if weekly else "Обзоров агентных систем пока нет."
        )

    async def agent(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not await self._allowed(update):
            return
        repos = [watched.repo for watched in self._agents.load_watchlist().repos]
        repo = find_repo(repos, " ".join(context.args or []))
        if repo is None:
            await self._reply(update, format_agent_list(repos))
            return
        await self._reply(update, format_agent(self._agents.latest_reports(repo, AGENT_HALVES)))

    async def releases(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if await self._allowed(update):
            await self._reply(update, format_release_list(self._agents.releases()))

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
        """git pull, рассылка отчёта и релизов. Возвращает (pull прошёл, данные изменились)."""
        async with self._sync_lock:
            before = await asyncio.to_thread(git_head, self._settings.repo_dir)
            pulled = await asyncio.to_thread(git_pull, self._settings.repo_dir)
            after = await asyncio.to_thread(git_head, self._settings.repo_dir)
            await self._send_pending(sender)
            await self._send_agents_weekly(sender)
            await self._send_releases(sender)
        return pulled, before != after

    async def _send_pending(self, sender: DigestSender) -> None:
        report = pending_digest(self._store, self._settings.state_path)
        if report is None:
            return
        await self._broadcast(sender, format_digest(report))
        write_sent_state(self._settings.state_path, report)

    async def _send_agents_weekly(self, sender: DigestSender) -> None:
        state_path = self._settings.agents_state_path
        weekly = pending_agents_weekly(self._agents, state_path)
        if weekly is None:
            return
        await self._broadcast(sender, format_agents_weekly(weekly))
        write_sent_state(state_path, weekly)

    async def _send_releases(self, sender: DigestSender) -> None:
        state_path = self._settings.releases_state_path
        pending = pending_releases(self._agents, state_path)
        if not pending:
            return
        for release in pending[:MAX_RELEASE_MESSAGES]:
            await self._broadcast(sender, format_release(release))
        skipped = len(pending) - MAX_RELEASE_MESSAGES
        if skipped > 0:
            await self._broadcast(sender, f"…и ещё релизов: {skipped}. Список: /releases")
        sent = read_release_state(state_path) or set()
        write_release_state(state_path, sent | {release.key for release in pending})

    async def _broadcast(self, sender: DigestSender, text: str) -> None:
        for chat_id in sorted(self._settings.allowed_chats):
            try:
                await sender.send_message(
                    chat_id, text, parse_mode=ParseMode.HTML, link_preview_options=NO_LINK_PREVIEW
                )
            except TelegramError as exc:
                log.warning("сообщение не доставлено в чат %s: %s", chat_id, exc)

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
    app.add_handler(CommandHandler("agents", bot.agents))
    app.add_handler(CommandHandler("agent", bot.agent))
    app.add_handler(CommandHandler("releases", bot.releases))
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
