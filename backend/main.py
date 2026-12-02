"""
OSINT HUMINT - FastAPI Backend
Main application entry point
"""

# Load environment variables FIRST, before any other imports
# This ensures that modules that read env vars at import time (like photo_upload.py)
# will have access to the .env file values 
from pathlib import Path

from dotenv import load_dotenv

_backend_dir = Path(__file__).resolve().parent
load_dotenv(_backend_dir / ".env")
load_dotenv()  # optional: cwd / parent .env for local overrides

from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from starlette.middleware.base import BaseHTTPMiddleware
from contextlib import asynccontextmanager
import asyncio
import logging
import os

from app.database import init_db, get_db, AsyncSessionLocal
from app.routers import (
    auth,
    real_estate,
    political,
    meetings,
    plaud,
    osint,
    psychometric,
    tags,
    maps,
    biometric,
    projects,
    project_news,
    google_calendar,
    contact,
    messaging,
    chatbot,
    knowledge_graph,
    contact_chat,
    admin_usage,
    usage_me,
)
from app.core.config import settings
from app.core.security import verify_token

security = HTTPBearer()
_log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup and shutdown events"""
    await init_db()
    try:
        from app.services.category_bootstrap import bootstrap_all_user_categories

        async with AsyncSessionLocal() as db:
            await bootstrap_all_user_categories(db)
    except Exception:
        _log.exception("user_tag_categories bootstrap failed")
    if settings.WHISPER_WARMUP_ON_STARTUP:
        from app.services.whisper_service import whisper_service

        async def _whisper_warmup() -> None:
            try:
                await asyncio.to_thread(whisper_service.load_model)
                _log.info("Whisper warmup finished (model cached in memory)")
            except Exception:
                _log.exception("Whisper warmup failed; first transcription will retry load")

        asyncio.create_task(_whisper_warmup())

    # Plaud sync is triggered by the frontend on page-load mount (POST /plaud/account/sync)
    # instead of a perpetual backend loop — that loop used to hit the DB on a timer 24/7,
    # which kept Neon compute awake and blocked autosuspend regardless of real usage.

    geocode_worker_task = None
    if settings.GEOCODE_WORKER_ENABLED:
        from app.services.contact_geocode import geocode_worker_loop

        geocode_worker_task = asyncio.create_task(
            geocode_worker_loop(batch_size=int(settings.GEOCODE_WORKER_BATCH_SIZE or 20))
        )

    project_news_task = None
    if getattr(settings, "PROJECT_NEWS_ENABLED", True):
        from app.services.project_news_service import project_news_worker_loop

        project_news_task = asyncio.create_task(
            project_news_worker_loop(
                interval_sec=float(getattr(settings, "PROJECT_NEWS_REFRESH_INTERVAL_SEC", 86400) or 86400)
            )
        )

    yield

    if geocode_worker_task is not None:
        geocode_worker_task.cancel()
    if project_news_task is not None:
        project_news_task.cancel()

app = FastAPI(
    title="OSINT HUMINT API",
    description="Secure platform for Real Estate Management and Political OSINT/HUMINT operations",
    version="1.0.0",
    lifespan=lifespan
)


class ProxySchemeMiddleware(BaseHTTPMiddleware):
    """
    Railway / Next rewrites often leave ASGI scope as http while the public URL is https.
    Starlette then emits 307 redirects with Location: http://... and browsers block that (mixed content).
    """

    async def dispatch(self, request, call_next):
        proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        if proto in ("https", "http"):
            request.scope["scheme"] = proto
        else:
            pub = (os.getenv("RAILWAY_PUBLIC_URL") or "").strip().lower()
            if pub.startswith("https://"):
                request.scope["scheme"] = "https"
        return await call_next(request)


class RelativeRedirectMiddleware(BaseHTTPMiddleware):
    """
    When the political app proxies /api → Railway, Starlette trailing-slash 307s often
    return absolute Location: https://…railway.app/…. The browser then leaves
    humint.digital and hits CORS. Rewrite those Locations to relative paths so the
    Next rewrite stays same-origin.
    """

    async def dispatch(self, request, call_next):
        response = await call_next(request)
        loc = response.headers.get("location")
        if not loc or not loc.startswith(("http://", "https://")):
            return response
        try:
            from urllib.parse import urlparse

            parsed = urlparse(loc)
            hosts = set()
            for env_key in (
                "RAILWAY_PUBLIC_URL",
                "PUBLIC_API_URL",
                "BACKEND_PUBLIC_URL",
                "NEXT_PUBLIC_API_URL",
            ):
                raw = (os.getenv(env_key) or "").strip().strip('"').strip("'")
                if not raw:
                    continue
                try:
                    u = urlparse(raw if "://" in raw else f"https://{raw}")
                    if u.netloc:
                        hosts.add(u.netloc.lower())
                except Exception:
                    pass
            # Hardcoded known API host (production Railway service)
            hosts.add("osint-backend-production-e0d3.up.railway.app")
            req_host = (request.headers.get("host") or "").split(",")[0].strip().lower()
            if req_host:
                hosts.add(req_host)

            if parsed.netloc.lower() in hosts:
                relative = parsed.path or "/"
                if parsed.query:
                    relative = f"{relative}?{parsed.query}"
                if parsed.fragment:
                    relative = f"{relative}#{parsed.fragment}"
                # MutableHeaders supports item assignment
                response.headers["location"] = relative
        except Exception:
            pass
        return response


# CORS Configuration
# Get CORS origins and ensure localhost:3001 is included
cors_origins = settings.cors_origins_list
# Add localhost:3001 if not already present (for development)
if "http://localhost:3001" not in cors_origins:
    cors_origins.append("http://localhost:3001")
if "http://127.0.0.1:3001" not in cors_origins:
    cors_origins.append("http://127.0.0.1:3001")

# Include Railway production origin if provided or known
railway_origin = os.getenv("RAILWAY_PUBLIC_URL") or "https://real-estate-production-0d89.up.railway.app"
if railway_origin and railway_origin not in cors_origins:
    cors_origins.append(railway_origin)

# Political / OSINT frontend (separate Railway service) — set POLITICAL_FRONTEND_ORIGIN or list in CORS_ORIGINS
_political = (os.getenv("POLITICAL_FRONTEND_ORIGIN") or os.getenv("OSINT_FRONTEND_ORIGIN") or "").strip()
if _political and _political not in cors_origins:
    cors_origins.append(_political.rstrip("/"))
for _extra in (os.getenv("ADDITIONAL_CORS_ORIGINS") or "").split(","):
    _o = _extra.strip().rstrip("/")
    if _o and _o not in cors_origins:
        cors_origins.append(_o)

# Known production frontend hosts (custom domain + Railway default). Env can still override/extend.
for _known in (
    "https://humint.digital",
    "https://www.humint.digital",
    "https://osint-production-3921.up.railway.app",
):
    if _known not in cors_origins:
        cors_origins.append(_known)

# Browsers treat http://localhost and http://127.0.0.1 as different hosts; allow any
# local dev port so mismatches between frontend URL and NEXT_PUBLIC_API_URL still get CORS headers.
_local_origin_regex = r"https?://(localhost|127\.0\.0\.1)(:\d+)?$"

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_origin_regex=_local_origin_regex,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Outermost: fix scheme + keep redirects relative for same-origin Next proxies.
app.add_middleware(RelativeRedirectMiddleware)
app.add_middleware(ProxySchemeMiddleware)

# Include routers
app.include_router(auth.router, prefix="/api/auth", tags=["Authentication"])
app.include_router(biometric.router, prefix="/api/biometric", tags=["Biometric Authentication"])
app.include_router(real_estate.router, prefix="/api/real-estate", tags=["Real Estate"])
app.include_router(political.router, prefix="/api/political", tags=["Political/OSINT"])
app.include_router(projects.router, prefix="/api/political", tags=["Projects/Phases/Tasks"])
app.include_router(project_news.router, prefix="/api/political", tags=["Project News"])
app.include_router(meetings.router, prefix="/api/meetings", tags=["Meetings"])
app.include_router(plaud.router, prefix="/api/plaud", tags=["Plaud"])
app.include_router(osint.router, prefix="/api/osint", tags=["OSINT"])
app.include_router(psychometric.router, prefix="/api/psychometric", tags=["Psychometric"])
app.include_router(tags.router, prefix="/api/tags", tags=["Tags"])
app.include_router(maps.router, prefix="/api/maps", tags=["Maps"])
app.include_router(contact.router, prefix="/api/contact", tags=["Contact"])
app.include_router(google_calendar.router, prefix="/api/google-calendar", tags=["Google Calendar"])
app.include_router(messaging.router, prefix="/api/messaging", tags=["Messaging"])
app.include_router(chatbot.router, prefix="/api/political", tags=["Chatbot"])
app.include_router(knowledge_graph.router, prefix="/api/political", tags=["Knowledge Graph"])
app.include_router(contact_chat.router, prefix="/api/political", tags=["Contact Chat"])
app.include_router(admin_usage.router, prefix="/api/admin/usage", tags=["Admin Usage"])
app.include_router(usage_me.router, prefix="/api/usage/me", tags=["My Usage"])

@app.get("/")
async def root():
    """Root endpoint"""
    return {
        "message": "OSINT HUMINT API",
        "version": "1.0.0",
        "status": "operational"
    }

@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {"status": "healthy"}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)



