"""Доступ по пропускам: известные пользователи, пропуска, настройки режима."""
from __future__ import annotations

import time
from dataclasses import dataclass

from sqlalchemy import delete, select

from database.engine import read_session, session
from database.models import AccessPass, BotSetting, KnownUser

SETTING_ENABLED = "access_enabled"
SETTING_MESSAGE = "access_message"
SETTING_GHOST = "access_ghost"       # "0" - отвечать в общий чат; по умолчанию призрачно


@dataclass(frozen=True)
class Member:
    """Строка списка участников: известный пользователь и/или пропуск по id."""
    user_id: int
    name: str
    username: str | None
    has_pass: bool
    known: bool       # False - пропуск выдан по id, бот этого человека ещё не видел
    last_seen: float = 0.0


async def get_setting(key: str) -> str | None:
    async with read_session() as s:
        return await s.scalar(select(BotSetting.value).where(BotSetting.key == key))


async def set_setting(key: str, value: str | None) -> None:
    """value=None - удалить (вернётся значение по умолчанию)."""
    async with session() as s:
        row = await s.get(BotSetting, key)
        if value is None:
            if row is not None:
                await s.delete(row)
        elif row is None:
            s.add(BotSetting(key=key, value=value))
        else:
            row.value = value


async def upsert_user(user_id: int, name: str, username: str | None, now: float | None = None) -> None:
    now = time.time() if now is None else now
    async with session() as s:
        row = await s.get(KnownUser, user_id)
        if row is None:
            s.add(KnownUser(user_id=user_id, name=name[:128], username=(username or None), first_seen=now, last_seen=now))
        else:
            row.name, row.username, row.last_seen = name[:128], (username or None), now


async def load_pass_ids() -> frozenset[int]:
    async with read_session() as s:
        return frozenset((await s.scalars(select(AccessPass.user_id))).all())


async def grant(user_ids: list[int], by: int | None, now: float | None = None) -> int:
    """Выдать пропуска. Возвращает, скольким выдан новый (уже имеющим - не трогаем)."""
    now = time.time() if now is None else now
    async with session() as s:
        have = set((await s.scalars(select(AccessPass.user_id).where(AccessPass.user_id.in_(user_ids)))).all())
        new = [u for u in dict.fromkeys(user_ids) if u not in have]
        s.add_all(AccessPass(user_id=u, granted_at=now, granted_by=by) for u in new)
    return len(new)


async def revoke(user_ids: list[int]) -> int:
    async with session() as s:
        result = await s.execute(delete(AccessPass).where(AccessPass.user_id.in_(user_ids)))
    return result.rowcount or 0


async def list_members(exclude: frozenset[int] = frozenset()) -> list[Member]:
    """Известные пользователи + те, у кого пропуск по id без записи в базе. Без `exclude` (админы)."""
    async with read_session() as s:
        users = (await s.scalars(select(KnownUser))).all()
        passes = set((await s.scalars(select(AccessPass.user_id))).all())
    members = [
        Member(u.user_id, u.name, u.username, u.user_id in passes, True, u.last_seen)
        for u in users if u.user_id not in exclude
    ]
    known = {u.user_id for u in users}
    members += [Member(uid, "", None, True, False) for uid in passes - known if uid not in exclude]
    return members
