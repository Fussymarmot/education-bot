from aiogram import Router

from handlers import admin, ai, reactions, users
from handlers.access_gate import AccessMiddleware


def setup_routers() -> Router:
    """users - the work group, reactions - emoji reactions in the group, admin - administrator DMs. Everything else is ignored."""
    root = Router(name="root")
    gate = AccessMiddleware()  # доступ по пропускам: должен стоять до остальных роутеров
    root.message.outer_middleware(gate)
    root.callback_query.outer_middleware(gate)
    root.include_router(users.router)
    root.include_router(ai.router)  # не «съедает» сообщение (SkipHandler), реакции работают как раньше
    root.include_router(reactions.router)  # после users: команды не должны попадать сюда
    root.include_router(admin.router)
    return root
