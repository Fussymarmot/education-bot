"""Admin panel: schedule editor UI content and keyboard builders."""
from __future__ import annotations

from datetime import datetime
from html import escape

from aiogram.types import InlineKeyboardMarkup

from config import config
from database import access_queries, queries
from keyboards import admin as kb
from utils import access
from utils.replacements.replacements_logic import clean_group, MAX_GROUP_FILTER
from utils.schedule.schedule_logic import (
    DAY_FULL, DEFAULT_DAY, SHIFTS, format_bells, format_day,
    week_parity, WEEK_LABEL, format_week_range, monday_of, count_lessons
)

Panel = tuple[str, InlineKeyboardMarkup]


def with_notice(text: str, notice: str) -> str:
    """Prepend error/info notice to text."""
    return f"{notice}\n\n{text}" if notice else text


def errors_text(errors: list[str]) -> str:
    """Format error list, show first 6 with ellipsis if more."""
    shown = "\n".join(escape(e) for e in errors[:6])
    return shown + (f"\n...и ещё {len(errors) - 6}" if len(errors) > 6 else "")


def valid_slot(day: int, shift: int) -> bool:
    """Check if day/shift combination is valid."""
    return -1 <= day <= 6 and shift in SHIFTS


def scope_name(day: int) -> str:
    """Display name of a bells scope: the common schedule or a weekday."""
    return "обычные дни" if day == DEFAULT_DAY else DAY_FULL[day]


async def current_bells_text(day: int, shift: int) -> str:
    """Load and format bells schedule for given day/shift."""
    return format_bells(list((await queries.load_bells()).get(day, {}).get(shift, {}).values()))


async def menu_view(notice: str = "") -> Panel:
    """Main admin panel showing schedule status."""
    bells = await queries.load_bells()
    common = bells.get(DEFAULT_DAY, {})
    overrides = len([d for d in range(7) if any(bells.get(d, {}).values())])
    lessons = await queries.load_lessons()
    settings = await queries.load_settings()
    today = datetime.now(config.tz).date()
    parity = week_parity(today, settings.anchor_monday, settings.anchor_parity)
    week = f"сейчас {WEEK_LABEL[parity]}" if parity else "не указана"
    shift = f"по умолчанию {settings.lessons_shift} смена" if settings.lessons_shift else "по умолчанию не показывается"
    repl_group = await queries.get_replacements_group()
    access_state = await access.get_state(force=True)
    access_line = (f"🎟 Доступ по пропускам: включён, пропусков — {len(access_state.passes)}"
                   if access_state.enabled else "🎟 Доступ по пропускам: выключен (бот для всех)")
    text = (
        f"<tg-emoji emoji-id='{config.icons['panel']}'>🧰</tg-emoji> <b>Редактор расписания</b>\n\n"
        f"<tg-emoji emoji-id='{config.icons['bells']}'>🔔</tg-emoji> Звонки (обычные дни): смена 1 — {len(common.get(1, {}))} зв., смена 2 — {len(common.get(2, {}))} зв."
        + (f", свои расписания: {overrides}" if overrides else "") + "\n"
        f"<tg-emoji emoji-id='{config.icons['lessons']}'>📚</tg-emoji> Занятия: {count_lessons(lessons)} пар в неделю\n"
        f"<tg-emoji emoji-id='{config.icons['calendar']}'>📆</tg-emoji> Неделя: {week}\n"
        f"<tg-emoji emoji-id='{config.icons['time']}'>⏳</tg-emoji> Время пар: {shift}\n"
        f"<tg-emoji emoji-id='{config.icons['replacements']}'>🔄</tg-emoji> Замены в группе: {escape(repl_group) if repl_group else 'выключены'}\n"
        + access_line
    )
    return with_notice(text, notice), kb.menu_kb()


async def bells_menu_view(notice: str = "") -> Panel:
    """Bells schedule menu."""
    bells = await queries.load_bells()
    text = (
        f"<tg-emoji emoji-id='{config.icons['bells']}'>🔔</tg-emoji> <b>Расписание звонков</b>\n\n"
        "«Обычные дни» действуют везде, если у дня нет своего расписания. "
        "Свои звонки можно задать, например, для субботы. ✱ — у дня есть своё расписание."
    )
    own = {d for d in range(7) if any(bells.get(d, {}).values())}
    return with_notice(text, notice), kb.bells_menu_kb(own)


async def bscope_view(day: int, notice: str = "") -> Panel:
    """Bells scope (day) selection and shift choice."""
    bells = (await queries.load_bells()).get(day, {})
    text = f"<tg-emoji emoji-id='{config.icons['bells']}'>🔔</tg-emoji> <b>Звонки · {scope_name(day)}</b>\n\nВыберите смену."
    if day != DEFAULT_DAY:
        text += " Если для смены ничего не задано, берутся звонки обычных дней."
    return with_notice(text, notice), kb.bscope_kb(day, len(bells.get(1, {})), len(bells.get(2, {})))


async def bells_shift_view(day: int, shift: int, notice: str = "") -> Panel:
    """Show bells for specific day/shift."""
    bells = list((await queries.load_bells()).get(day, {}).get(shift, {}).values())
    if bells:
        body = f"<pre>{escape(format_bells(bells))}</pre>"
    elif day == DEFAULT_DAY:
        body = "Пусто."
    else:
        body = "Своего расписания нет — используются звонки обычных дней."
    text = f"<tg-emoji emoji-id='{config.icons['bells']}'>🔔</tg-emoji> <b>Звонки · {scope_name(day)} · смена {shift}</b>\n\n{body}"
    return with_notice(text, notice), kb.bshift_kb(day, shift, bool(bells))


def bells_prompt(day: int, shift: int, current: str, notice: str = "") -> Panel:
    """Prompt for entering bells schedule. Old data will be replaced."""
    text = (
        f"<tg-emoji emoji-id='{config.icons['edit']}'>✏️</tg-emoji> <b>Звонки · {scope_name(day)} · смена {shift}</b>\n\n"
        "Отправьте по строке на звонок: <code>номер ЧЧ:ММ-ЧЧ:ММ</code>. "
        "После времени можно добавить заметку.\n\n"
        "<pre>1 08:30-10:00\n2 10:10-11:40 перерыв 20 мин</pre>"
    )
    if current:
        text += f"\n\nСейчас (можно скопировать и поправить):\n<pre>{escape(current)}</pre>"
    if notice:
        text = f"<tg-emoji emoji-id='{config.icons['warning']}'>⚠️</tg-emoji> {notice}\n\n{text}"
    return text, kb.bells_prompt_kb(day, shift)


def bells_clear_confirm_view(day: int, shift: int) -> Panel:
    """Confirm deletion of bells schedule."""
    what = "Очистить" if day == DEFAULT_DAY else "Убрать своё расписание и вернуть обычные звонки для"
    return f"🗑 {what}: {scope_name(day)} · смена {shift}?", kb.bclear_confirm_kb(day, shift)


async def days_view(notice: str = "") -> Panel:
    lessons = await queries.load_lessons()
    counts = {d: count_lessons([x for x in lessons if x.day == d]) for d in range(7)}
    text = f"<tg-emoji emoji-id='{config.icons['lessons']}'>📚</tg-emoji> <b>Расписание занятий</b>\n\nВыберите день недели. В скобках — сколько пар в этот день."
    return with_notice(text, notice), kb.days_kb(counts)


async def day_view(day: int, notice: str = "") -> Panel:
    lessons = await queries.load_lessons(day)
    body = f"<pre>{escape(format_day(lessons))}</pre>" if lessons else "В этот день пока ничего нет."
    text = f"<tg-emoji emoji-id='{config.icons['lessons']}'>📚</tg-emoji> <b>{DAY_FULL[day]}</b>\n\n{body}"
    return with_notice(text, notice), kb.day_kb(day, bool(lessons))


def day_prompt(day: int, current: str, notice: str = "") -> Panel:
    text = (
        f"<tg-emoji emoji-id='{config.icons['edit']}'>✏️</tg-emoji> <b>{DAY_FULL[day]}</b>\n\n"
        "Отправьте <b>весь день</b> одним сообщением — по строке на пару, формат "
        "<code>номер предмет, аудитория, преподаватель</code> (аудитория и преподаватель необязательны).\n\n"
        "Если пара зависит от недели, используйте <code>в:</code> (верхняя) и <code>н:</code> (нижняя):\n"
        "<pre>1 Математика, 301, Иванова И.И.\n"
        "2 в: Физика, 205 / н: Информатика, 112\n"
        "3 н: Английский\n"
        "4 в: Химия / н: -</pre>"
        "«-» — в эту неделю пары нет.\n\n"
        "Если пара идёт в другую смену, добавьте перед предметом <code>[1см]</code> или <code>[2см]</code>. "
        "Номер — это номер звонка в этой смене. Пары без метки берут смену по умолчанию (⚙️ «Верх/низ и смена»):\n"
        "<pre>1 Математика, 301\n"
        "2 Физика, 205\n"
        "1 [2см] Информатика, 112\n"
        "2 [2см] в: Химия / н: -</pre>"
        "Старое расписание дня будет заменено."
    )
    if current:
        text += f"\n\nСейчас (можно скопировать и поправить):\n<pre>{escape(current)}</pre>"
    if notice:
        text = f"<tg-emoji emoji-id='{config.icons['warning']}'>⚠️</tg-emoji> {notice}\n\n{text}"
    return text, kb.day_prompt_kb(day)


def day_clear_confirm_view(day: int) -> Panel:
    return f"🗑 Очистить расписание дня «{DAY_FULL[day]}»?", kb.dclear_confirm_kb(day)


async def settings_view(notice: str = "") -> Panel:
    settings = await queries.load_settings()
    today = datetime.now(config.tz).date()
    parity = week_parity(today, settings.anchor_monday, settings.anchor_parity)
    if parity:
        week = (f"Эта неделя ({format_week_range(monday_of(today))}) — <b>{WEEK_LABEL[parity]}</b>. "
                "Дальше недели чередуются автоматически.")
    else:
        week = "Какая неделя идёт сейчас — <b>не указано</b>. Выберите ниже."
    shift = f"<b>{settings.lessons_shift} смена</b>" if settings.lessons_shift else "<b>не показывается</b>"
    text = (
        f"<tg-emoji emoji-id='{config.icons['settings']}'>⚙️</tg-emoji> <b>Верх/низ и смена</b>\n\n"
        f"<tg-emoji emoji-id='{config.icons['calendar']}'>📆</tg-emoji> {week}\n\n"
        f"<tg-emoji emoji-id='{config.icons['time']}'>⏳</tg-emoji> Смена по умолчанию: {shift}. Время пар берётся из расписания звонков этой смены. "
        "Если у пары в расписании дня стоит своя метка <code>[1см]</code> / <code>[2см]</code>, используется она."
    )
    return with_notice(text, notice), kb.settings_kb(settings.lessons_shift)


async def repl_view(notice: str = "") -> Panel:
    group = await queries.get_replacements_group()
    if group:
        body = f"Автоматически бот присылает в рабочую группу изменения в заменах только для группы <b>{escape(group)}</b>."
    else:
        body = "Группа <b>не выбрана</b> — автоматически замены в рабочую группу не приходят."
    text = f"<tg-emoji emoji-id='{config.icons['replacements']}'>🔄</tg-emoji> <b>Замены в группе</b>\n\n" + body + "\nПо команде /replacements участники видят замены всех групп."
    if config.group_chat_id is None:
        text += f"\n\n<tg-emoji emoji-id='{config.icons['warning']}'>⚠️</tg-emoji> В .env не задан GROUP_CHAT_ID — присылать замены некуда."
    elif not config.notifications_enabled:
        text += f"\n\n<tg-emoji emoji-id='{config.icons['warning']}'>⚠️</tg-emoji> Автоматическая проверка выключена (SHAPT_POLL_INTERVAL=0): замены приходят только по команде /replacements."
    return with_notice(text, notice), kb.repl_kb(bool(group))


def repl_prompt(group: str | None, notice: str = "") -> Panel:
    text = (
        f"<tg-emoji emoji-id='{config.icons['edit']}'>✏️</tg-emoji> <b>Группа для замен</b>\n\n"
        "Отправьте название группы так, как оно указано на сайте колледжа, например <code>ИС-21</code>. "
        "Регистр, пробелы и дефисы не важны, но ищется вхождение: «ИС-2» подойдёт и к ИС-21, и к ИС-22."
    )
    if group:
        text += f"\n\nСейчас: <code>{escape(group)}</code>"
    if notice:
        text = f"<tg-emoji emoji-id='{config.icons['warning']}'>⚠️</tg-emoji> {notice}\n\n{text}"
    return text, kb.repl_prompt_kb()


def parse_group(raw: str) -> tuple[str | None, str]:
    """Admin text -> (group, error). An over-long name is not silently truncated."""
    group = clean_group(raw)
    if group is None:
        return None, "Название группы пустое."
    if len(" ".join(raw.split())) > MAX_GROUP_FILTER:
        return None, f"Слишком длинное название (до {MAX_GROUP_FILTER} символов)."
    return group, ""


# --- Доступ по пропускам ---
def _ordered_members(members: list, flt: str) -> list:
    """Сначала без пропуска (их и надо разбирать), внутри - по недавней активности."""
    if flt == "n":
        members = [m for m in members if not m.has_pass]
    elif flt == "p":
        members = [m for m in members if m.has_pass]
    return sorted(members, key=lambda m: (m.has_pass, -m.last_seen, m.user_id))


async def access_view(notice: str = "") -> Panel:
    state = await access.get_state(force=True)
    members = await access_queries.list_members(config.admin_ids)
    status = ("🟢 <b>включён</b> — бот работает только для тех, у кого есть пропуск"
              if state.enabled else "🔴 <b>выключен</b> — бот работает для всех")
    text = (
        "🎟 <b>Доступ по пропускам</b>\n\n"
        f"Режим: {status}.\n"
        f"Пропусков выдано: <b>{sum(1 for m in members if m.has_pass)}</b>, "
        f"людей в базе: <b>{sum(1 for m in members if m.known)}</b>. "
        "Админы из ADMIN_IDS проходят всегда.\n\n"
        f"Текст для тех, у кого нет пропуска{'' if state.custom_message else ' (по умолчанию)'}:\n"
        f"<blockquote>{state.message_html}</blockquote>\n"
        "Его человек видит только сам — эфемерным сообщением в группе (Bot API 10.2+), "
        "если Telegram его не примет — обычным ответом, который удалится через минуту. "
        "Без пропуска не работают команды, кнопки, ИИ и реакции.\n\n"
        + ("👻 Ответы на команды (/today, /week, /bells, /replacements, /help) приходят призрачно "
           "<b>каждому, у кого есть пропуск</b> (и админам) — остальные в группе их не видят. "
           "У таких ответов нет кнопок: неделя переключается командой /week заново."
           if state.ghost else
           "👻 Призрачные ответы выключены: ответы на команды видны всем в группе (пока режим включён).")
    )
    if state.enabled and not any(m.has_pass for m in members):
        text += f"\n\n<tg-emoji emoji-id='{config.icons['warning']}'>⚠️</tg-emoji> Пока ни у кого нет пропуска — бот молчит для всех, кроме админов."
    if config.group_chat_id is None:
        text += f"\n\n<tg-emoji emoji-id='{config.icons['warning']}'>⚠️</tg-emoji> В .env не задан GROUP_CHAT_ID — режим ни на что не влияет."
    return with_notice(text, notice), kb.access_kb(state.enabled, state.custom_message, state.ghost)


async def members_view(page: int = 0, flt: str = "a", notice: str = "") -> Panel:
    if flt not in ("a", "n", "p"):
        flt = "a"
    members = await access_queries.list_members(config.admin_ids)
    counts = {"a": len(members), "n": sum(1 for m in members if not m.has_pass),
              "p": sum(1 for m in members if m.has_pass)}
    shown = _ordered_members(members, flt)
    size = kb.MEMBERS_PAGE_SIZE
    pages = max(1, -(-len(shown) // size))
    page = min(max(page, 0), pages - 1)
    text = (
        "👥 <b>Участники</b>\n\n"
        "Нажмите на человека — пропуск выдаётся или забирается. ✅ — пропуск есть, ⛔ — нет. "
        "Сверху те, у кого его нет, недавно писавшие — первыми."
    )
    if not members:
        text += ("\n\nВ базе пока никого: люди появятся здесь, как только напишут в группу. "
                 "Выдать пропуск тому, кого нет в списке, можно по ID.")
    elif not shown:
        text += "\n\nПо этому фильтру никого нет."
    return with_notice(text, notice), kb.members_kb(shown[page * size:(page + 1) * size], page, pages, flt, counts)


def access_ids_prompt(notice: str = "") -> Panel:
    text = (
        "➕ <b>Выдать пропуск по ID</b>\n\n"
        "Отправьте числовой Telegram ID — один или несколько через пробел, запятую или с новой строки. "
        "Или просто перешлите мне сообщение этого человека (если он не скрывает пересылку).\n\n"
        "<code>123456789 987654321</code>\n\n"
        "ID можно узнать, например, у @userinfobot. Забрать пропуск — в списке «Участники»."
    )
    if notice:
        text = f"<tg-emoji emoji-id='{config.icons['warning']}'>⚠️</tg-emoji> {notice}\n\n{text}"
    return text, kb.access_prompt_kb()


def access_text_prompt(current_html: str, notice: str = "") -> Panel:
    text = (
        f"<tg-emoji emoji-id='{config.icons['edit']}'>✏️</tg-emoji> <b>Текст для тех, у кого нет пропуска</b>\n\n"
        "Отправьте новый текст одним сообщением. Можно оформлять жирным, ссылками и т.п. — разметка сохранится. "
        f"Не длиннее {access.MAX_MESSAGE_HTML} знаков.\n\n"
        f"Сейчас:\n<blockquote>{current_html}</blockquote>"
    )
    if notice:
        text = f"<tg-emoji emoji-id='{config.icons['warning']}'>⚠️</tg-emoji> {notice}\n\n{text}"
    return text, kb.access_prompt_kb()
