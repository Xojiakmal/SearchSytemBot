"""To'liq oqim: API -> navbat (eager Celery) -> yuklash/kesish -> fayl havolasi."""

import pytest
from fastapi.testclient import TestClient

from app.api.main import app
from app.core import media_service, search_service
from app.core.errors import PrivateVideoError, RangeOutOfBoundsError
from app.core.query_expander import QueryPlan, SearchQuery
from app.db import repo

ADMIN = {"Authorization": "Bearer test-admin-token"}


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def test_process_media_clip(fake_ytdlp, settings):
    res = media_service.process_media("job-clip-1", "https://youtu.be/abc", kind="clip", start=2, end=6)
    assert res.duration == pytest.approx(4, abs=0.15)
    assert res.path.exists() and res.path.parent == settings.output_dir / "job-clip-1"
    assert "[0.02-0.06]" in res.file_name
    assert fake_ytdlp["download"] == [(2.0, 6.0)]  # faqat kerakli bo'lim yuklandi
    assert not (settings.download_dir / "job-clip-1").exists()  # vaqtinchalik fayllar tozalandi


def test_process_media_range_out_of_bounds(fake_ytdlp):
    with pytest.raises(RangeOutOfBoundsError):
        media_service.process_media("job-oob", "https://youtu.be/abc", kind="clip", start=50, end=60)


def test_process_media_fallback_to_full_download(fake_ytdlp, monkeypatch, sample_video):
    from app.core import ytdlp_client
    from app.core.errors import DownloadFailedError

    real = ytdlp_client.download

    def flaky(url, out_dir, *, basename, section=None, **kw):
        if section:
            raise DownloadFailedError(detail="ffmpeg section failed")
        return real(url, out_dir, basename=basename, section=None, **kw)

    monkeypatch.setattr(ytdlp_client, "download", flaky)
    res = media_service.process_media("job-fallback", "https://youtu.be/abc", kind="clip", start=1, end=4)
    assert res.duration == pytest.approx(3, abs=0.15)


def test_process_media_fatal_error_not_retried(fake_ytdlp, monkeypatch):
    from app.core import ytdlp_client

    def private(*a, **k):
        raise PrivateVideoError()

    monkeypatch.setattr(ytdlp_client, "download", private)
    with pytest.raises(PrivateVideoError):
        media_service.process_media("job-private", "https://youtu.be/abc", kind="clip", start=1, end=3)


def test_api_clip_flow_end_to_end(client, fake_ytdlp):
    r = client.post("/api/clips", json={"url": "https://youtu.be/abc", "ranges": "0:01-0:03, 0:05-0:09"})
    assert r.status_code == 202, r.text
    jobs = r.json()["jobs"]
    assert len(jobs) == 2
    for j in jobs:
        d = client.get(f"/api/jobs/{j['id']}").json()
        assert d["status"] == "done", d
        assert d["download_url"].startswith("http://testserver/files/")
        f = client.get(d["download_url"].replace("http://testserver", ""))
        assert f.status_code == 200 and f.headers["content-type"] == "video/mp4" and len(f.content) > 1000
    listing = client.get("/api/jobs?status=done").json()
    assert {j["id"] for j in jobs} <= {j["id"] for j in listing}


def test_api_full_download(client, fake_ytdlp):
    r = client.post("/api/downloads", json={"url": "https://youtu.be/abc"})
    assert r.status_code == 202
    job = client.get(f"/api/jobs/{r.json()['jobs'][0]['id']}").json()
    assert job["status"] == "done" and job["kind"] == "full"


def test_api_clip_validation_errors(client, fake_ytdlp):
    r = client.post("/api/clips", json={"url": "https://youtu.be/abc", "ranges": "2:00-1:00"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_RANGE"
    r = client.post("/api/clips", json={"url": "https://youtu.be/abc", "start": "0:00", "end": "45:00"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "CLIP_TOO_LONG"


def test_api_job_failure_is_reported(client, fake_ytdlp, monkeypatch):
    from app.core import ytdlp_client

    def unavailable(url):
        from app.core.errors import VideoUnavailableError
        raise VideoUnavailableError(detail="Video unavailable")

    monkeypatch.setattr(ytdlp_client, "extract_info", unavailable)
    r = client.post("/api/clips", json={"url": "https://youtu.be/gone", "start": 1, "end": 3})
    job = client.get(f"/api/jobs/{r.json()['jobs'][0]['id']}").json()
    assert job["status"] == "failed"
    assert job["error"]["code"] == "VIDEO_UNAVAILABLE"
    assert "mavjud emas" in job["error"]["message"]
    events = client.get("/api/admin/events?level=ERROR", headers=ADMIN).json()
    assert any(e["kind"] == "job_failed" and e["job_id"] == job["id"] for e in events)


def test_ssrf_blocked_via_api(client):
    r = client.post("/api/clips", json={"url": "http://127.0.0.1:6379/", "start": 1, "end": 3})
    assert r.status_code == 400 and r.json()["error"]["code"] == "FORBIDDEN_URL"


def test_api_search_flow(client, monkeypatch):
    plan = QueryPlan(topic="santexnika", queries=[SearchQuery("en", "plumbing repair", "catalog")],
                     direction_slug="santexnika", sources=["catalog"])
    results = [{"platform": "youtube", "external_id": f"v{i}", "url": f"https://youtu.be/v{i}",
                "title": f"Plumbing tip {i}", "view_count": 1000 * (10 - i), "duration": 300, "score": 90 - i,
                "query_lang": "en", "query_text": "plumbing repair", "score_details": {"relevance": 1}}
               for i in range(7)]
    monkeypatch.setattr(search_service, "run_search",
                        lambda *a, **k: search_service.SearchOutcome(plan, results, {"youtube": {"ok": 1}}, [], 1.2, 7))
    from app.worker import tasks

    monkeypatch.setattr(tasks, "run_search", search_service.run_search)
    r = client.post("/api/search", json={"topic": "santexnika"})
    assert r.status_code == 202
    d = client.get(f"/api/search/{r.json()['id']}").json()
    assert d["status"] == "done" and d["result_count"] == 7
    assert d["results"][0]["title"] == "Plumbing tip 0" and d["results"][0]["rank"] == 1
    assert d["plan"]["provider_stats"] == {"youtube": {"ok": 1}}
    lib = client.get("/api/library?direction=santexnika").json()
    assert len(lib) >= 7


def test_api_search_topic_validation(client):
    r = client.post("/api/search", json={"topic": "a"})
    assert r.status_code == 422


def test_catalog_admin_endpoints(client):
    assert client.post("/api/catalog", json={"slug": "test-dir", "name": "Test"}).status_code == 401
    r = client.post("/api/catalog", json={"slug": "test-dir", "name": "Test yo'nalish", "keywords": {"en": ["test"]}},
                    headers=ADMIN)
    assert r.status_code == 201, r.text
    tree = client.get("/api/catalog").json()
    assert any(d["slug"] == "test-dir" for d in tree)
    assert client.delete("/api/catalog/test-dir", headers=ADMIN).status_code == 200


def test_health_and_metrics(client):
    h = client.get("/health").json()
    assert h["checks"]["database"]["ok"] and h["checks"]["ffmpeg"]["ok"] and h["checks"]["catalog"]["ok"]
    m = client.get("/metrics")
    assert m.status_code == 200
    assert "searching_jobs_total" in m.text or "searching_jobs" in m.text
    assert "searching_system_cpu_percent" in m.text


def test_admin_stats_requires_token(client):
    assert client.get("/api/admin/stats").status_code == 401
    d = client.get("/api/admin/stats", headers=ADMIN).json()
    assert "stats" in d and "system" in d and "health" in d
    assert client.get("/admin").status_code == 200


def test_api_keys_enforced(client, monkeypatch, settings):
    monkeypatch.setattr(settings, "api_keys", ["secret-key"])
    assert client.get("/api/jobs").status_code == 401
    assert client.get("/api/jobs", headers={"X-API-Key": "secret-key"}).status_code == 200
    assert client.get("/api/jobs", headers=ADMIN).status_code == 200


def test_expired_file_and_cleanup(client, fake_ytdlp):
    from datetime import timedelta

    from app.db.models import utcnow
    from app.worker.tasks import cleanup_task

    r = client.post("/api/clips", json={"url": "https://youtu.be/abc", "start": 0, "end": 2})
    job_id = r.json()["jobs"][0]["id"]
    job = repo.get_job(job_id)
    repo.update_job(job_id, expires_at=utcnow() - timedelta(minutes=1))
    assert client.get(f"/files/{job.download_token}").status_code == 410
    out = cleanup_task()
    assert out["expired"] >= 1
    assert repo.get_job(job_id).status == "expired"
    assert client.get(f"/files/{job.download_token}").status_code == 404


def test_web_panel_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    for marker in ('id="searchForm"', 'id="cutForm"', "/api/search", "/api/clips", "/api/downloads", "/api/jobs/"):
        assert marker in r.text
    info = client.get("/api").json()
    assert info["web"] == "/" and info["admin"] == "/admin"
