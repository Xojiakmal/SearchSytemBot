"""Bot mantig'i va matn/tugma formatlash testlari (Telegram'ga ulanmasdan)."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from app.bot import handlers
from app.core import presenter
from app.db import repo


def _search_obj(n_platforms=4):
    return SimpleNamespace(id="12345678-1234-1234-1234-123456789012", topic="ustachilik <test>",
                           platforms=["youtube"] * n_platforms,
                           plan={"queries": [{"lang": "en"}, {"lang": "ja"}], "subtopics": ["Santexnika", "Elektr"]})


def _row(rank, vid):
    res = SimpleNamespace(rank=rank, score=88.4, query_lang="ja")
    v = SimpleNamespace(id=vid, platform="youtube", language="ja", duration=754, view_count=1_234_567, like_count=4321,
                        title="DIY & <repair>", url="https://youtu.be/x?a=1&b=2")
    return res, v


def test_results_page_format_and_callbacks():
    text, kb = presenter.search_results_page(_search_obj(), [_row(1, 10), _row(2, 11)], total=12, page=0)
    assert "«ustachilik &lt;test&gt;»" in text  # HTML xavfsiz
    assert "DIY &amp; &lt;repair&gt;" in text
    assert "🇯🇵 YouTube" in text and "⏱ 12:34" in text and "👁 1.2M" in text
    flat = [b for row in kb["inline_keyboard"] for b in row]
    datas = [b["callback_data"] for b in flat if "callback_data" in b]
    assert "cut:10" in datas and "dl:11" in datas
    assert any(d.startswith("pg:") and d.endswith(":1") for d in datas)
    assert all(len(d.encode()) <= 64 for d in datas)  # Telegram limiti


def test_last_page_has_no_next():
    _, kb = presenter.search_results_page(_search_obj(), [_row(11, 1)], total=11, page=2)
    datas = [b.get("callback_data") for b in kb["inline_keyboard"][-1]]
    assert not any(d and d.endswith(":3") for d in datas)
    assert any(d and d.endswith(":1") for d in datas)


def test_human_formatters():
    assert presenter.human_number(950) == "950"
    assert presenter.human_number(15_300) == "15.3K"
    assert presenter.human_number(2_000_000) == "2M"
    assert presenter.human_size(5 * 1024 * 1024) == "5.0 MB"
    assert presenter.progress_bar(50).startswith("▰▰▰▰▰▱")


def test_job_texts():
    job = SimpleNamespace(kind="clip", start_sec=80, end_sec=155, title="Video", clip_duration=75, file_size=1_048_576,
                          status="done", download_token="tok", source_url="https://x", error_message=None)
    assert "1:20–2:35" in presenter.job_status_text(job, "downloading", 40)
    assert "40%" in presenter.job_status_text(job, "downloading", 40)
    cap = presenter.job_done_caption(job, "http://h/files/tok")
    assert "Yuklab olish havolasi" in cap and "1.0 MB" in cap
    assert "yuklab olish" in presenter.my_jobs_text([job], "http://h")


# ---------------------------------------------------------------- handlerlar
class _Msg:
    """aiogram Message'ning testlar uchun soddalashtirilgan nusxasi."""

    _next_id = 100

    def __init__(self, text, user_id=777):
        self.text = text
        self.chat = SimpleNamespace(id=user_id)
        self.from_user = SimpleNamespace(id=user_id, first_name="Test")
        self.answers = []

    async def answer(self, text, reply_markup=None, **kw):
        _Msg._next_id += 1
        m = MagicMock()
        m.message_id = _Msg._next_id
        m.edit_text = AsyncMock()
        self.answers.append((text, reply_markup))
        return m


@pytest.fixture
def state():
    return FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=777, user_id=777))


@pytest.fixture
def db_user():
    return repo.upsert_telegram_user(777, "tester", "Test User", "uz")


@pytest.mark.asyncio
async def test_text_topic_starts_search(monkeypatch, state, db_user):
    calls = {}
    monkeypatch.setattr(handlers, "submit_search", lambda topic, **kw: calls.update(topic=topic, **kw))
    msg = _Msg("santexnika")
    await handlers.on_text(msg, state, db_user)
    assert calls["topic"] == "santexnika" and calls["source"] == "bot" and calls["chat_id"] == 777
    assert "qidirilmoqda" in msg.answers[0][0]


@pytest.mark.asyncio
async def test_link_with_range_creates_jobs(monkeypatch, state, db_user, fake_ytdlp):
    enqueued = []
    monkeypatch.setattr(handlers, "enqueue_job", enqueued.append)
    msg = _Msg("https://youtu.be/abc 0:01-0:03, 0:04-0:06")
    await handlers.on_text(msg, state, db_user)
    assert len(enqueued) == 2
    job = repo.get_job(enqueued[0])
    assert job.chat_id == 777 and job.message_id is not None and job.via == "bot"
    assert all("Navbatda" in a[0] for a in msg.answers)


@pytest.mark.asyncio
async def test_link_without_range_asks_then_accepts_range(monkeypatch, state, db_user, fake_ytdlp):
    enqueued = []
    monkeypatch.setattr(handlers, "enqueue_job", enqueued.append)
    msg = _Msg("https://youtu.be/abc")
    await handlers.on_text(msg, state, db_user)
    assert "Nima qilamiz" in msg.answers[0][0]
    assert (await state.get_data())["url"] == "https://youtu.be/abc"
    await state.set_state(handlers.Flow.waiting_range)
    bad = _Msg("bu vaqt emas")
    await handlers.on_range(bad, state, db_user)
    assert "⚠️" in bad.answers[0][0] and not enqueued
    good = _Msg("0:02-0:05")
    await handlers.on_range(good, state, db_user)
    assert len(enqueued) == 1
    job = repo.get_job(enqueued[0])
    assert (job.start_sec, job.end_sec, job.kind) == (2, 5, "clip")
    assert await state.get_state() is None


@pytest.mark.asyncio
async def test_invalid_range_in_link_message(state, db_user):
    msg = _Msg("https://youtu.be/abc 5:00-1:00")
    await handlers.on_text(msg, state, db_user)
    assert "⚠️" in msg.answers[0][0]


@pytest.mark.asyncio
async def test_bot_exits_cleanly_on_invalid_token(monkeypatch, settings):
    """Noto'g'ri token: bot aniq xabar bilan 0 kodida chiqadi (docker cheksiz qayta ishga tushirmaydi)."""
    from aiogram.exceptions import TelegramUnauthorizedError
    from aiogram.methods import GetMe

    from app.bot import main as bot_main

    async def unauthorized(self, *a, **k):
        raise TelegramUnauthorizedError(method=GetMe(), message="Unauthorized")

    monkeypatch.setattr(settings, "bot_token", "123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
    monkeypatch.setattr(bot_main.Bot, "get_me", unauthorized)
    with pytest.raises(SystemExit) as exc:
        await bot_main.main()
    assert exc.value.code == 0


@pytest.mark.asyncio
async def test_middleware_logs_and_blocks_via_update(caplog):
    """Middleware dp.update ga ulangan: Update ichidagi xabarni log qiladi va bloklanganga javob beradi."""
    import datetime
    import logging

    from aiogram.types import Chat, Message, Update, User

    from app.bot.middleware import UserMiddleware

    tg_user = User(id=4242, is_bot=False, first_name="Ali")
    msg = Message(message_id=1, date=datetime.datetime.now(), chat=Chat(id=4242, type="private"), from_user=tg_user, text="santexnika")
    upd = Update(update_id=1, message=msg)
    mw, seen = UserMiddleware(), []

    async def handler(event, data):
        seen.append(data["db_user"].telegram_id)

    with caplog.at_level(logging.INFO, logger="app.bot"):
        await mw(handler, upd, {"event_from_user": tg_user})
    assert seen == [4242]
    assert any("msg from=4242: santexnika" in r.getMessage() for r in caplog.records)

    repo.set_user_banned(4242, True)
    answered = []

    async def fake_answer(self, text, **kw):
        answered.append(text)

    import unittest.mock
    with unittest.mock.patch.object(Message, "answer", fake_answer):
        await mw(handler, upd, {"event_from_user": tg_user})
    assert seen == [4242] and answered == ["⛔ Siz bloklangansiz."]
    repo.set_user_banned(4242, False)


def test_telegram_url_rules():
    """Telegram localhost/xususiy manzilli URL-tugmani rad etadi — biz ham ularni tugma qilmaymiz."""
    assert not presenter.telegram_url_ok("http://localhost:8000/files/x")
    assert not presenter.telegram_url_ok("http://127.0.0.1:8000/files/x")
    assert not presenter.telegram_url_ok("http://192.168.1.5/files/x")
    assert not presenter.telegram_url_ok("ftp://example.com/x")
    assert presenter.telegram_url_ok("https://clips.example.com/files/x")
    assert presenter.telegram_url_ok("http://8.8.8.8/files/x")

    assert presenter.download_kb("http://localhost:8000/files/x") is None
    assert presenter.download_kb("https://clips.example.com/files/x")["inline_keyboard"][0][0]["url"].startswith("https://")
    assert "<code>http://localhost:8000/files/x</code>" in presenter.link_html("http://localhost:8000/files/x", "Yuklab olish")
    assert '<a href="https://e.com/f">Yuklab olish</a>' == presenter.link_html("https://e.com/f", "Yuklab olish")


def test_deliver_falls_back_to_plain_link(tmp_path, monkeypatch):
    """Telegram tugmali xabarni rad etsa, havola tugmasiz matn bilan baribir yetkaziladi."""
    from app.core.media_service import MediaResult
    from app.core.notifier import TelegramError
    from app.worker import tasks

    calls = []

    class FakeNotifier:
        enabled = True

        def send_message(self, chat_id, text, reply_markup=None, reply_to=None):
            calls.append(reply_markup)
            if reply_markup is not None:
                raise TelegramError("Bad Request: inline keyboard button URL is invalid", 400)
            return 1

        def send_video(self, *a, **kw):
            raise TelegramError("Request Entity Too Large", 413)

        def edit_message(self, *a, **kw):
            return False

        def delete_message(self, *a, **kw):
            pass

    monkeypatch.setattr(tasks, "get_notifier", lambda: FakeNotifier())
    monkeypatch.setattr(presenter, "telegram_url_ok", lambda url: True)  # tugma bilan urinib ko'rilsin
    user = repo.upsert_telegram_user(777, "u", "U", "uz")
    job = repo.create_job(user_id=user.id, chat_id=777, source_url="https://www.youtube.com/watch?v=x",
                          kind="full", via="bot")
    clip = tmp_path / "a.mp4"
    clip.write_bytes(b"0" * 10)
    res = MediaResult(path=clip, file_name="a.mp4", size=10, duration=5.0, title="T", platform="youtube",
                      source_duration=5.0, width=640, height=360, telegram_path=clip)
    tasks._deliver(repo.get_job(job.id), res)
    assert calls[-1] is None and len(calls) == 2
    kinds = [e.kind for e in repo.list_events(limit=10)]
    assert "delivery_failed" in kinds and "delivered" in kinds
