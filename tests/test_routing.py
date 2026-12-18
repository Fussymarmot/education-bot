"""Who gets an answer from the bot and where: aiogram dispatcher + a fake Telegram session (no network)."""
import asyncio
from datetime import datetime

import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import TelegramMethod
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from database import close_db, init_db, queries
from handlers import setup_routers
from keyboards.callbacks import AccCb, EdCb

ADMIN, USER, GROUP = 111, 222, -1001


class FakeSession(BaseSession):
    """Records outgoing requests instead of calling Telegram."""

    def __init__(self):
        super().__init__()
        self.calls: list[tuple[str, dict]] = []
        self.fail_ephemeral = False     # имитация Telegram, который не принимает эфемерные сообщения

    async def close(self):
        pass

    async def stream_content(self, *a, **kw):  # pragma: no cover
        raise NotImplementedError

    async def make_request(self, bot, method: TelegramMethod, timeout=None):
        data = method.model_dump(exclude_none=True)
        self.calls.append((method.__api_method__, data))
        if self.fail_ephemeral and "ephemeral_message_parameters" in data:
            from aiogram.exceptions import TelegramBadRequest
            raise TelegramBadRequest(method=method, message="Bad Request: ephemeral messages are not supported")
        if method.__api_method__ == "getMe":
            return User(id=1, is_bot=True, first_name="bot", username="edu_test_bot")
        returns = getattr(method, "__returns__", None)
        if returns is Message or "Message" in str(returns):
            chat = Chat(id=data.get("chat_id", 0), type="private")
            return Message(message_id=len(self.calls), date=datetime.now(), chat=chat)
        return True


def _message(chat_id: int, user_id: int, text: str, chat_type: str) -> Update:
    entities = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}] if text.startswith("/") else None
    return Update.model_validate({
        "update_id": 1,
        "message": {
            "message_id": 10, "date": int(datetime.now().timestamp()),
            "chat": {"id": chat_id, "type": chat_type},
            "from": {"id": user_id, "is_bot": False, "first_name": "T"},
            "text": text, **({"entities": entities} if entities else {}),
        },
    })


def _callback(chat_id: int, user_id: int, data: str, chat_type: str) -> Update:
    return Update.model_validate({
        "update_id": 2,
        "callback_query": {
            "id": "1", "chat_instance": "x", "data": data,
            "from": {"id": user_id, "is_bot": False, "first_name": "T"},
            "message": {"message_id": 10, "date": int(datetime.now().timestamp()),
                        "chat": {"id": chat_id, "type": chat_type, "first_name": "T"},
                        "from": {"id": 1, "is_bot": True, "first_name": "bot"}, "text": "панель"},
        },
    })


@pytest.fixture(scope="module")
def env():   # routers are bound to the dispatcher once, so it is one per module
    async def build():
        await init_db()
        session = FakeSession()
        bot = Bot("123456:TEST", session=session)
        dp = Dispatcher(storage=MemoryStorage())
        dp.include_router(setup_routers())
        return bot, dp, session

    loop = asyncio.new_event_loop()
    bot, dp, session = loop.run_until_complete(build())

    def feed(update: Update):
        session.calls.clear()
        loop.run_until_complete(dp.feed_update(bot, update))
        return [name for name, _ in session.calls]

    feed.session = session
    feed.run = loop.run_until_complete
    yield feed
    loop.run_until_complete(close_db())
    loop.close()


def test_admin_start_opens_editor(env):
    assert env(_message(ADMIN, ADMIN, "/start", "private")) == ["sendMessage"]
    text = env.session.calls[0][1]["text"]
    assert "Редактор расписания" in text and "Замены в группе" in text


def test_non_admin_private_gets_no_answer(env):
    for text in ("/start", "/bells", "/schedule", "/replacements", "/schedule_edit", "привет"):
        assert env(_message(USER, USER, text, "private")) == [], text


def test_editing_commands_are_gone_for_admin(env):
    for text in ("/schedule_edit", "/replacements_sub ИС-21", "/replacements_unsub"):
        assert env(_message(ADMIN, ADMIN, text, "private")) == [], text


def test_admin_in_private_does_not_get_public_commands(env):
    assert env(_message(ADMIN, ADMIN, "/bells", "private")) == []


def test_non_admin_cannot_press_editor_buttons(env):
    assert env(_callback(USER, USER, EdCb(action="menu").pack(), "private")) == []


def test_group_commands_work_for_everyone(env):
    assert env(_message(GROUP, USER, "/bells", "supergroup"))
    for command in ("/today", "/week", "/schedule"):
        assert env(_message(GROUP, USER, command, "supergroup")), command
    assert env(_message(GROUP, USER, "/help", "supergroup")) == ["sendMessage"]


def test_editor_is_not_reachable_from_group(env):
    assert env(_message(GROUP, ADMIN, "/start", "supergroup")) == []
    assert env(_callback(GROUP, ADMIN, EdCb(action="menu").pack(), "supergroup")) == []
    assert env(_callback(GROUP, ADMIN, EdCb(action="repl").pack(), "supergroup")) == []


def test_other_groups_are_ignored(env):
    for text in ("/bells", "/today", "/week", "/schedule", "/replacements", "/help", "/start"):
        assert env(_message(-999, ADMIN, text, "supergroup")) == [], text
    assert env(_callback(-999, USER, "sch:p:upper", "supergroup")) == []


def test_replacements_command_shows_all_groups(env, monkeypatch):
    """On command - replacements of all groups, even if the admin chose a group for automatic notifications."""
    from handlers import users
    seen = []

    async def fake_build(group, *, force=False):
        seen.append(group)
        raise RuntimeError("no network")   # the handler then answers with an error message

    monkeypatch.setattr(users.repl, "build", fake_build)
    env.run(queries.set_replacements_group("ИС-21"))
    env(_message(GROUP, USER, "/replacements", "supergroup"))
    assert seen == [None]


def test_admin_sets_and_clears_replacements_group(env):
    env.run(queries.set_replacements_group(None))
    assert env(_callback(ADMIN, ADMIN, EdCb(action="redit").pack(), "private")) == ["answerCallbackQuery", "editMessageText"]
    env(_message(ADMIN, ADMIN, "  ИС-21 ", "private"))
    assert env.run(queries.get_replacements_group()) == "ИС-21"
    env(_callback(ADMIN, ADMIN, EdCb(action="rclear").pack(), "private"))
    assert env.run(queries.get_replacements_group()) is None


def test_too_long_group_name_is_rejected(env):
    env.run(queries.set_replacements_group("ПО-11"))
    env(_callback(ADMIN, ADMIN, EdCb(action="redit").pack(), "private"))
    env(_message(ADMIN, ADMIN, "х" * 40, "private"))
    assert env.run(queries.get_replacements_group()) == "ПО-11"   # unchanged


def test_group_name_from_non_admin_is_ignored(env):
    env.run(queries.set_replacements_group("ПО-11"))
    env(_message(USER, USER, "ИС-21", "private"))
    assert env.run(queries.get_replacements_group()) == "ПО-11"


def test_every_editor_button_is_handled(env):
    from database.access_queries import Member as _Member
    from keyboards import admin as kbs

    markups = [
        kbs.menu_kb(), kbs.bells_menu_kb({0, 5}), kbs.days_kb({d: d for d in range(7)}),
        kbs.settings_kb(1), kbs.repl_kb(True), kbs.repl_kb(False), kbs.repl_prompt_kb(),
        *[kbs.bscope_kb(d, 3, 4) for d in range(-1, 7)],
        *[kbs.bshift_kb(d, s, h) for d in range(-1, 7) for s in (1, 2) for h in (True, False)],
        *[kbs.bells_prompt_kb(d, 1) for d in (-1, 6)],
        *[kbs.bclear_confirm_kb(d, s) for d in (-1, 3) for s in (1, 2)],
        *[kbs.day_kb(d, h) for d in range(7) for h in (True, False)],
        *[kbs.day_prompt_kb(d) for d in range(7)], *[kbs.dclear_confirm_kb(d) for d in range(7)],
        kbs.access_kb(True, True), kbs.access_kb(False, False), kbs.access_prompt_kb(),
        kbs.members_kb([_Member(1, "Иван", "ivan", True, True), _Member(2, "", None, True, False)], 1, 3, "n",
                       {"a": 3, "n": 2, "p": 1}),
    ]
    unhandled = []
    for markup in markups:
        for row in markup.inline_keyboard:
            for button in row:
                (AccCb if button.callback_data.startswith("acc:") else EdCb).unpack(button.callback_data)  # the format is valid and fits into 64 bytes
                assert len(button.callback_data.encode()) <= 64
                if not env(_callback(ADMIN, ADMIN, button.callback_data, "private")):
                    unhandled.append((button.text, button.callback_data))
    from utils import access      # кнопки доступа меняют базу: возвращаем всё как было
    env.run(access.set_enabled(False))
    env.run(access.set_ghost(True))
    env.run(access.set_message(None))
    env.run(access.revoke([1, 2]))
    assert not unhandled


# --- интеграция: настоящий диспетчер + фейковая сессия Telegram -----------------
from dataclasses import replace  # noqa: E402

from config import config  # noqa: E402
from utils.common import reactions as r  # noqa: E402


def _no_random(monkeypatch, chance=0.0, enabled=True):
    from handlers import reactions as handler
    monkeypatch.setattr(handler, "config", replace(config, reaction_chance=chance, reactions_enabled=enabled))


def test_keyword_in_group_sets_reaction(env, monkeypatch):
    _no_random(monkeypatch)
    assert env(_message(GROUP, USER, "всем привет!", "supergroup")) == ["setMessageReaction"]
    data = env.session.calls[0][1]
    assert data["chat_id"] == GROUP and data["message_id"] == 10
    assert data["reaction"][0]["emoji"] in ("🤗", "🫡")


def test_plain_message_without_chance_gets_nothing(env, monkeypatch):
    _no_random(monkeypatch, chance=0.0)
    assert env(_message(GROUP, USER, "какое-то обычное сообщение", "supergroup")) == []


def test_plain_message_with_full_chance_gets_random_emoji(env, monkeypatch):
    _no_random(monkeypatch, chance=1.0)
    assert env(_message(GROUP, USER, "какое-то обычное сообщение", "supergroup")) == ["setMessageReaction"]
    assert env.session.calls[0][1]["reaction"][0]["emoji"] in r.RANDOM_EMOJIS


def test_commands_still_answer_and_are_not_reacted(env, monkeypatch):
    _no_random(monkeypatch, chance=1.0)
    names = env(_message(GROUP, USER, "/help", "supergroup"))
    assert names == ["sendMessage"]


def test_other_chats_get_no_reactions(env, monkeypatch):
    _no_random(monkeypatch, chance=1.0)
    assert env(_message(-999, USER, "спасибо", "supergroup")) == []
    assert env(_message(USER, USER, "спасибо", "private")) == []


def test_reactions_can_be_disabled(env, monkeypatch):
    _no_random(monkeypatch, chance=1.0, enabled=False)
    assert env(_message(GROUP, USER, "спасибо", "supergroup")) == []


# ---------------------------------------------------------------- доступ по пропускам
from handlers import access_gate  # noqa: E402
from utils import access  # noqa: E402


@pytest.fixture
def gate(env):
    """Режим по пропускам включён; после теста - выключен и чисто."""
    async def reset(enabled: bool):
        await access.set_enabled(enabled)
        await access.set_message(None)
        await access.set_ghost(True)
        await access.revoke([USER, 333, 555, 777])
        access_gate._last_notice.clear()
    env.run(reset(True))
    env.session.fail_ephemeral = False
    yield env
    env.run(reset(False))
    env.session.fail_ephemeral = False


def _calls(env, name):
    return [d for n, d in env.session.calls if n == name]


def test_mode_off_everyone_works_and_people_are_remembered(env):
    from database import access_queries
    assert env(_message(GROUP, 424242, "/help", "supergroup")) == ["sendMessage"]
    members = env.run(access_queries.list_members())
    assert 424242 in {m.user_id for m in members}


def test_no_pass_gets_ephemeral_notice_and_no_answer(gate):
    assert [n for n in gate(_message(GROUP, USER, "/help", "supergroup")) if n != "getMe"] == ["sendMessage"]
    sent = gate.session.calls[-1][1]
    assert sent["ephemeral_message_parameters"]["receiver_user_id"] == USER
    assert sent["text"] == access.DEFAULT_MESSAGE and sent["chat_id"] == GROUP
    assert "/bells" not in sent["text"]


def test_notice_is_not_repeated_within_cooldown(gate):
    assert gate(_message(GROUP, USER, "/week", "supergroup")) == ["sendMessage"]
    assert gate(_message(GROUP, USER, "/today", "supergroup")) == []


def test_pass_holder_and_admin_work_normally(gate):
    gate.run(access.grant([USER], ADMIN))
    gate.run(access.set_ghost(False))       # призрачные ответы проверяются отдельно ниже
    assert gate(_message(GROUP, USER, "/help", "supergroup")) == ["sendMessage"]
    assert "ephemeral_message_parameters" not in gate.session.calls[0][1]
    assert "/bells" in gate.session.calls[0][1]["text"]
    assert gate(_message(GROUP, ADMIN, "/help", "supergroup")) == ["sendMessage"]
    assert "/bells" in gate.session.calls[0][1]["text"]


def test_revoked_pass_stops_working(gate):
    gate.run(access.grant([USER], ADMIN))
    assert "/bells" in (gate(_message(GROUP, USER, "/help", "supergroup")) and gate.session.calls[0][1]["text"])
    gate.run(access.revoke([USER]))
    gate(_message(GROUP, USER, "/help", "supergroup"))
    assert gate.session.calls[0][1]["text"] == access.DEFAULT_MESSAGE


def test_plain_chatter_without_pass_is_ignored_silently(gate):
    assert gate(_message(GROUP, USER, "всем привет, как дела", "supergroup")) == []


def test_command_for_another_bot_is_not_answered(gate):
    assert gate(_message(GROUP, USER, "/help@some_other_bot", "supergroup")) == []


def test_addressing_the_bot_by_name_gets_notice(gate, monkeypatch):
    from config import config
    monkeypatch.setattr(access_gate, "is_direct", lambda *a, **k: True)
    object.__setattr__(config, "ai_api_key", "key")
    try:
        assert gate(_message(GROUP, USER, "Бананыч, привет", "supergroup")) == ["sendMessage"]
    finally:
        object.__setattr__(config, "ai_api_key", "")


def test_button_without_pass_is_answered_with_ephemeral_notice(gate):
    names = gate(_callback(GROUP, USER, "sch:p:upper", "supergroup"))
    assert names == ["sendMessage", "answerCallbackQuery"]
    assert gate.session.calls[0][1]["ephemeral_message_parameters"]["receiver_user_id"] == USER


def test_fallback_to_plain_reply_when_ephemeral_is_rejected(gate):
    gate.session.fail_ephemeral = True
    gate(_message(GROUP, USER, "/help", "supergroup"))
    last = gate.session.calls[-1][1]
    assert "ephemeral_message_parameters" not in last and last["text"] == access.DEFAULT_MESSAGE
    assert last["reply_parameters"]["message_id"] == 10


def test_button_fallback_shows_alert_when_ephemeral_is_rejected(gate):
    gate.session.fail_ephemeral = True
    gate(_callback(GROUP, USER, "sch:p:upper", "supergroup"))
    name, data = gate.session.calls[-1]
    assert name == "answerCallbackQuery" and data["show_alert"] and data["text"].startswith("Доступ к боту")


def test_notice_sent_to_the_right_person_with_custom_text(gate):
    gate.run(access.set_message("Платите <b>25 ₽</b>"))
    gate(_message(GROUP, 333, "/bells", "supergroup"))
    assert gate.session.calls[0][1]["text"] == "Платите <b>25 ₽</b>"
    assert gate.session.calls[0][1]["ephemeral_message_parameters"]["receiver_user_id"] == 333


def test_other_chats_are_not_affected_by_the_mode(gate):
    assert gate(_message(-999, USER, "/bells", "supergroup")) == []
    assert gate(_message(USER, USER, "/bells", "private")) == []


def test_ai_memory_users_are_seeded_into_known_users(env):
    from database import access_queries, init_db
    from database.ai_queries import add_message
    env.run(add_message(GROUP, 888001, "user", "Старожил", "привет", keep=10, ttl_hours=6))
    env.run(init_db())
    assert 888001 in {m.user_id for m in env.run(access_queries.list_members())}


def test_parse_ids():
    assert access.parse_ids("123, 456\n789;123 abc -5 0") == ([123, 456, 789], ["abc", "-5", "0"])
    assert access.parse_ids("") == ([], [])


# --- админка
def _texts(env):
    return " ".join(d.get("text", "") for n, d in env.session.calls if n in ("sendMessage", "editMessageText"))


def test_admin_menu_has_access_button_and_panel_toggles_mode(env):
    env(_message(ADMIN, ADMIN, "/start", "private"))
    markup = env.session.calls[0][1]["reply_markup"]["inline_keyboard"]
    assert any("Доступ по пропускам" in b["text"] for row in markup for b in row)
    env(_callback(ADMIN, ADMIN, AccCb(action="menu").pack(), "private"))
    assert "выключен" in _texts(env) and access.DEFAULT_MESSAGE.split(".")[0][:20] in _texts(env)
    env(_callback(ADMIN, ADMIN, AccCb(action="on").pack(), "private"))
    assert env.run(access.get_state(force=True)).enabled
    assert "включён" in _texts(env)
    env(_callback(ADMIN, ADMIN, AccCb(action="off").pack(), "private"))
    assert not env.run(access.get_state(force=True)).enabled


def test_non_admin_cannot_use_access_panel(env):
    assert env(_callback(USER, USER, AccCb(action="on").pack(), "private")) == []
    assert not env.run(access.get_state(force=True)).enabled


def test_admin_grants_known_user_with_buttons(gate):
    gate(_message(GROUP, 333, "/help", "supergroup"))                  # 333 попал в базу
    gate(_callback(ADMIN, ADMIN, AccCb(action="list").pack(), "private"))
    buttons = [b for row in _calls(gate, "editMessageText")[0]["reply_markup"]["inline_keyboard"] for b in row]
    target = next(b for b in buttons if b["text"].startswith("⛔") and b["callback_data"].startswith("acc:tg:333:"))
    gate(_callback(ADMIN, ADMIN, target["callback_data"], "private"))
    assert 333 in gate.run(access.get_state(force=True)).passes
    gate(_callback(ADMIN, ADMIN, target["callback_data"], "private"))   # повторное нажатие - отзыв
    assert 333 not in gate.run(access.get_state(force=True)).passes


def test_admin_grants_unknown_user_by_id(gate):
    gate(_callback(ADMIN, ADMIN, AccCb(action="idadd").pack(), "private"))
    gate(_message(ADMIN, ADMIN, "555, 777 мусор", "private"))
    passes = gate.run(access.get_state(force=True)).passes
    assert {555, 777} <= passes
    assert "Не распознано" in _texts(gate)
    gate(_message(GROUP, 555, "/help", "supergroup"))                   # человек сразу проходит
    assert "/bells" in gate.session.calls[0][1]["text"]


def test_admin_id_input_without_numbers_keeps_waiting(gate):
    gate(_callback(ADMIN, ADMIN, AccCb(action="idadd").pack(), "private"))
    gate(_message(ADMIN, ADMIN, "не число", "private"))
    assert "Не нашёл" in _texts(gate)
    gate(_message(ADMIN, ADMIN, "555", "private"))
    assert 555 in gate.run(access.get_state(force=True)).passes


def test_admin_edits_and_resets_denial_text(gate):
    gate(_callback(ADMIN, ADMIN, AccCb(action="msgedit").pack(), "private"))
    gate(_message(ADMIN, ADMIN, "Подписка 25 рублей", "private"))
    state = gate.run(access.get_state(force=True))
    assert state.message_html == "Подписка 25 рублей" and state.custom_message
    gate(_message(GROUP, USER, "/help", "supergroup"))
    assert gate.session.calls[0][1]["text"] == "Подписка 25 рублей"
    gate(_callback(ADMIN, ADMIN, AccCb(action="msgreset").pack(), "private"))
    assert gate.run(access.get_state(force=True)).message_html == access.DEFAULT_MESSAGE


# --- призрачные ответы всем с пропуском
def _ghost_receivers(env):
    return sorted(d["ephemeral_message_parameters"]["receiver_user_id"]
                  for n, d in env.session.calls if "ephemeral_message_parameters" in d)


def test_command_answer_goes_ghost_to_every_pass_holder(gate):
    gate.run(access.grant([USER, 333], ADMIN))
    gate(_message(GROUP, USER, "/help", "supergroup"))
    assert _ghost_receivers(gate) == sorted([USER, 333, ADMIN])      # держатели пропуска + админ
    assert all("ephemeral_message_parameters" in d for n, d in gate.session.calls if n == "sendMessage")
    assert "/bells" in gate.session.calls[0][1]["text"]


def test_schedule_answer_goes_ghost_too(gate):
    gate.run(access.grant([USER], ADMIN))
    for command in ("/bells", "/today", "/week"):
        gate(_message(GROUP, USER, command, "supergroup"))
        assert _ghost_receivers(gate) == sorted([USER, ADMIN]), command
        assert not [d for n, d in gate.session.calls if "ephemeral_message_parameters" not in d and n.startswith("send")]


def test_ghost_switch_off_answers_publicly(gate):
    gate.run(access.grant([USER], ADMIN))
    gate.run(access.set_ghost(False))
    assert gate(_message(GROUP, USER, "/help", "supergroup")) == ["sendMessage"]
    assert "ephemeral_message_parameters" not in gate.session.calls[0][1]


def test_ghost_is_not_used_when_mode_is_off(env):
    assert env(_message(GROUP, USER, "/help", "supergroup")) == ["sendMessage"]
    assert "ephemeral_message_parameters" not in env.session.calls[0][1]


def test_ghost_failure_tells_the_requester(gate):
    gate.run(access.grant([USER], ADMIN))
    gate.session.fail_ephemeral = True
    gate(_message(GROUP, USER, "/help", "supergroup"))
    last = gate.session.calls[-1][1]
    assert "ephemeral_message_parameters" not in last and "призрачным" in last["text"]


def test_admin_can_toggle_ghost_replies(gate):
    gate(_callback(ADMIN, ADMIN, AccCb(action="ghost").pack(), "private"))
    assert not gate.run(access.get_state(force=True)).ghost
    gate(_callback(ADMIN, ADMIN, AccCb(action="ghost").pack(), "private"))
    assert gate.run(access.get_state(force=True)).ghost


def test_subscribers_is_public_list_of_pass_holders(gate):
    gate.run(access.grant([USER, 555], ADMIN))
    gate.run(access.set_ghost(True))        # даже при призрачных ответах список - обычное сообщение для всех
    assert gate(_message(GROUP, USER, "/subscribers", "supergroup")) == ["sendMessage"]
    sent = gate.session.calls[0][1]
    assert "ephemeral_message_parameters" not in sent and sent["chat_id"] == GROUP
    assert "2 чел." in sent["text"] and "1. T" in sent["text"]
    assert str(ADMIN) not in sent["text"]


def test_subscribers_blocked_without_pass(gate):
    gate(_message(GROUP, USER, "/subscribers", "supergroup"))
    assert gate.session.calls[-1][1]["text"] == access.DEFAULT_MESSAGE


def test_format_subscribers_empty_and_splitting():
    assert "Пока ни у кого" in access.format_subscribers([], True)[0]
    assert "выключен" in access.format_subscribers([], False)[0]
    from database.access_queries import Member
    many = [Member(i, f"Участник <{i}> " + "я" * 40, None, True, True) for i in range(1, 300)]
    chunks = access.format_subscribers(many, True)
    assert len(chunks) > 1 and all(len(c) <= 4096 for c in chunks)
    assert "&lt;1&gt;" in "".join(chunks) and "<1>" not in "".join(chunks)
