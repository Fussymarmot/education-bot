"""Доступ к боту по пропускам: состояние режима (с кэшем), выдача/отзыв, разбор id, учёт пользователей."""
from __future__ import annotations

import html
import logging
import re
import time
from dataclasses import dataclass

from config import config
from database import access_queries as q

log = logging.getLogger(__name__)

DEFAULT_MESSAGE = (
    "Доступ к боту осуществляется по подписке — 25 рублей в месяц.\n"
    "Для людей, которые участвуют в благотворительности, подписка составляет 0 рублей."
)
MAX_MESSAGE_HTML = 1500     # с запасом под лимит Telegram
STATE_TTL = 30.0            # сек: на случай, если базу поменяли мимо бота
TOUCH_TTL = 900.0           # сек: как часто обновлять запись о пользователе


@dataclass(frozen=True)
class AccessState:
    enabled: bool
    passes: frozenset[int]
    message_html: str
    custom_message: bool
    ghost: bool = True


_state: AccessState | None = None
_loaded_at = 0.0
_seen: dict[int, tuple[float, str, str | None]] = {}


def invalidate() -> None:
    """Сбросить кэш: следующая проверка прочитает базу заново."""
    global _state
    _state = None
    _seen.clear()


async def get_state(*, force: bool = False) -> AccessState:
    global _state, _loaded_at
    now = time.monotonic()
    if _state is not None and not force and now - _loaded_at < STATE_TTL:
        return _state
    try:
        enabled = (await q.get_setting(q.SETTING_ENABLED)) == "1"
        message = await q.get_setting(q.SETTING_MESSAGE)
        passes = await q.load_pass_ids()
        ghost = (await q.get_setting(q.SETTING_GHOST)) != "0"
    except Exception:
        if _state is None:
            raise
        log.exception("Не удалось обновить состояние доступа, использую прежнее")
        return _state
    _state = AccessState(enabled, passes, message or DEFAULT_MESSAGE, bool(message), ghost)
    _loaded_at = now
    return _state


async def can_use(user_id: int | None) -> bool:
    """Админы - всегда; остальные - если режим выключен или есть пропуск."""
    if config.is_admin(user_id):
        return True
    state = await get_state()
    return not state.enabled or user_id in state.passes


async def set_enabled(value: bool) -> None:
    await q.set_setting(q.SETTING_ENABLED, "1" if value else "0")
    invalidate()


async def set_ghost(value: bool) -> None:
    await q.set_setting(q.SETTING_GHOST, "1" if value else "0")
    invalidate()


async def set_message(html: str | None) -> None:
    """html=None - вернуть текст по умолчанию."""
    await q.set_setting(q.SETTING_MESSAGE, html)
    invalidate()


async def grant(user_ids: list[int], by: int | None) -> int:
    added = await q.grant(user_ids, by)
    invalidate()
    return added


async def revoke(user_ids: list[int]) -> int:
    removed = await q.revoke(user_ids)
    invalidate()
    return removed


async def toggle_pass(user_id: int, by: int | None) -> bool:
    """Выдать пропуск, если его нет, иначе отозвать. Возвращает, есть ли пропуск теперь."""
    if user_id in (await get_state(force=True)).passes:
        await revoke([user_id])
        return False
    await grant([user_id], by)
    return True


async def touch_user(user) -> None:
    """Запомнить участника группы (не чаще раза в TOUCH_TTL, если имя не менялось)."""
    name = " ".join((user.full_name or "").split())
    now = time.monotonic()
    prev = _seen.get(user.id)
    if prev is not None and now - prev[0] < TOUCH_TTL and prev[1:] == (name, user.username):
        return
    await q.upsert_user(user.id, name, user.username)
    _seen[user.id] = (now, name, user.username)


MAX_USER_ID = 10 ** 13      # реальные id пока заметно меньше


def parse_ids(raw: str) -> tuple[list[int], list[str]]:
    """Числа из текста (через пробел, запятую, перенос) -> (id, нераспознанное)."""
    ids: list[int] = []
    bad: list[str] = []
    for token in re.split(r"[\s,;]+", raw.strip()):
        if not token:
            continue
        if token.isdigit() and 0 < int(token) < MAX_USER_ID:
            ids.append(int(token))
        else:
            bad.append(token)
    return list(dict.fromkeys(ids)), bad


MESSAGE_LIMIT = 3800        # с запасом под лимит Telegram (4096)


def _member_label(m) -> str:
    """Имя для публичного списка. Без @, чтобы список никого не «пинговал»."""
    if m.name:
        return html.escape(m.name)
    if m.username:
        return html.escape(m.username)
    return f"id {m.user_id}"


def format_subscribers(members: list, enabled: bool) -> list[str]:
    """Список держателей пропуска -> HTML-сообщения (по лимиту Telegram). Админы в `members` не передаются."""
    holders = sorted((m for m in members if m.has_pass), key=lambda m: (not m.known, _member_label(m).lower(), m.user_id))
    note = "" if enabled else \
        "ℹ️ Сейчас режим подписки выключен — бот доступен всем участникам чата.\n\n"
    if not holders:
        return [note + "Пока ни у кого нет подписки."]
    head = f"{note}<b>Доступ к боту по подписке есть у {len(holders)} чел.:</b>\n"
    lines = [f"{i}. {_member_label(m)}" for i, m in enumerate(holders, 1)]
    chunks: list[str] = []
    current = head
    for line in lines:
        if len(current) + len(line) + 1 > MESSAGE_LIMIT:
            chunks.append(current.rstrip("\n"))
            current = ""
        current += line + "\n"
    chunks.append(current.rstrip("\n"))
    return chunks


async def subscribers_messages() -> list[str]:
    state = await get_state(force=True)
    members = await q.list_members(config.admin_ids)
    return format_subscribers(members, state.enabled)
