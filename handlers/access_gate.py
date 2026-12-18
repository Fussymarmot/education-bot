"""Доступ к боту в рабочей группе по пропускам.

Внешний middleware корневого роутера: запоминает участников группы и, если режим включён,
не пускает к командам, кнопкам, ИИ и реакциям тех, у кого нет пропуска. Отказ - эфемерное сообщение
(Bot API 10.2+): видно только получателю, группу не засоряет. Если Telegram его не принял - обычный ответ,
который сам удаляется.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import CallbackQuery, EphemeralMessageParameters, Message

from config import config
from handlers.ai import is_direct
from utils import access

log = logging.getLogger(__name__)

NOTICE_COOLDOWN = 60.0      # сек между отказами одному человеку
FALLBACK_TTL = 60.0         # сек до удаления обычного (не эфемерного) отказа
ALERT_LIMIT = 200           # лимит текста всплывающего окна у callback.answer

_last_notice: dict[int, float] = {}
_tasks: set[asyncio.Task] = set()


def plain(text_html: str) -> str:
    """HTML -> простой текст (для запасных вариантов без разметки)."""
    return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", text_html)))


def _cooling_down(user_id: int) -> bool:
    now = time.monotonic()
    if now - _last_notice.get(user_id, -NOTICE_COOLDOWN) < NOTICE_COOLDOWN:
        return True
    _last_notice[user_id] = now
    if len(_last_notice) > 2000:      # не копим вечно
        for uid in [u for u, t in _last_notice.items() if now - t > NOTICE_COOLDOWN]:
            del _last_notice[uid]
    return False


async def send_ephemeral(bot: Bot, chat_id: int, user_id: int, text_html: str, thread_id: int | None = None) -> bool:
    """Эфемерное сообщение только для user_id. False - Telegram не принял (старый сервер, особый чат и т.п.)."""
    params = EphemeralMessageParameters(receiver_user_id=user_id)
    for text, mode in ((text_html, "HTML"), (plain(text_html), None)):
        try:
            await bot.send_message(chat_id, text, parse_mode=mode, message_thread_id=thread_id,
                                   ephemeral_message_parameters=params)
            return True
        except TelegramBadRequest as exc:
            log.info("Эфемерное сообщение не принято (%s)", exc)
        except TelegramAPIError as exc:
            log.warning("Эфемерное сообщение не отправлено: %s", exc)
            return False
    return False


async def _delete_later(message: Message) -> None:
    await asyncio.sleep(FALLBACK_TTL)
    try:
        await message.delete()
    except TelegramAPIError:
        pass


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def deny_message(message: Message, user_id: int, text_html: str) -> None:
    thread = message.message_thread_id if message.is_topic_message else None
    if await send_ephemeral(message.bot, message.chat.id, user_id, text_html, thread):
        return
    try:
        sent = await message.reply(text_html, parse_mode="HTML")
    except TelegramBadRequest:
        sent = await message.reply(plain(text_html), parse_mode=None)
    except TelegramAPIError as exc:
        log.warning("Не удалось сообщить об отсутствии доступа: %s", exc)
        return
    _spawn(_delete_later(sent))


async def deny_callback(callback: CallbackQuery, text_html: str) -> None:
    user_id = callback.from_user.id
    message = callback.message
    if _cooling_down(user_id):
        await callback.answer("Нужен пропуск к боту", show_alert=False)
        return
    thread = message.message_thread_id if isinstance(message, Message) and message.is_topic_message else None
    if message is not None and await send_ephemeral(callback.bot, message.chat.id, user_id, text_html, thread):
        await callback.answer()
        return
    short = plain(text_html)
    await callback.answer(short if len(short) <= ALERT_LIMIT else short[:ALERT_LIMIT - 1] + "…", show_alert=True)


def _addressed_to_us(text: str, username: str | None) -> bool:
    """/cmd или /cmd@наш_бот - к нам; /cmd@чужой_бот - нет."""
    command = text.split(maxsplit=1)[0]
    if "@" not in command:
        return True
    return bool(username) and command.split("@", 1)[1].lower() == username.lower()


class AccessMiddleware(BaseMiddleware):
    """Только события рабочей группы от живых людей; всё остальное проходит без изменений."""

    async def __call__(self, handler: Callable[[Any, dict[str, Any]], Awaitable[Any]], event: Any, data: dict[str, Any]) -> Any:
        is_callback = isinstance(event, CallbackQuery)
        chat = (event.message.chat if event.message is not None else None) if is_callback else event.chat
        user = event.from_user
        if (chat is None or not config.is_group(chat.id) or user is None or user.is_bot
                or (not is_callback and event.sender_chat is not None)):
            return await handler(event, data)

        try:
            await access.touch_user(user)
        except Exception:
            log.exception("Не удалось запомнить пользователя %s", user.id)

        if await access.can_use(user.id):
            return await handler(event, data)

        state = await access.get_state()
        if is_callback:
            await deny_callback(event, state.message_html)
            return None

        text = (event.text or event.caption or "").strip()
        me = await event.bot.me()
        if text.startswith("/"):
            wants_notice = _addressed_to_us(text, me.username)
        else:
            wants_notice = bool(text) and config.ai_enabled and is_direct(event, text, me.id, me.username)
        if wants_notice and not _cooling_down(user.id):
            await deny_message(event, user.id, state.message_html)
        return None     # ИИ, реакции и команды без пропуска не работают
