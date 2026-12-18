"""Поддержка эфемерных сообщений (Bot API 10.2+): нужна свежая версия aiogram (>=3.34)."""
from __future__ import annotations

from aiogram import types

SUPPORTED = hasattr(types, "EphemeralMessageParameters")


def params(user_id: int):
    """Параметры эфемерной отправки одному получателю."""
    return types.EphemeralMessageParameters(receiver_user_id=user_id)
