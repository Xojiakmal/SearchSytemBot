"""Foydalanuvchiga ko'rsatiladigan matnlar va tugmalar (bot va worker uchun umumiy).

Tugmalar Telegram Bot API JSON formatida (dict) qaytariladi — aiogram ham, worker'dagi
oddiy HTTP klient ham bir xil ishlatadi.
"""

from __future__ import annotations

import html
import ipaddress
import math
from urllib.parse import urlsplit
from typing import Any

from app.core.validators import format_ts

PER_PAGE = 5

FLAGS = {"uz": "🇺🇿", "en": "🇬🇧", "ru": "🇷🇺", "tr": "🇹🇷", "ja": "🇯🇵", "zh": "🇨🇳", "de": "🇩🇪", "ko": "🇰🇷",
         "es": "🇪🇸", "fr": "🇫🇷", "ar": "🇸🇦", "hi": "🇮🇳", "pt": "🇵🇹", "it": "🇮🇹", "kk": "🇰🇿", "fa": "🇮🇷"}
PLATFORMS = {"youtube": "YouTube", "bilibili": "Bilibili", "dailymotion": "Dailymotion", "peertube": "PeerTube",
             "niconico": "Niconico"}

STAGES = {
    "queued": "⏳ Navbatda",
    "info": "🔍 Video tekshirilmoqda",
    "downloading": "⬇️ Yuklanmoqda",
    "cutting": "✂️ Kesilmoqda",
    "compressing": "🗜 Telegram uchun siqilmoqda",
    "uploading": "📤 Yuborilmoqda",
    "done": "✅ Tayyor",
    "failed": "❌ Xatolik",
}

HELP_TEXT = (
    "🎬 <b>Video qidirish va kesish boti</b>\n\n"
    "<b>1. Mavzu bo'yicha qidirish</b>\n"
    "Shunchaki mavzuni yozing, masalan: <code>ustachilik</code>, <code>layfxak</code>, <code>santexnika</code>.\n"
    "Bot butun internetdagi platformalardan (YouTube, Bilibili, Dailymotion, PeerTube) istalgan tilda "
    "(ingliz, rus, yapon, xitoy, nemis...) eng sifatli videolarni topib beradi.\n\n"
    "<b>2. Videoni kesish</b>\n"
    "Havola va vaqt oralig'ini yuboring:\n"
    "<code>https://youtu.be/xxxx 1:20-2:35</code>\n"
    "Bir nechta qism: <code>https://youtu.be/xxxx 0:10-0:40, 2:00-2:30</code>\n"
    "Oxirigacha: <code>https://youtu.be/xxxx 5:00-end</code>\n\n"
    "<b>3. To'liq yuklash</b>\n"
    "Faqat havolani yuboring va «To'liq yuklash» tugmasini bosing.\n\n"
    "<b>Buyruqlar</b>\n"
    "/catalog — yo'nalishlar katalogi\n"
    "/search &lt;mavzu&gt; — qidirish\n"
    "/myclips — mening fayllarim ro'yxati\n"
    "/help — yordam"
)

START_TEXT = (
    "Assalomu alaykum, {name}! 👋\n\n"
    "Men internetdagi videolarni <b>istalgan tilda va istalgan platformadan</b> topib, "
    "kerakli qismini kesib beraman.\n\n"
    "🔎 Mavzu yozing (masalan: <code>ustachilik</code>) yoki\n"
    "✂️ havola + vaqt yuboring (masalan: <code>https://youtu.be/xxxx 1:20-2:35</code>)\n\n"
    "Batafsil: /help"
)

ASK_RANGE_TEXT = (
    "✂️ Qaysi qismini kesay? Vaqt oralig'ini yuboring:\n"
    "<code>1:20-2:35</code> yoki <code>0:10-0:40, 2:00-2:30</code> yoki <code>5:00-end</code>"
)


def esc(text: Any) -> str:
    return html.escape(str(text or ""), quote=False)


def human_number(n: int | None) -> str:
    if n is None:
        return "—"
    for div, suf in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")):
        if n >= div:
            v = n / div
            return f"{v:.1f}{suf}".replace(".0", "") if v < 100 else f"{v:.0f}{suf}"
    return str(n)


def human_size(n: int | None) -> str:
    if not n:
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def progress_bar(pct: float | None, width: int = 10) -> str:
    if pct is None:
        return ""
    filled = int(round(max(0, min(100, pct)) / 100 * width))
    return "▰" * filled + "▱" * (width - filled) + f" {pct:.0f}%"



def telegram_url_ok(url: str | None) -> bool:
    """Telegram URL-tugma va matn havolasini faqat ommaviy http(s) manzil bo'lsa qabul qiladi (localhost — yo'q)."""
    try:
        parts = urlsplit(url or "")
        host = (parts.hostname or "").lower()
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified)
    except ValueError:
        pass
    return "." in host and not host.endswith((".local", ".localhost", ".internal", ".lan"))


def link_html(url: str, label: str) -> str:
    """Ommaviy manzil — bosiladigan havola; lokal manzil (masalan localhost) — nusxalash uchun matn."""
    if telegram_url_ok(url):
        return f"<a href=\"{esc(url)}\">{esc(label)}</a>"
    return f"{esc(label)}: <code>{esc(url)}</code>"


def kb(rows: list[list[dict]]) -> dict:
    return {"inline_keyboard": rows}


def btn(text: str, *, data: str | None = None, url: str | None = None) -> dict:
    b: dict[str, str] = {"text": text}
    if url:
        b["url"] = url
    else:
        b["callback_data"] = data or "noop"
    return b


# ------------------------------------------------------------------ qidiruv
def search_progress_text(topic: str, languages: int, platforms: int) -> str:
    return (f"🔎 <b>«{esc(topic)}»</b> bo'yicha qidirilmoqda...\n"
            f"🌐 {languages} til × {platforms} platforma. Odatda 20–40 soniya davom etadi.")


def search_results_page(search: Any, rows: list[tuple[Any, Any]], total: int, page: int) -> tuple[str, dict]:
    """`rows` — (SearchResult, Video) juftliklari (joriy sahifa uchun)."""
    pages = max(1, math.ceil(total / PER_PAGE))
    plan = search.plan or {}
    langs = {q.get("lang") for q in plan.get("queries", [])}
    head = (f"🔎 <b>«{esc(search.topic)}»</b> — {total} ta video topildi\n"
            f"🌐 {len(langs)} til, {len(search.platforms or [])} platforma · sahifa {page + 1}/{pages}")
    if plan.get("subtopics"):
        head += "\n🧩 Sohalar: " + ", ".join(esc(s) for s in plan["subtopics"][:6])
    lines = [head, ""]
    buttons: list[dict] = []
    for res, v in rows:
        flag = FLAGS.get(res.query_lang or v.language or "", "🌐")
        meta = [f"{flag} {PLATFORMS.get(v.platform, v.platform)}"]
        if v.duration:
            meta.append(f"⏱ {format_ts(v.duration)}")
        if v.view_count is not None:
            meta.append(f"👁 {human_number(v.view_count)}")
        if v.like_count:
            meta.append(f"👍 {human_number(v.like_count)}")
        meta.append(f"⭐ {res.score:.0f}")
        title = esc((v.title or "")[:90])
        lines.append(f"<b>{res.rank}.</b> <a href=\"{esc(v.url)}\">{title}</a>\n    " + " · ".join(meta))
        buttons += [btn(f"✂️ {res.rank}", data=f"cut:{v.id}"), btn(f"⬇️ {res.rank}", data=f"dl:{v.id}")]
    if not rows:
        lines.append("Hech narsa topilmadi. Boshqacha so'z bilan urinib ko'ring.")
    lines.append("\n✂️ — qismini kesish · ⬇️ — to'liq yuklash")
    keyboard = [buttons[i:i + 4] for i in range(0, len(buttons), 4)]
    nav = []
    if page > 0:
        nav.append(btn("◀️", data=f"pg:{search.id}:{page - 1}"))
    nav.append(btn(f"{page + 1}/{pages}", data="noop"))
    if page + 1 < pages:
        nav.append(btn("▶️", data=f"pg:{search.id}:{page + 1}"))
    keyboard.append(nav)
    return "\n".join(lines), kb(keyboard)


def search_failed_text(topic: str, message: str) -> str:
    return f"❌ <b>«{esc(topic)}»</b> bo'yicha qidiruv amalga oshmadi.\n{esc(message)}"


# ------------------------------------------------------------------ vazifalar (job)
def job_label(job: Any) -> str:
    if job.kind == "clip":
        end = format_ts(job.end_sec) if job.end_sec is not None else "oxiri"
        return f"✂️ {format_ts(job.start_sec or 0)}–{end}"
    return "⬇️ To'liq video"


def job_status_text(job: Any, stage: str, pct: float | None = None) -> str:
    title = f"\n🎞 {esc(job.title[:80])}" if getattr(job, "title", None) else ""
    bar = f"\n{progress_bar(pct)}" if pct is not None and stage in ("downloading", "cutting", "compressing") else ""
    return f"{STAGES.get(stage, stage)}: {job_label(job)}{title}{bar}"


def job_done_caption(job: Any, download_url: str) -> str:
    parts = [f"✅ <b>{esc((job.title or 'Video')[:150])}</b>", job_label(job)]
    if job.clip_duration:
        parts.append(f"⏱ {format_ts(job.clip_duration)} · 💾 {human_size(job.file_size)}")
    parts.append("🔗 " + link_html(download_url, "Yuklab olish havolasi"))
    return "\n".join(parts)


def job_link_only_text(job: Any, download_url: str, ttl_hours: int, limit_mb: int) -> str:
    return (f"✅ <b>{esc((job.title or 'Video')[:150])}</b>\n{job_label(job)}\n"
            f"💾 {human_size(job.file_size)} — Telegram orqali yuborish limiti ({limit_mb} MB) dan katta.\n"
            f"🔗 {link_html(download_url, 'Yuklab olish havolasi')} ({ttl_hours} soat amal qiladi)")


def job_failed_text(job: Any, message: str) -> str:
    return f"❌ {job_label(job)}\n{esc(message)}"


def download_kb(download_url: str) -> dict | None:
    """URL-tugma; Telegram rad etadigan (lokal) manzil uchun tugma qo'shilmaydi."""
    if not telegram_url_ok(download_url):
        return None
    return kb([[btn("🔗 Yuklab olish havolasi", url=download_url)]])


def my_jobs_text(jobs: list[Any], base_url: str) -> str:
    if not jobs:
        return "Sizda hali fayllar yo'q. Havola yuboring yoki mavzu bo'yicha qidiring."
    lines = ["📂 <b>Oxirgi fayllaringiz:</b>", ""]
    for i, j in enumerate(jobs, 1):
        status = STAGES.get(j.status, j.status)
        title = esc((j.title or j.source_url)[:60])
        line = f"{i}. {title}\n    {job_label(j)} · {status}"
        if j.status == "done":
            line += f" · {human_size(j.file_size)} · " + link_html(f"{base_url.rstrip('/')}/files/{j.download_token}", "yuklab olish")
        elif j.status == "failed" and j.error_message:
            line += f"\n    ⚠️ {esc(j.error_message[:120])}"
        lines.append(line)
    return "\n".join(lines)


# ------------------------------------------------------------------ katalog
def catalog_kb(directions: list[Any], parent_slug: str | None = None) -> dict:
    rows = []
    row: list[dict] = []
    for d in directions:
        row.append(btn(f"{d.icon or '📁'} {d.name}", data=f"cat:{d.slug}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    if parent_slug:
        rows.append([btn("🔎 Shu yo'nalishda qidirish", data=f"cats:{parent_slug}")])
        rows.append([btn("⬅️ Katalogga qaytish", data="catroot")])
    return kb(rows)


def catalog_text(direction: Any | None = None) -> str:
    if direction is None:
        return "📚 <b>Yo'nalishlar katalogi</b>\nYo'nalishni tanlang — bot shu soha bo'yicha butun internetdan videolar topadi."
    langs = ", ".join(sorted(direction.keywords_by_lang().keys()))
    return (f"{direction.icon or '📁'} <b>{esc(direction.name)}</b>\n{esc(direction.description or '')}\n"
            f"🌐 Kalit so'zlar tillari: {langs}\n\nSohani tanlang yoki butun yo'nalish bo'yicha qidiring.")
