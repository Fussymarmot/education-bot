"""Призрачные (эфемерные, Bot API 10.2+) ответы: бот отвечает не в общий чат, а каждому, у кого есть пропуск.

Один эфемерный запрос уходит ровно одному получателю, поэтому ответ рассылается по одному на каждого
держателя пропуска (и админов). Кнопок у таких ответов нет: переключатель недели и «Обновить» работают
только на обычных сообщениях. Тот, кого нет в группе или кто закрыл бота, молча пропускается.
"""
from __future__ import annotations

import asyncio
import html
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.types import EphemeralMessageParameters, InlineKeyboardMarkup, Message

from config import config
from utils import access
from utils.common.messaging import answer_replacements_view, answer_view

log = logging.getLogger(__name__)

PARALLEL = 5        # одновременных запросов: укладываемся в лимиты Telegram
NOTICE_TTL = 60.0   # сек до удаления служебного сообщения об ошибке
_tasks: set[asyncio.Task] = set()


async def active() -> bool:
    """Режим по пропускам включён и ответы призрачные."""
    state = await access.get_state()
    return state.enabled and state.ghost


async def recipients() -> list[int]:
    state = await access.get_state()
    return sorted(state.passes | config.admin_ids)


async def _send_one(bot: Bot, chat_id: int, user_id: int, rich, chunks: tuple[str, ...], thread_id: int | None) -> bool:
    params = EphemeralMessageParameters(receiver_user_id=user_id)
    for attempt in range(2):
        try:
            if rich is not None:
                try:
                    await bot.send_rich_message(chat_id, rich, message_thread_id=thread_id, ephemeral_message_parameters=params)
                    return True
                except TelegramBadRequest as exc:
                    log.debug("Rich ephemeral не принят (%s), шлю HTML", exc)
            for chunk in chunks:
                await bot.send_message(chat_id, chunk, parse_mode="HTML", disable_web_page_preview=True,
                                       message_thread_id=thread_id, ephemeral_message_parameters=params)
            return bool(chunks)
        except TelegramRetryAfter as exc:
            await asyncio.sleep(exc.retry_after + 1)
        except TelegramAPIError as exc:
            log.debug("Призрачное сообщение для %s не доставлено: %s", user_id, exc)
            return False
    return False


async def broadcast(bot: Bot, chat_id: int, rich, chunks: tuple[str, ...], thread_id: int | None = None) -> int:
    """Разослать ответ всем держателям пропуска. Возвращает, скольким доставлено."""
    gate = asyncio.Semaphore(PARALLEL)

    async def one(uid: int) -> bool:
        async with gate:
            return await _send_one(bot, chat_id, uid, rich, chunks, thread_id)

    results = await asyncio.gather(*(one(u) for u in await recipients()))
    return sum(results)


async def _tell_failure(message: Message) -> None:
    try:
        sent = await message.reply("Не удалось отправить ответ призрачным сообщением. Попробуйте позже.")
    except TelegramAPIError:
        return

    async def later() -> None:
        await asyncio.sleep(NOTICE_TTL)
        try:
            await sent.delete()
        except TelegramAPIError:
            pass

    task = asyncio.create_task(later())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _ghost(message: Message, rich, chunks: tuple[str, ...]) -> None:
    thread = message.message_thread_id if message.is_topic_message else None
    if await broadcast(message.bot, message.chat.id, rich, chunks, thread) == 0:
        log.warning("Призрачный ответ никому не доставлен (эфемерные сообщения недоступны?)")
        await _tell_failure(message)


async def deliver_view(message: Message, view, markup: InlineKeyboardMarkup | None = None) -> None:
    """Расписание (View из schedule_render): обычным ответом или призрачным всем с пропуском."""
    if await active():
        await _ghost(message, view.rich, (view.html,))
    else:
        await answer_view(message, view, markup)


async def deliver_replacements(message: Message, view, markup: InlineKeyboardMarkup | None) -> None:
    if await active():
        await _ghost(message, view.rich, tuple(view.html))
    else:
        await answer_replacements_view(message, view, markup)


async def deliver_text(message: Message, text: str, *, is_html: bool = False) -> None:
    if await active():
        await _ghost(message, None, (text if is_html else html.escape(text),))
    elif is_html:
        await message.answer(text, parse_mode="HTML", disable_web_page_preview=True)
    else:
        await message.answer(text)
