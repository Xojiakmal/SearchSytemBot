"""Telegram bot handlerlari."""

from __future__ import annotations

import asyncio
import logging

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app.config import get_settings
from app.core import presenter
from app.core.errors import AppError
from app.core.monitoring import health, queue_lengths
from app.core.requests_service import create_jobs, enqueue_job, parse_ranges_text, submit_search
from app.core.validators import extract_urls, format_ts, parse_user_message
from app.db import catalog, repo

log = logging.getLogger("app.bot")
router = Router(name="main")


class Flow(StatesGroup):
    waiting_range = State()


def markup(d: dict | None) -> InlineKeyboardMarkup | None:
    return InlineKeyboardMarkup.model_validate(d) if d else None


def is_admin(user_id: int) -> bool:
    return user_id in get_settings().admin_ids


# ====================================================================== umumiy
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    name = presenter.esc(message.from_user.first_name if message.from_user else "")
    await message.answer(presenter.START_TEXT.format(name=name))


@router.message(Command("help"))
async def cmd_help(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(presenter.HELP_TEXT)


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Bekor qilindi. Yangi mavzu yoki havola yuboring.")


@router.callback_query(F.data == "noop")
async def cb_noop(cb: CallbackQuery):
    await cb.answer()


# ====================================================================== katalog
@router.message(Command("catalog"))
async def cmd_catalog(message: Message, state: FSMContext):
    await state.clear()
    dirs = await asyncio.to_thread(catalog.list_directions)
    await message.answer(presenter.catalog_text(), reply_markup=markup(presenter.catalog_kb(dirs)))


@router.callback_query(F.data == "catroot")
async def cb_catalog_root(cb: CallbackQuery):
    dirs = await asyncio.to_thread(catalog.list_directions)
    await _safe_edit(cb.message, presenter.catalog_text(), presenter.catalog_kb(dirs))
    await cb.answer()


@router.callback_query(F.data.startswith("cat:"))
async def cb_catalog_dir(cb: CallbackQuery, state: FSMContext, db_user=None):
    slug = cb.data.split(":", 1)[1]
    direction = await asyncio.to_thread(catalog.get_direction, slug)
    if direction is None:
        await cb.answer("Yo'nalish topilmadi", show_alert=True)
        return
    children = await asyncio.to_thread(catalog.list_directions, slug)
    if not children:  # barg (soha) — darhol qidiramiz
        await cb.answer("Qidiruv boshlandi 🔎")
        await _start_search(cb.message, direction.name, db_user, direction_slug=direction.slug, user_tg=cb.from_user.id)
        return
    await _safe_edit(cb.message, presenter.catalog_text(direction), presenter.catalog_kb(children, parent_slug=slug))
    await cb.answer()


@router.callback_query(F.data.startswith("cats:"))
async def cb_catalog_search(cb: CallbackQuery, db_user=None):
    slug = cb.data.split(":", 1)[1]
    direction = await asyncio.to_thread(catalog.get_direction, slug)
    if direction is None:
        await cb.answer("Yo'nalish topilmadi", show_alert=True)
        return
    await cb.answer("Qidiruv boshlandi 🔎")
    await _start_search(cb.message, direction.name, db_user, direction_slug=direction.slug, user_tg=cb.from_user.id)


# ====================================================================== qidiruv
@router.message(Command("search"))
async def cmd_search(message: Message, command: CommandObject, state: FSMContext, db_user=None):
    await state.clear()
    if not command.args:
        await message.answer("Mavzuni yozing, masalan: <code>/search santexnika</code>")
        return
    await _start_search(message, command.args, db_user, user_tg=message.from_user.id)


async def _start_search(message: Message, topic: str, db_user, *, direction_slug: str | None = None, user_tg: int):
    s = get_settings()
    status = await message.answer(presenter.search_progress_text(topic, len(s.search_languages), len(s.search_platforms)))
    try:
        await asyncio.to_thread(
            submit_search, topic, user_id=db_user.id if db_user else None, user_key=f"tg:{user_tg}", source="bot",
            direction_slug=direction_slug, chat_id=message.chat.id, message_id=status.message_id,
        )
    except AppError as e:
        await _safe_edit(status, f"⚠️ {presenter.esc(e.user_message)}")


@router.callback_query(F.data.startswith("pg:"))
async def cb_page(cb: CallbackQuery):
    _, search_id, page_s = cb.data.split(":", 2)
    page = max(0, int(page_s))
    search = await asyncio.to_thread(repo.get_search, search_id)
    if search is None:
        await cb.answer("Natijalar topilmadi", show_alert=True)
        return
    total = await asyncio.to_thread(repo.count_search_results, search_id)
    rows = await asyncio.to_thread(repo.get_search_results, search_id, page * presenter.PER_PAGE, presenter.PER_PAGE)
    text, kb = presenter.search_results_page(search, rows, total, page)
    await _safe_edit(cb.message, text, kb)
    await cb.answer()


# ====================================================================== natijadan kesish / yuklash
@router.callback_query(F.data.startswith("cut:"))
async def cb_cut(cb: CallbackQuery, state: FSMContext):
    video = await asyncio.to_thread(repo.get_video, int(cb.data.split(":", 1)[1]))
    if video is None:
        await cb.answer("Video topilmadi", show_alert=True)
        return
    await state.set_state(Flow.waiting_range)
    await state.update_data(url=video.url, video_id=video.id, title=video.title)
    dur = f" (davomiyligi {format_ts(video.duration)})" if video.duration else ""
    await cb.message.answer(f"🎞 <b>{presenter.esc(video.title[:120])}</b>{dur}\n\n{presenter.ASK_RANGE_TEXT}\n\n/cancel — bekor qilish")
    await cb.answer()


@router.callback_query(F.data.startswith("dl:"))
async def cb_download(cb: CallbackQuery, db_user=None):
    video = await asyncio.to_thread(repo.get_video, int(cb.data.split(":", 1)[1]))
    if video is None:
        await cb.answer("Video topilmadi", show_alert=True)
        return
    await cb.answer("Navbatga qo'yildi ⬇️")
    await _submit_jobs(cb.message, video.url, [], db_user, user_tg=cb.from_user.id, video_id=video.id, title=video.title)


# ====================================================================== havola bilan ishlash
@router.callback_query(F.data == "ask_cut")
async def cb_ask_cut(cb: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if not data.get("url"):
        await cb.answer("Havolani qaytadan yuboring", show_alert=True)
        return
    await state.set_state(Flow.waiting_range)
    await cb.message.answer(presenter.ASK_RANGE_TEXT + "\n\n/cancel — bekor qilish")
    await cb.answer()


@router.callback_query(F.data == "ask_full")
async def cb_ask_full(cb: CallbackQuery, state: FSMContext, db_user=None):
    data = await state.get_data()
    await state.clear()
    if not data.get("url"):
        await cb.answer("Havolani qaytadan yuboring", show_alert=True)
        return
    await cb.answer("Navbatga qo'yildi ⬇️")
    await _submit_jobs(cb.message, data["url"], [], db_user, user_tg=cb.from_user.id)


@router.message(StateFilter(Flow.waiting_range), F.text & ~F.text.startswith("/"))
async def on_range(message: Message, state: FSMContext, db_user=None):
    if extract_urls(message.text):  # foydalanuvchi yangi havola yubordi
        await state.clear()
        await on_text(message, state, db_user)
        return
    data = await state.get_data()
    try:
        ranges = parse_ranges_text(message.text)
    except AppError as e:
        await message.answer(f"⚠️ {presenter.esc(e.user_message)}\n\nQaytadan yuboring yoki /cancel")
        return
    await state.clear()
    await _submit_jobs(message, data["url"], ranges, db_user, user_tg=message.from_user.id,
                       video_id=data.get("video_id"), title=data.get("title"))


async def _submit_jobs(message: Message, url: str, ranges, db_user, *, user_tg: int,
                       video_id: int | None = None, title: str | None = None):
    try:
        jobs = await asyncio.to_thread(
            create_jobs, url, ranges, user_id=db_user.id if db_user else None, user_key=f"tg:{user_tg}",
            via="bot", chat_id=message.chat.id, video_id=video_id, title=title, enqueue=False,
        )
    except AppError as e:
        await message.answer(f"⚠️ {presenter.esc(e.user_message)}")
        return
    for job in jobs:
        status = await message.answer(presenter.job_status_text(job, "queued"))
        job.message_id = status.message_id
        await asyncio.to_thread(repo.update_job, job.id, message_id=status.message_id)
        try:
            await asyncio.to_thread(enqueue_job, job.id)
        except Exception:
            log.exception("Navbatga qo'yib bo'lmadi: %s", job.id)
            await asyncio.to_thread(repo.update_job, job.id, status="failed", error_code="QUEUE",
                                    error_message="Navbat tizimi ishlamayapti")
            await _safe_edit(status, "❌ Navbat tizimi vaqtincha ishlamayapti. Birozdan keyin urinib ko'ring.")


# ====================================================================== mening fayllarim
@router.message(Command("myclips"))
async def cmd_myclips(message: Message, state: FSMContext, db_user=None):
    await state.clear()
    if db_user is None:
        await message.answer("Ma'lumotlar bazasi vaqtincha ishlamayapti.")
        return
    jobs = await asyncio.to_thread(repo.list_jobs, user_id=db_user.id, limit=15)
    await message.answer(presenter.my_jobs_text(jobs, get_settings().public_base_url.rstrip("/")))


# ====================================================================== admin
@router.message(Command("stats"))
async def cmd_stats(message: Message):
    if not is_admin(message.from_user.id):
        return
    st = await asyncio.to_thread(repo.stats, 24)
    q = await asyncio.to_thread(queue_lengths)
    jobs = st["jobs_by_status_window"]
    errors = ", ".join(f"{k}: {v}" for k, v in st["errors_by_code_window"].items()) or "yo'q"
    await message.answer(
        "📊 <b>Statistika (24 soat)</b>\n"
        f"👥 Foydalanuvchilar: {st['users_total']} (faol: {st['users_active_window']})\n"
        f"🔎 Qidiruvlar: {st['searches_window']} · o'rtacha {st['avg_search_seconds_window'] or '—'} s\n"
        f"🎬 Vazifalar: {st['jobs_window']} · tayyor {jobs.get('done', 0)} · xato {jobs.get('failed', 0)} · "
        f"faol {st['jobs_active']}\n"
        f"⏱ O'rtacha kesish vaqti: {st['avg_job_seconds_window'] or '—'} s\n"
        f"💾 Yetkazilgan: {presenter.human_size(st['bytes_delivered_window'])}\n"
        f"📚 Indekslangan videolar: {st['videos_indexed']}\n"
        f"📥 Navbat: search={q.get('search')}, media={q.get('media')}\n"
        f"⚠️ Xatolar: {presenter.esc(errors)}"
    )


@router.message(Command("health"))
async def cmd_health(message: Message):
    if not is_admin(message.from_user.id):
        return
    h = await asyncio.to_thread(health, True)
    lines = [f"🩺 Umumiy holat: <b>{h['status']}</b>"]
    for name, c in h["checks"].items():
        lines.append(f"{'✅' if c.get('ok') else '❌'} {name}")
    await message.answer("\n".join(lines))


@router.message(Command("ban", "unban"))
async def cmd_ban(message: Message, command: CommandObject):
    if not is_admin(message.from_user.id):
        return
    if not command.args or not command.args.strip().lstrip("-").isdigit():
        await message.answer(f"Foydalanish: /{command.command} &lt;telegram_id&gt;")
        return
    ok = await asyncio.to_thread(repo.set_user_banned, int(command.args.strip()), command.command == "ban")
    await message.answer("✅ Bajarildi" if ok else "Foydalanuvchi topilmadi")


# ====================================================================== erkin matn
@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message, state: FSMContext, db_user=None):
    text = message.text.strip()
    if extract_urls(text):
        try:
            parsed = parse_user_message(text, max_ranges=get_settings().max_ranges_per_request)
        except AppError as e:
            await message.answer(f"⚠️ {presenter.esc(e.user_message)}")
            return
        if parsed.ranges:
            await _submit_jobs(message, parsed.url, parsed.ranges, db_user, user_tg=message.from_user.id)
            return
        await state.set_state(None)
        await state.update_data(url=parsed.url, video_id=None, title=None)
        kb = presenter.kb([[presenter.btn("✂️ Qismini kesish", data="ask_cut"),
                            presenter.btn("⬇️ To'liq yuklash", data="ask_full")]])
        await message.answer("🔗 Havola qabul qilindi. Nima qilamiz?", reply_markup=markup(kb))
        return
    await state.clear()
    await _start_search(message, text, db_user, user_tg=message.from_user.id)


@router.message()
async def on_other(message: Message):
    await message.answer("Mavzu (matn) yoki video havolasini yuboring. Yordam: /help")


# ====================================================================== yordamchi
async def _safe_edit(message: Message | None, text: str, kb: dict | None = None) -> None:
    if message is None:
        return
    try:
        await message.edit_text(text, reply_markup=markup(kb))
    except TelegramBadRequest as e:
        if "message is not modified" not in str(e):
            await message.answer(text, reply_markup=markup(kb))
