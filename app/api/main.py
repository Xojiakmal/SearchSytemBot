"""FastAPI backend: REST API, fayl havolalari, monitoring va admin panel.

Ishga tushirish:  uvicorn app.api.main:app --host 0.0.0.0 --port 8000
"""

from __future__ import annotations

import hmac
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from app.config import get_settings
from app.core import monitoring
from app.core.errors import AppError
from app.core.presenter import PER_PAGE
from app.core.proxy import get_proxy_pool
from app.core.requests_service import create_jobs, parse_ranges_text, submit_search
from app.core.validators import TimeRange, format_ts, parse_timestamp
from app.db import catalog, repo
from app.db.models import Job, utcnow
from app.db.session import init_db
from app.logging_setup import setup_logging

log = logging.getLogger("app.api")
STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    setup_logging("api")
    init_db()
    log.info("API ishga tushdi")
    yield


app = FastAPI(
    title="SearchingSystem API",
    description="Ochiq manbalardan videolarni ko'p tilli qidirish va so'rov bo'yicha kesib berish tizimi",
    version="1.0.0",
    lifespan=lifespan,
)


# ------------------------------------------------------------------ xatolar va loglash
@app.exception_handler(AppError)
async def app_error_handler(_request: Request, exc: AppError):
    status = 429 if exc.code == "RATE_LIMITED" else 400
    return JSONResponse(status_code=status, content={"error": exc.to_dict()})


@app.middleware("http")
async def access_log(request: Request, call_next):
    started = time.monotonic()
    response = await call_next(request)
    if not request.url.path.startswith(("/metrics", "/health", "/admin/static")):
        log.info("%s %s -> %s (%.0f ms)", request.method, request.url.path, response.status_code,
                 (time.monotonic() - started) * 1000)
    return response


# ------------------------------------------------------------------ autentifikatsiya
def _client_key(request: Request, x_api_key: str | None) -> str:
    return f"api:{x_api_key[:12]}" if x_api_key else f"ip:{request.client.host if request.client else 'unknown'}"


def _is_admin_bearer(authorization: str | None) -> bool:
    s = get_settings()
    if not s.admin_token or not authorization or not authorization.lower().startswith("bearer "):
        return False
    return hmac.compare_digest(authorization[7:], s.admin_token)


def require_api_key(request: Request, x_api_key: str | None = Header(default=None),
                    authorization: str | None = Header(default=None)) -> str:
    keys = get_settings().api_keys
    if _is_admin_bearer(authorization):  # admin panel ham API'dan foydalana oladi
        return "admin"
    if keys and not any(hmac.compare_digest(x_api_key or "", k) for k in keys):
        raise HTTPException(status_code=401, detail="X-API-Key noto'g'ri yoki ko'rsatilmagan")
    return _client_key(request, x_api_key)


def require_admin(authorization: str | None = Header(default=None), token: str | None = Query(default=None)) -> None:
    s = get_settings()
    if not s.admin_token:
        if s.environment == "dev":
            return
        raise HTTPException(status_code=503, detail="ADMIN_TOKEN sozlanmagan")
    supplied = token or (authorization[7:] if authorization and authorization.lower().startswith("bearer ") else "")
    if not hmac.compare_digest(supplied or "", s.admin_token):
        raise HTTPException(status_code=401, detail="Admin token noto'g'ri")


# ------------------------------------------------------------------ sxemalar
class SearchIn(BaseModel):
    topic: str = Field(..., min_length=2, max_length=200, examples=["ustachilik"])
    languages: list[str] | None = Field(default=None, examples=[["en", "ru", "ja", "zh", "de"]])
    platforms: list[str] | None = Field(default=None, examples=[["youtube", "bilibili", "dailymotion"]])
    direction: str | None = Field(default=None, description="Katalogdagi yo'nalish slug'i")


class ClipIn(BaseModel):
    url: str = Field(..., examples=["https://www.youtube.com/watch?v=dQw4w9WgXcQ"])
    start: str | float | None = Field(default=None, examples=["1:20"])
    end: str | float | None = Field(default=None, examples=["2:35"])
    ranges: str | None = Field(default=None, description="Bir nechta oraliq: '0:10-0:40, 2:00-2:30'")


class DownloadIn(BaseModel):
    url: str


class DirectionIn(BaseModel):
    slug: str = Field(..., min_length=2, max_length=64)
    name: str = Field(..., min_length=2, max_length=128)
    keywords: dict[str, list[str] | str] = Field(default_factory=dict, examples=[{"en": ["pottery"], "ja": ["陶芸"]}])
    parent: str | None = None
    description: str | None = None
    icon: str | None = None
    auto_crawl: bool = True
    crawl_interval_hours: int = Field(default=24, ge=1, le=24 * 30)


def _abs(path: str) -> str:
    return f"{get_settings().public_base_url.rstrip('/')}{path}"


def job_to_dict(job: Job) -> dict[str, Any]:
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "progress": job.progress,
        "source_url": job.source_url,
        "title": job.title,
        "platform": job.platform,
        "start": job.start_sec,
        "end": job.end_sec,
        "range": f"{format_ts(job.start_sec or 0)}-{format_ts(job.end_sec)}" if job.kind == "clip" else None,
        "file_name": job.file_name,
        "file_size": job.file_size,
        "clip_duration": job.clip_duration,
        "download_url": _abs(f"/files/{job.download_token}") if job.status == "done" else None,
        "expires_at": job.expires_at.isoformat() if job.expires_at else None,
        "error": {"code": job.error_code, "message": job.error_message} if job.error_code else None,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "duration_ms": job.duration_ms,
    }


def search_to_dict(req, with_results: bool = True, offset: int = 0, limit: int = 30) -> dict[str, Any]:
    d = {
        "id": req.id,
        "topic": req.topic,
        "status": req.status,
        "direction": req.direction_slug,
        "languages": req.languages,
        "platforms": req.platforms,
        "result_count": req.result_count,
        "plan": req.plan,
        "error": {"code": req.error_code, "message": req.error_message} if req.error_code else None,
        "created_at": req.created_at.isoformat() if req.created_at else None,
        "duration_ms": req.duration_ms,
    }
    if with_results and req.status == "done":
        d["results"] = [
            {
                "rank": r.rank, "score": r.score, "query_lang": r.query_lang, "query": r.query_text,
                "score_details": r.score_details, "video_id": v.id, "platform": v.platform, "url": v.url,
                "title": v.title, "channel": v.channel, "duration": v.duration, "views": v.view_count,
                "likes": v.like_count, "upload_date": v.upload_date, "height": v.height, "thumbnail": v.thumbnail,
            }
            for r, v in repo.get_search_results(req.id, offset, limit)
        ]
    return d


# ------------------------------------------------------------------ qidiruv
@app.post("/api/search", status_code=202, tags=["search"])
def create_search(body: SearchIn, client: str = Depends(require_api_key)):
    direction = None
    if body.direction:
        direction = catalog.get_direction(body.direction)
        if direction is None:
            raise HTTPException(404, "Yo'nalish topilmadi")
    req = submit_search(body.topic, user_key=client, source="api", direction_slug=direction.slug if direction else None,
                        languages=body.languages, platforms=body.platforms)
    return {"id": req.id, "status": req.status, "status_url": _abs(f"/api/search/{req.id}")}


@app.get("/api/search/{search_id}", tags=["search"])
def get_search(search_id: str, offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100),
               _client: str = Depends(require_api_key)):
    req = repo.get_search(search_id)
    if req is None:
        raise HTTPException(404, "Qidiruv topilmadi")
    return search_to_dict(req, offset=offset, limit=limit)


@app.get("/api/searches", tags=["search"])
def list_searches(limit: int = Query(30, ge=1, le=200), _client: str = Depends(require_api_key)):
    return [search_to_dict(r, with_results=False) for r in repo.recent_searches(limit)]


@app.get("/api/library", tags=["search"])
def library(direction: str | None = None, limit: int = Query(30, ge=1, le=200), offset: int = Query(0, ge=0),
            _client: str = Depends(require_api_key)):
    """Avtomatik yig'ilgan (indekslangan) videolar — eng sifatlilari birinchi."""
    return [
        {"video_id": v.id, "platform": v.platform, "url": v.url, "title": v.title, "channel": v.channel,
         "duration": v.duration, "views": v.view_count, "likes": v.like_count, "score": v.quality_score,
         "direction": v.direction_slug, "language": v.language}
        for v in repo.library_videos(direction, limit, offset)
    ]


# ------------------------------------------------------------------ kesish / yuklash
def _ranges_from_body(body: ClipIn) -> list[TimeRange]:
    if body.ranges:
        return parse_ranges_text(body.ranges)
    if body.start is None:
        raise HTTPException(422, "start yoki ranges ko'rsatilishi kerak")
    start = parse_timestamp(str(body.start))
    end = parse_timestamp(str(body.end)) if body.end not in (None, "", "end") else None
    return parse_ranges_text(f"{start}-{end if end is not None else 'end'}")


@app.post("/api/clips", status_code=202, tags=["jobs"])
def create_clips(body: ClipIn, client: str = Depends(require_api_key)):
    ranges = _ranges_from_body(body)
    jobs = create_jobs(body.url, ranges, user_key=client, via="api")
    return {"jobs": [job_to_dict(j) for j in jobs]}


@app.post("/api/downloads", status_code=202, tags=["jobs"])
def create_download(body: DownloadIn, client: str = Depends(require_api_key)):
    jobs = create_jobs(body.url, None, user_key=client, via="api")
    return {"jobs": [job_to_dict(j) for j in jobs]}


@app.get("/api/jobs/{job_id}", tags=["jobs"])
def get_job(job_id: str, _client: str = Depends(require_api_key)):
    job = repo.get_job(job_id)
    if job is None:
        raise HTTPException(404, "Vazifa topilmadi")
    return job_to_dict(job)


@app.get("/api/jobs", tags=["jobs"])
def list_jobs(status: str | None = None, limit: int = Query(50, ge=1, le=500), _client: str = Depends(require_api_key)):
    """Tayyor kesilgan fayllar va vazifalar ro'yxati."""
    return [job_to_dict(j) for j in repo.list_jobs(status=status, limit=limit)]


@app.get("/files/{token}", tags=["files"])
def download_file(token: str):
    job = repo.get_job_by_token(token)
    if job is None or job.status not in ("done", "uploading") or not job.output_path:
        raise HTTPException(404, "Fayl topilmadi yoki muddati tugagan")
    if job.expires_at and job.expires_at.replace(tzinfo=job.expires_at.tzinfo or utcnow().tzinfo) < utcnow():
        raise HTTPException(410, "Fayl muddati tugagan")
    path = Path(job.output_path).resolve()
    out_root = get_settings().output_dir.resolve()
    if out_root not in path.parents or not path.exists():
        raise HTTPException(404, "Fayl topilmadi")
    return FileResponse(path, media_type="video/mp4", filename=job.file_name or path.name)


# ------------------------------------------------------------------ katalog
@app.get("/api/catalog", tags=["catalog"])
def get_catalog(_client: str = Depends(require_api_key)):
    return catalog.catalog_tree(only_active=False)


@app.post("/api/catalog", status_code=201, tags=["catalog"], dependencies=[Depends(require_admin)])
def add_direction(body: DirectionIn):
    try:
        d = catalog.add_direction(body.slug, body.name, keywords=body.keywords, parent_slug=body.parent,
                                  description=body.description, icon=body.icon, auto_crawl=body.auto_crawl,
                                  crawl_interval_hours=body.crawl_interval_hours)
    except ValueError as e:
        raise HTTPException(400, str(e))
    repo.add_event("catalog_added", f"Yo'nalish qo'shildi: {d.slug}")
    return d.to_dict()


@app.delete("/api/catalog/{slug}", tags=["catalog"], dependencies=[Depends(require_admin)])
def delete_direction(slug: str):
    if not catalog.delete_direction(slug):
        raise HTTPException(404, "Yo'nalish topilmadi")
    repo.add_event("catalog_deleted", f"Yo'nalish o'chirildi: {slug}")
    return {"deleted": slug}


@app.post("/api/catalog/{slug}/crawl", status_code=202, tags=["catalog"], dependencies=[Depends(require_admin)])
def crawl_direction(slug: str):
    d = catalog.get_direction(slug)
    if d is None:
        raise HTTPException(404, "Yo'nalish topilmadi")
    topic = (d.keywords_by_lang().get("uz") or [d.name])[0]
    req = submit_search(topic, source="crawler", direction_slug=d.slug)
    catalog.mark_crawled(d.slug)
    return {"search_id": req.id}


# ------------------------------------------------------------------ monitoring
@app.get("/health", tags=["monitoring"])
def health(workers: bool = False):
    h = monitoring.health(check_workers=workers)
    return JSONResponse(status_code=200 if h["status"] != "fail" else 503, content=h)


@app.get("/metrics", tags=["monitoring"])
def metrics():
    body, ctype = monitoring.render_metrics()
    return Response(content=body, media_type=ctype)


@app.get("/api/admin/stats", tags=["admin"], dependencies=[Depends(require_admin)])
def admin_stats(hours: int = Query(24, ge=1, le=24 * 30)):
    return {
        "stats": repo.stats(window_hours=hours),
        "system": monitoring.system_stats(),
        "queues": monitoring.queue_lengths(),
        "workers": monitoring.worker_status(),
        "health": monitoring.health(),
        "proxies": get_proxy_pool().snapshot(),
        "history": [
            {"ts": s.ts.isoformat(), "cpu": s.cpu_percent, "mem": s.mem_percent, "disk": s.disk_percent,
             "queue_search": s.queue_search, "queue_media": s.queue_media, "active": s.active_jobs}
            for s in repo.recent_snapshots(180)
        ],
    }


@app.get("/api/admin/events", tags=["admin"], dependencies=[Depends(require_admin)])
def admin_events(limit: int = Query(100, ge=1, le=1000), level: str | None = None, kind: str | None = None):
    return [
        {"id": e.id, "ts": e.ts.isoformat(), "level": e.level, "kind": e.kind, "message": e.message,
         "job_id": e.job_id, "search_id": e.search_id, "user_id": e.user_id, "data": e.data}
        for e in repo.list_events(limit, level, kind)
    ]


@app.get("/api/admin/jobs", tags=["admin"], dependencies=[Depends(require_admin)])
def admin_jobs(status: str | None = None, limit: int = Query(100, ge=1, le=500)):
    return [job_to_dict(j) for j in repo.list_jobs(status=status, limit=limit)]


@app.get("/api/admin/searches", tags=["admin"], dependencies=[Depends(require_admin)])
def admin_searches(limit: int = Query(50, ge=1, le=200)):
    return [search_to_dict(r, with_results=False) for r in repo.recent_searches(limit)]


@app.get("/admin", response_class=HTMLResponse, include_in_schema=False)
def admin_panel():
    return HTMLResponse((STATIC_DIR / "admin.html").read_text(encoding="utf-8"))


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def web_panel():
    """Foydalanuvchilar uchun veb-panel: qidiruv, kesish, yuklab olish."""
    return HTMLResponse((STATIC_DIR / "index.html").read_text(encoding="utf-8"))


@app.get("/api", include_in_schema=False)
def api_info():
    return {"name": "SearchingSystem", "web": "/", "docs": "/docs", "admin": "/admin", "health": "/health", "per_page": PER_PAGE}
