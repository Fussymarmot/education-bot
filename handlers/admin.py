"""Administrator DMs: schedule editor and replacements group selection."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message, MessageOriginUser

from config import config
from database import queries
from keyboards.callbacks import AccCb, EdCb
from states.admin import Editor
from utils import access, panels
from utils.schedule.schedule_logic import (
    parse_bells, parse_day, format_day, count_lessons, UPPER, LOWER, SHIFTS, monday_of
)
from utils.common.filters import IsAdmin, IsPrivate
from utils.common.messaging import edit_panel, try_delete

router = Router(name="admin")
router.message.filter(IsPrivate(), IsAdmin())
router.callback_query.filter(IsPrivate(), IsAdmin())


async def show(callback: CallbackQuery, view: tuple[str, InlineKeyboardMarkup]) -> None:
    if not isinstance(callback.message, Message):
        return
    try:
        await callback.message.edit_text(view[0], reply_markup=view[1], parse_mode="HTML")
    except TelegramBadRequest as exc:
        if "not modified" not in str(exc):
            raise


@router.message(CommandStart())
async def start(message: Message, state: FSMContext) -> None:
    await state.clear()
    text, markup = await panels.menu_view()
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


@router.callback_query(EdCb.filter(F.action == "menu"))
async def editor_menu(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    await show(callback, await panels.menu_view())


@router.callback_query(EdCb.filter(F.action == "bells"))
async def bells_menu_panel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    await show(callback, await panels.bells_menu_view())


@router.callback_query(EdCb.filter(F.action == "bscope"))
async def bells_scope_panel(callback: CallbackQuery, callback_data: EdCb, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    day = callback_data.day
    if -1 <= day <= 6:
        await show(callback, await panels.bscope_view(day))


@router.callback_query(EdCb.filter(F.action == "bshift"))
async def bells_shift_panel(callback: CallbackQuery, callback_data: EdCb, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    day, shift = callback_data.day, callback_data.shift
    if panels.valid_slot(day, shift):
        await show(callback, await panels.bells_shift_view(day, shift))


@router.callback_query(EdCb.filter(F.action == "days"))
async def days_panel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    await show(callback, await panels.days_view())


@router.callback_query(EdCb.filter(F.action == "day"))
async def day_panel(callback: CallbackQuery, callback_data: EdCb, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    if 0 <= callback_data.day <= 6:
        await show(callback, await panels.day_view(callback_data.day))


@router.callback_query(EdCb.filter(F.action == "settings"))
async def settings_panel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    await show(callback, await panels.settings_view())


@router.callback_query(EdCb.filter(F.action == "bedit"))
async def bells_edit(callback: CallbackQuery, callback_data: EdCb, state: FSMContext) -> None:
    day, shift = callback_data.day, callback_data.shift
    if not panels.valid_slot(day, shift) or not isinstance(callback.message, Message):
        await callback.answer()
        return
    await state.clear()
    await state.set_state(Editor.bells)
    await state.update_data(bday=day, shift=shift, panel_chat=callback.message.chat.id,
                            panel_msg=callback.message.message_id)
    await callback.answer()
    await show(callback, panels.bells_prompt(day, shift, await panels.current_bells_text(day, shift)))


@router.message(Editor.bells, F.text, ~F.text.startswith("/"))
async def bells_input(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    day, shift = data["bday"], data["shift"]
    chat_id, panel = data["panel_chat"], data.get("panel_msg")
    text = message.text
    await try_delete(message)
    bells, errors = parse_bells(text)
    if errors:
        prompt, markup = panels.bells_prompt(day, shift, await panels.current_bells_text(day, shift),
                                             notice=panels.errors_text(errors))
        panel_id = await edit_panel(message.bot, chat_id, panel, prompt, markup)
        await state.update_data(panel_msg=panel_id)
        return
    await queries.replace_bells(day, shift, bells)
    await state.clear()
    view_text, markup = await panels.bells_shift_view(day, shift, f"✅ Сохранено: {len(bells)} пар.")
    await edit_panel(message.bot, chat_id, panel, view_text, markup)


@router.callback_query(EdCb.filter(F.action == "bclear"))
async def bells_clear_ask(callback: CallbackQuery, callback_data: EdCb) -> None:
    day, shift = callback_data.day, callback_data.shift
    await callback.answer()
    if panels.valid_slot(day, shift):
        await show(callback, panels.bells_clear_confirm_view(day, shift))


@router.callback_query(EdCb.filter(F.action == "bclearok"))
async def bells_clear_confirm(callback: CallbackQuery, callback_data: EdCb) -> None:
    day, shift = callback_data.day, callback_data.shift
    if not panels.valid_slot(day, shift):
        await callback.answer()
        return
    await queries.replace_bells(day, shift, [])
    await callback.answer("Готово")
    await show(callback, await panels.bells_shift_view(day, shift))


@router.callback_query(EdCb.filter(F.action == "dedit"))
async def day_edit(callback: CallbackQuery, callback_data: EdCb, state: FSMContext) -> None:
    day = callback_data.day
    if not 0 <= day <= 6 or not isinstance(callback.message, Message):
        await callback.answer()
        return
    await state.clear()
    await state.set_state(Editor.day)
    await state.update_data(day=day, panel_chat=callback.message.chat.id,
                            panel_msg=callback.message.message_id)
    current = format_day(await queries.load_lessons(day))
    await callback.answer()
    await show(callback, panels.day_prompt(day, current))


@router.message(Editor.day, F.text, ~F.text.startswith("/"))
async def day_input(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    day, chat_id, panel = data["day"], data["panel_chat"], data.get("panel_msg")
    text = message.text
    await try_delete(message)
    lessons, errors = parse_day(text)
    if not errors and not lessons:
        errors = ["Не нашёл ни одной пары. Чтобы очистить день, нажмите «Отмена» и «🗑 Очистить день»."]
    if errors:
        current = format_day(await queries.load_lessons(day))
        prompt, markup = panels.day_prompt(day, current, notice=panels.errors_text(errors))
        panel_id = await edit_panel(message.bot, chat_id, panel, prompt, markup)
        await state.update_data(panel_msg=panel_id)
        return
    await queries.replace_day(day, [replace(x, day=day) for x in lessons])
    await state.clear()
    view_text, markup = await panels.day_view(day, f"✅ Сохранено: {count_lessons(lessons)} пар.")
    await edit_panel(message.bot, chat_id, panel, view_text, markup)


@router.callback_query(EdCb.filter(F.action == "dclear"))
async def day_clear_ask(callback: CallbackQuery, callback_data: EdCb) -> None:
    day = callback_data.day
    await callback.answer()
    if 0 <= day <= 6:
        await show(callback, panels.day_clear_confirm_view(day))


@router.callback_query(EdCb.filter(F.action == "dclearok"))
async def day_clear_confirm(callback: CallbackQuery, callback_data: EdCb) -> None:
    day = callback_data.day
    if not 0 <= day <= 6:
        await callback.answer()
        return
    await queries.replace_day(day, [])
    await callback.answer("Очищено")
    await show(callback, await panels.day_view(day))


@router.callback_query(EdCb.filter(F.action == "parity"))
async def set_parity(callback: CallbackQuery, callback_data: EdCb) -> None:
    parity = callback_data.week
    if parity not in (UPPER, LOWER):
        await callback.answer()
        return
    today = datetime.now(config.tz).date()
    await queries.set_setting("anchor_monday", monday_of(today).isoformat())
    await queries.set_setting("anchor_parity", parity)
    await callback.answer("Сохранено")
    await show(callback, await panels.settings_view())


@router.callback_query(EdCb.filter(F.action == "lshift"))
async def set_lessons_shift(callback: CallbackQuery, callback_data: EdCb) -> None:
    if callback_data.shift not in (0, *SHIFTS):
        await callback.answer()
        return
    await queries.set_setting("lessons_shift", str(callback_data.shift))
    await callback.answer("Сохранено")
    await show(callback, await panels.settings_view())


@router.callback_query(EdCb.filter(F.action == "repl"))
async def repl_panel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    await show(callback, await panels.repl_view())


@router.callback_query(EdCb.filter(F.action == "redit"))
async def repl_edit(callback: CallbackQuery, state: FSMContext) -> None:
    if not isinstance(callback.message, Message):
        await callback.answer()
        return
    await state.clear()
    await state.set_state(Editor.repl_group)
    await state.update_data(panel_chat=callback.message.chat.id, panel_msg=callback.message.message_id)
    await callback.answer()
    await show(callback, panels.repl_prompt(await queries.get_replacements_group()))


@router.message(Editor.repl_group, F.text, ~F.text.startswith("/"))
async def repl_input(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    chat_id, panel = data["panel_chat"], data.get("panel_msg")
    text = message.text
    await try_delete(message)
    group, error = panels.parse_group(text)
    if group is None:
        prompt, markup = panels.repl_prompt(await queries.get_replacements_group(), notice=error)
        panel_id = await edit_panel(message.bot, chat_id, panel, prompt, markup)
        await state.update_data(panel_msg=panel_id)
        return
    await queries.set_replacements_group(group)
    await state.clear()
    view_text, markup = await panels.repl_view(f"✅ Группа для замен: {group}")
    await edit_panel(message.bot, chat_id, panel, view_text, markup)


@router.callback_query(EdCb.filter(F.action == "rclear"))
async def repl_clear(callback: CallbackQuery) -> None:
    await queries.set_replacements_group(None)
    await callback.answer("Готово")
    await show(callback, await panels.repl_view())


# --- Доступ по пропускам ---
@router.callback_query(AccCb.filter(F.action == "menu"))
async def access_menu(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    await show(callback, await panels.access_view())


@router.callback_query(AccCb.filter(F.action.in_({"on", "off"})))
async def access_switch(callback: CallbackQuery, callback_data: AccCb) -> None:
    enabled = callback_data.action == "on"
    await access.set_enabled(enabled)
    await callback.answer("Режим по пропускам включён" if enabled else "Режим по пропускам выключен")
    await show(callback, await panels.access_view())


@router.callback_query(AccCb.filter(F.action == "ghost"))
async def access_ghost(callback: CallbackQuery) -> None:
    now = not (await access.get_state(force=True)).ghost
    await access.set_ghost(now)
    await callback.answer("Ответы призрачные" if now else "Ответы в общий чат")
    await show(callback, await panels.access_view())


@router.callback_query(AccCb.filter(F.action == "list"))
async def access_members(callback: CallbackQuery, callback_data: AccCb, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    await show(callback, await panels.members_view(callback_data.page, callback_data.flt))


@router.callback_query(AccCb.filter(F.action == "tg"))
async def access_toggle(callback: CallbackQuery, callback_data: AccCb) -> None:
    now_has = await access.toggle_pass(callback_data.user_id, callback.from_user.id)
    await callback.answer("Пропуск выдан" if now_has else "Пропуск отозван")
    await show(callback, await panels.members_view(callback_data.page, callback_data.flt))


@router.callback_query(AccCb.filter(F.action == "idadd"))
async def access_ids_ask(callback: CallbackQuery, state: FSMContext) -> None:
    if not isinstance(callback.message, Message):
        await callback.answer()
        return
    await state.clear()
    await state.set_state(Editor.access_ids)
    await state.update_data(panel_chat=callback.message.chat.id, panel_msg=callback.message.message_id)
    await callback.answer()
    await show(callback, panels.access_ids_prompt())


@router.message(Editor.access_ids, F.forward_origin | (F.text & ~F.text.startswith("/")))
async def access_ids_input(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    chat_id, panel = data["panel_chat"], data.get("panel_msg")
    origin = message.forward_origin
    text = message.text or ""
    await try_delete(message)
    error = "Не нашёл ни одного числового ID."
    if isinstance(origin, MessageOriginUser):
        ids, bad = [origin.sender_user.id], []
    elif origin is not None:
        ids, bad = [], []
        error = "У этого человека скрыта пересылка — id не видно. Отправьте id числом."
    else:
        ids, bad = access.parse_ids(text)
    if not ids:
        prompt, markup = panels.access_ids_prompt(notice=panels.errors_text([error]))
        panel_id = await edit_panel(message.bot, chat_id, panel, prompt, markup)
        await state.update_data(panel_msg=panel_id)
        return
    added = await access.grant(ids, message.from_user.id)
    await state.clear()
    notice = f"✅ Пропуск выдан: {added} из {len(ids)}" + (" (остальные уже были)" if added < len(ids) else "") + "."
    if bad:
        notice += "\nНе распознано: " + escape(", ".join(bad[:5]))
    view_text, markup = await panels.access_view(notice)
    await edit_panel(message.bot, chat_id, panel, view_text, markup)


@router.callback_query(AccCb.filter(F.action == "msgedit"))
async def access_text_ask(callback: CallbackQuery, state: FSMContext) -> None:
    if not isinstance(callback.message, Message):
        await callback.answer()
        return
    await state.clear()
    await state.set_state(Editor.access_text)
    await state.update_data(panel_chat=callback.message.chat.id, panel_msg=callback.message.message_id)
    await callback.answer()
    await show(callback, panels.access_text_prompt((await access.get_state(force=True)).message_html))


@router.message(Editor.access_text, F.text, ~F.text.startswith("/"))
async def access_text_input(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    chat_id, panel = data["panel_chat"], data.get("panel_msg")
    new_html = message.html_text.strip()
    await try_delete(message)
    problem = ""
    if not new_html:
        problem = "Текст пустой."
    elif len(new_html) > access.MAX_MESSAGE_HTML:
        problem = f"Слишком длинно: {len(new_html)} знаков из {access.MAX_MESSAGE_HTML} (с учётом разметки)."
    if problem:
        prompt, markup = panels.access_text_prompt((await access.get_state(force=True)).message_html, notice=problem)
        panel_id = await edit_panel(message.bot, chat_id, panel, prompt, markup)
        await state.update_data(panel_msg=panel_id)
        return
    await access.set_message(new_html)
    await state.clear()
    view_text, markup = await panels.access_view("✅ Текст сохранён.")
    await edit_panel(message.bot, chat_id, panel, view_text, markup)


@router.callback_query(AccCb.filter(F.action == "msgreset"))
async def access_text_reset(callback: CallbackQuery) -> None:
    await access.set_message(None)
    await callback.answer("Текст по умолчанию")
    await show(callback, await panels.access_view())
