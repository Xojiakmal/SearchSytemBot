import time
from datetime import datetime, timedelta, timezone

import pytest

from app.core import providers, search_service
from app.core.errors import SearchFailedError
from app.core.query_expander import build_query_plan
from app.db import catalog


def test_default_catalog_seeded():
    roots = catalog.list_directions()
    slugs = {d.slug for d in roots}
    assert {"ustachilik", "lifehack"} <= slugs
    children = {d.slug for d in catalog.list_directions("ustachilik")}
    assert {"santexnika", "elektrika", "payvandlash"} <= children
    kw = catalog.get_direction("santexnika").keywords_by_lang()
    assert {"en", "ru", "ja", "zh", "de"} <= set(kw)


@pytest.mark.parametrize("topic,slug", [
    ("ustachilik", "ustachilik"), ("Santexnika", "santexnika"), ("layfxak", "lifehack"),
    ("lifehack", "lifehack"), ("payvandlash", "payvandlash"),
])
def test_find_direction(topic, slug):
    assert catalog.find_direction(topic).slug == slug


def test_find_direction_none():
    assert catalog.find_direction("kvant fizikasi") is None


def test_add_and_delete_direction():
    d = catalog.add_direction("kulolchilik", "Kulolchilik", keywords={"en": ["pottery wheel"], "ja": "陶芸"},
                              parent_slug="ustachilik", icon="🏺")
    assert d.keywords_by_lang()["ja"] == ["陶芸"]
    assert d.keywords_by_lang()["uz"] == ["Kulolchilik"]  # uz kalit so'zi avtomatik qo'shiladi
    assert "kulolchilik" in {c.slug for c in catalog.list_directions("ustachilik")}
    with pytest.raises(ValueError):
        catalog.add_direction("kulolchilik", "Takror")
    assert catalog.delete_direction("kulolchilik")
    assert catalog.get_direction("kulolchilik") is None


def test_directions_due_for_crawl():
    due = {d.slug for d in catalog.directions_due_for_crawl()}
    assert "santexnika" in due
    catalog.mark_crawled("santexnika")
    assert "santexnika" not in {d.slug for d in catalog.directions_due_for_crawl()}
    later = datetime.now(timezone.utc) + timedelta(hours=25)
    assert "santexnika" in {d.slug for d in catalog.directions_due_for_crawl(later)}


def test_query_plan_from_catalog():
    plan = build_query_plan("santexnika", ["en", "ru", "ja", "zh", "uz"], use_llm=False)
    assert plan.direction_slug == "santexnika"
    langs = {q.lang for q in plan.queries}
    assert {"en", "ru", "ja", "zh", "uz"} <= langs
    assert any(q.source == "catalog" for q in plan.queries)
    assert plan.english_topic == "plumbing repair tutorial"


def test_query_plan_with_llm(monkeypatch):
    from app.core import query_expander as qe

    fake = qe._LLMPlan(english_topic="pottery", subtopics_uz=["Charx", "Sirlash"], per_language=[
        qe._LangQueries(lang="en", queries=["pottery wheel throwing", "ceramic glazing"]),
        qe._LangQueries(lang="ja", queries=["陶芸 ろくろ"]),
        qe._LangQueries(lang="xx", queries=["ignored"]),
    ])
    monkeypatch.setattr(qe, "expand_with_llm", lambda *a, **k: fake)
    plan = build_query_plan("kulolchilik san'ati", ["en", "ja", "uz"])
    texts = {(q.lang, q.text) for q in plan.queries}
    assert ("en", "pottery wheel throwing") in texts and ("ja", "陶芸 ろくろ") in texts
    assert not any(q.lang == "xx" for q in plan.queries)
    assert plan.subtopics == ["Charx", "Sirlash"] and "llm" in plan.sources


class _FakeProvider(providers.Provider):
    def __init__(self, name, items, languages=None, delay=0.0, fail=False):
        self.name, self._items, self.languages, self.delay, self.fail = name, items, languages, delay, fail
        self.calls = []

    def search(self, query, limit):
        self.calls.append(query)
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("boom")
        return [dict(it, position=i) for i, it in enumerate(self._items[:limit])]


def _item(platform, ext, title, views):
    return {"platform": platform, "external_id": ext, "url": f"https://{platform}.test/{ext}", "title": title,
            "view_count": views, "duration": 400, "needs_enrich": False}


def test_run_search_merges_and_ranks(monkeypatch):
    yt = _FakeProvider("youtube", [_item("youtube", "a", "Plumbing repair basics", 900_000),
                                   _item("youtube", "b", "Random vlog", 50)])
    bili = _FakeProvider("bilibili", [_item("bilibili", "z", "水管维修 教程", 30_000)], languages={"zh"})
    broken = _FakeProvider("dailymotion", [], fail=True)
    monkeypatch.setitem(providers.PROVIDERS, "youtube", yt)
    monkeypatch.setitem(providers.PROVIDERS, "bilibili", bili)
    monkeypatch.setitem(providers.PROVIDERS, "dailymotion", broken)
    out = search_service.run_search("santexnika", languages=["en", "zh", "ru"],
                                    platforms=["youtube", "bilibili", "dailymotion"], use_llm=False, enrich=False)
    keys = [(r["platform"], r["external_id"]) for r in out.results]
    assert ("youtube", "a") in keys and ("bilibili", "z") in keys
    top = out.results[0]
    assert top["external_id"] == "a"
    assert top["hits"] >= 2  # bir nechta tildagi so'rovda topilgan
    assert len(bili.calls) == 1  # bilibili faqat xitoycha so'rov uchun
    assert out.provider_stats["dailymotion"]["failed"] >= 1
    assert any("dailymotion" in e for e in out.errors)


def test_run_search_all_fail(monkeypatch):
    monkeypatch.setitem(providers.PROVIDERS, "youtube", _FakeProvider("youtube", [], fail=True))
    with pytest.raises(SearchFailedError):
        search_service.run_search("santexnika", languages=["en"], platforms=["youtube"], use_llm=False, enrich=False)
