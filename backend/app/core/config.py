"""
Application configuration
"""

from __future__ import annotations

from typing import List, Optional

try:
    from pydantic_settings import BaseSettings
except ImportError:  # pragma: no cover
    from pydantic import BaseSettings  # type: ignore


class Settings(BaseSettings):
    class Config:
        env_file = ".env"
        case_sensitive = True
        extra = "ignore"  # Ignore extra fields from .env that aren't in Settings
    
    # Database
    DATABASE_URL: str = "postgresql://osint_user:secure_password_change@localhost:5432/osint_db"
    # asyncpg connect timeout in seconds (optional; cloud defaults applied in database.py)
    DATABASE_CONNECT_TIMEOUT: Optional[float] = None
    # Resolve hostname to IPv4 and connect to that address (workaround when IPv6 hangs).
    # Uses TLS without certificate hostname verification (still encrypted). Prefer fixing the network.
    DATABASE_FORCE_IPV4: bool = False
    
    # Security
    SECRET_KEY: str = "change-this-secret-key-in-production"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    
    # CORS - Can be comma-separated string in .env or list
    CORS_ORIGINS: str = "http://localhost:3000,http://localhost:3001,http://localhost:3002"
    # Optional: political/OSINT frontend on Railway (also used for WebAuthn origin checks)
    POLITICAL_FRONTEND_ORIGIN: str = ""
    OSINT_FRONTEND_ORIGIN: str = ""
    ADDITIONAL_CORS_ORIGINS: str = ""
    
    @property
    def cors_origins_list(self) -> List[str]:
        """Parse CORS_ORIGINS string into list"""
        # Always include common localhost ports for development
        default_origins = [
            "http://localhost:3000",
            "http://localhost:3001", 
            "http://localhost:3002",
            "http://127.0.0.1:3000",
            "http://127.0.0.1:3001",
            "http://127.0.0.1:3002"
        ]
        
        if isinstance(self.CORS_ORIGINS, str):
            env_origins = [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]
            # Merge with defaults, removing duplicates
            all_origins = list(set(default_origins + env_origins))
        elif isinstance(self.CORS_ORIGINS, list):
            all_origins = list(set(default_origins + self.CORS_ORIGINS))
        else:
            all_origins = list(default_origins)

        extra: List[str] = []
        for raw in (self.POLITICAL_FRONTEND_ORIGIN, self.OSINT_FRONTEND_ORIGIN):
            o = (raw or "").strip().rstrip("/")
            if o:
                extra.append(o)
        for part in (self.ADDITIONAL_CORS_ORIGINS or "").split(","):
            o = part.strip().rstrip("/")
            if o:
                extra.append(o)
        if extra:
            all_origins = list(set(all_origins + extra))
        return all_origins
    
    # WebAuthn - Use same origins as CORS
    @property
    def webauthn_origins(self) -> List[str]:
        """Get allowed WebAuthn origins (same as CORS origins)"""
        return self.cors_origins_list

    # WebAuthn Relying Party configuration
    # RP ID must be your domain (no protocol), e.g. "example.com" or "app.up.railway.app"
    WEBAUTHN_RP_ID: Optional[str] = None
    WEBAUTHN_RP_NAME: str = "OSINT HUMINT"
    # Cap passkeys per user after successful WebAuthn step-up (oldest / least relevant dropped).
    WEBAUTHN_MAX_CREDENTIALS_PER_USER: int = 10
    # After password login: delete never-used passkey rows older than this many days (failed registrations).
    WEBAUTHN_STALE_UNUSED_CREDENTIAL_DAYS: int = 7
    # When True, authentication omits allowCredentials so the device can use synced discoverable passkeys
    # (fixes many "No passkeys available" cases on iOS/Android). Old non-discoverable passkeys require
    # "Clear server passkeys" once, then register again (new registrations use resident_key preferred).
    WEBAUTHN_DISCOVERABLE_LOGIN: bool = True
    
    # File Upload
    UPLOAD_DIR: str = "./uploads"
    RECORDINGS_DIR: str = "./recordings"
    MAX_FILE_SIZE: int = 100 * 1024 * 1024  # 100MB
    
    # Whisper (Free open-source version)
    # Models: tiny, base, small, medium, large, large-v2, large-v3
    # Larger models = better accuracy but slower
    # base is a good balance for most use cases
    WHISPER_MODEL: str = "base"
    # cpu | cuda — first transcription downloads weights once (~tens–100+ MB); cuda avoids slow FP32 on CPU.
    WHISPER_DEVICE: str = "cpu"
    # When True, download+load the model in a background thread at startup so stop-recording is not the first hit.
    WHISPER_WARMUP_ON_STARTUP: bool = False
    # When set (e.g. it), passed to transcribe() to skip language detection (slightly faster, fixed language).
    WHISPER_TRANSCRIBE_LANGUAGE: str = ""
    # Optional: clone https://github.com/MahmoudAshraf97/whisper-diarization and install its requirements
    # into the interpreter below. When unset, meetings use plain Whisper only (no speaker diarization).
    WHISPER_DIARIZATION_ROOT: str = ""
    # Python binary that has whisper-diarization deps (defaults to same venv as the API).
    WHISPER_DIARIZATION_PYTHON: str = ""
    WHISPER_DIARIZATION_DEVICE: str = "cpu"  # cuda or cpu
    # Diarizer in upstream repo: msdd | sortformer
    WHISPER_DIARIZER: str = "sortformer"
    # When True, skips Demucs vocal separation (faster, less VRAM; use for speech-only recordings).
    WHISPER_DIARIZATION_NO_STEM: bool = False
    WHISPER_DIARIZATION_BATCH_SIZE: int = 4
    # Passed to diarize.py --language (e.g. it). Empty = auto-detect.
    WHISPER_LANGUAGE: str = "it"
    WHISPER_DIARIZATION_TIMEOUT_SEC: int = 3600
    # Optional: neural speaker diarization (pyannote.audio). Set PYANNOTE_AUTH_TOKEN or HF_TOKEN;
    # accept model licenses on Hugging Face for pyannote/segmentation-3.0 and pyannote/speaker-diarization-3.1.
    PYANNOTE_AUTH_TOKEN: str = ""
    HF_TOKEN: str = ""
    HUGGINGFACE_HUB_TOKEN: str = ""
    PYANNOTE_DIARIZATION_ENABLED: bool = True
    PYANNOTE_DEVICE: str = "cpu"  # cuda when GPU is available
    # Meeting analysis AI provider: openrouter | ollama | auto
    MEETING_ANALYSIS_PROVIDER: str = "openrouter"
    # OpenRouter (recommended for hosted free-model failover).
    OPENROUTER_API_KEY: str = ""
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    # Ordered fallback list; use :free slugs to stay on free-tier models.
    OPENROUTER_MODEL_CANDIDATES: str = (
        "mistralai/mistral-7b-instruct:free,"
        "meta-llama/llama-3.1-8b-instruct:free,"
        "qwen/qwen-2.5-7b-instruct:free,"
        "google/gemma-2-9b-it:free"
    )
    OPENROUTER_SITE_URL: str = ""
    OPENROUTER_APP_NAME: str = "OSINT Meeting Analysis"
    # Separate model list for OSINT contact reports — prefers perplexity/sonar (real web search).
    # Set to empty string to fall back to OPENROUTER_MODEL_CANDIDATES.
    OSINT_REPORT_MODEL_CANDIDATES: str = (
        "perplexity/sonar,"
        "perplexity/sonar-pro,"
        "mistralai/mistral-7b-instruct:free,"
        "meta-llama/llama-3.1-8b-instruct:free"
    )

    # Free local LLM (Ollama) for meeting dashboard analysis.
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "mistral:latest"
    MEETING_ANALYSIS_ENABLE_AI: bool = True
    MEETING_ANALYSIS_TIMEOUT_SEC: int = 140
    
    # OSINT
    OSINT_API_KEY: str = ""
    # SpiderFoot (https://github.com/smicallef/spiderfoot) — optional external OSINT scanner.
    # Deploy separately: python3 ./sf.py -l 127.0.0.1:5001  OR  docker run -p 5001:5001 spiderfoot
    SPIDERFOOT_ENABLED: bool = True
    SPIDERFOOT_BASE_URL: str = "http://127.0.0.1:5001"
    SPIDERFOOT_USECASE: str = "passive"  # passive | investigate | footprint | all
    SPIDERFOOT_TIMEOUT_SEC: int = 180
    SPIDERFOOT_MAX_TARGETS: int = 2  # name + email/domain per enrichment run
    SPIDERFOOT_USERNAME: str = ""
    SPIDERFOOT_PASSWORD: str = ""
    # Tavily web search (https://tavily.com) — used sparingly for dossier research.
    # Advanced search = 2 credits; basic = 1 credit. Free tier ~1000 credits/month.
    TAVILY_API_KEY: str = ""
    TAVILY_MAX_SEARCHES_PER_RUN: int = 2
    TAVILY_SEARCH_DEPTH: str = "advanced"  # "basic" or "advanced"
    # OSINT enrichment can run 60–180s (web + 2× LLM). Proxy/load-balancer must allow this.
    OSINT_ENRICHMENT_TIMEOUT_SEC: int = 300
    
    # Email
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    
    # Monitoring
    SENTRY_DSN: str = ""

    # External integrations
    # Shared secret used to sign requests from external Site Planner
    SITE_PLANNER_SHARED_SECRET: str = ""

    # Geocoding preferences
    # Hint region appended to queries (useful to disambiguate localities in Italy)
    GEOCODING_REGION_HINT: Optional[str] = "Trentino-Alto Adige"
    # Background contact geocode worker (import / address change → pending → map).
    # Event-driven only — request_geocode_kick() wakes it on every real enqueue path
    # (see app/routers/political.py). No timer: the loop sleeps until kicked, so it
    # never polls Neon and never blocks compute autosuspend.
    GEOCODE_WORKER_ENABLED: bool = True
    GEOCODE_WORKER_BATCH_SIZE: int = 20

    # Google Calendar - Option 1: Service account (recommended, no OAuth)
    # Path to JSON key file, or use GOOGLE_SERVICE_ACCOUNT_JSON_STRING for raw JSON
    GOOGLE_SERVICE_ACCOUNT_JSON: str = ""
    GOOGLE_SERVICE_ACCOUNT_JSON_STRING: str = ""  # Raw JSON when file path not feasible (e.g. Docker)
    GOOGLE_CALENDAR_ID: str = ""  # Calendar ID - must be shared with SA email (e.g. xxx@group.calendar.google.com)
    # auto = use service account when configured, else per-user OAuth
    # oauth = never use service account (per-user calendars only)
    # service_account = service account only when configured
    GOOGLE_CALENDAR_MODE: str = "auto"

    # Google Calendar - Option 2: OAuth (per-user, requires consent)
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    GOOGLE_REDIRECT_URI: str = ""
    # Public backend base URL for hosted environments (e.g. Railway).
    # Used as fallback to build OAuth redirect URI when GOOGLE_REDIRECT_URI is not explicitly set.
    RAILWAY_PUBLIC_URL: str = ""
    GOOGLE_FRONTEND_SUCCESS_URL: str = "http://localhost:3001?google_calendar=connected"
    GOOGLE_FRONTEND_ERROR_URL: str = "http://localhost:3001?google_calendar=error"

    # Telegram Bot API (bulk messages to contacts that have telegram_chat_id)
    TELEGRAM_BOT_TOKEN: str = ""
    # Optional: bot username without @ (faster than getMe for telegram_invite_link / {{telegram_invite_link}})
    TELEGRAM_BOT_USERNAME: str = ""
    # Random secret segment for POST /api/messaging/telegram/webhook/{secret} (set Telegram webhook to this URL)
    TELEGRAM_WEBHOOK_SECRET: str = ""

    # Destructive operations
    PURGE_ENABLED: bool = False
    PURGE_CONFIRM_PHRASE: str = ""

    # ---------------------------------------------------------------------------
    # Plaud (https://docs.plaud.ai/) — meeting ASR, diarization, speaker embeddings
    # Embedded: CLIENT_ID + SECRET_KEY (auth/upload) + API_KEY (transcription)
    # Account sync (optional): PLAUD_ACCOUNT_TOKEN from web.plaud.ai session
    # ---------------------------------------------------------------------------
    PLAUD_ENABLED: bool = True
    # auto | on | off — when auto/on and Embedded credentials are set, Plaud replaces Whisper
    PLAUD_TRANSCRIPTION_MODE: str = "auto"
    PLAUD_CLIENT_ID: str = ""
    PLAUD_SECRET_KEY: str = ""
    PLAUD_API_KEY: str = ""
    # us | jp — only these regions are documented by Plaud; default US (platform-us.plaud.ai)
    PLAUD_REGION: str = "us"
    # Override region host if needed, e.g. https://platform-eu.plaud.ai/developer/api
    PLAUD_API_BASE: str = ""
    PLAUD_TRANSCRIBE_MODEL: str = "plaud-fast-whisper"
    PLAUD_TRANSCRIBE_LANGUAGE: str = "auto"
    PLAUD_DIARIZATION_ENABLED: bool = True
    PLAUD_RETURN_EMBEDDING: bool = True
    PLAUD_DECODE_SILENCE: bool = False
    PLAUD_POLL_INTERVAL_SEC: float = 3.0
    PLAUD_POLL_TIMEOUT_SEC: int = 900
    # Cosine similarity threshold for cross-meeting speaker → contact auto-match
    PLAUD_SPEAKER_MATCH_THRESHOLD: float = 0.72
    # When only a first name is mentioned and multiple contacts share it, AI must
    # reach this confidence (0–1) to link; otherwise abstain / provisional contact.
    PLAUD_FIRST_NAME_DISAMBIG_THRESHOLD: float = 0.78
    # Personal Plaud Note account (optional) — sync history + AI summaries
    PLAUD_ACCOUNT_TOKEN: str = ""
    PLAUD_ACCOUNT_API_BASE: str = "https://api.plaud.ai"
    # Sync is triggered by the frontend on page-load mount (POST /plaud/account/sync),
    # not a backend timer — no PLAUD_AUTO_SYNC_* loop.
    # OAuth via Plaud's MCP server (mcp.plaud.ai) — the only live, self-service
    # Plaud OAuth flow today (their separate "partner OAuth API" is private-beta/waitlist).
    PLAUD_OAUTH_REDIRECT_URI: str = ""
    # Optional: pin a pre-registered MCP OAuth client_id so authorize + callback
    # always use the same client across restarts / multiple workers.
    PLAUD_OAUTH_CLIENT_ID: str = ""

    # ---------------------------------------------------------------------------
    # Project news (RapidAPI Global Economy News / TrawlingWeb)
    # https://rapidapi.com/trw-trw-default/api/global-economy-news
    # GET /?category=<slug>&country=<iso> with x-rapidapi-host + x-rapidapi-key.
    # Shared daily cache: ONE global RapidAPI refresh/day for all users (not per
    # project). Free tier ≈50 req/month → default 1 category/day ≈30/month.
    # Italy + Europe: country=it + RAPIDAPI_GLOBAL_NEWS_QUERY keywords (no extra
    # requests). Never use country=eu (invalid). Secondary ISO countries cost
    # ≈+30 req/month each — skip on free tier.
    # ---------------------------------------------------------------------------
    PROJECT_NEWS_ENABLED: bool = True
    RAPIDAPI_KEY: str = ""
    # Host for the subscribed RapidAPI product (override only if listing differs).
    RAPIDAPI_GLOBAL_NEWS_HOST: str = "global-economy-news.p.rapidapi.com"
    # Default catalog id when no project text exists / fallback fetch category.
    RAPIDAPI_GLOBAL_NEWS_CATEGORY: str = "Economy"
    # Comma-separated catalog ids to fetch globally each day (deduped by API slug).
    # Each distinct RapidAPI slug = 1 HTTP request/day ≈ +30/month. Keep tiny.
    PROJECT_NEWS_GLOBAL_FETCH_CATEGORIES: str = "Economy"
    # Hard cap on RapidAPI HTTP calls per global refresh (budget guard).
    PROJECT_NEWS_MAX_DAILY_API_REQUESTS: int = 1
    # ISO country filter (lowercase), e.g. it | us | es — empty = API default.
    # RapidAPI has NO ``eu`` country — invalid values (eu/europe/…) fall back to it.
    RAPIDAPI_GLOBAL_NEWS_COUNTRY: str = "it"
    # Optional shared ``query`` on the daily RapidAPI call (same request, $0 extra).
    # Use for Italy+Europe coverage without a second country, e.g.:
    #   Italia OR Europe OR UE OR Eurozona OR European Union
    # Leave empty to rely on country=it only.
    RAPIDAPI_GLOBAL_NEWS_QUERY: str = "Italia OR Europe OR UE OR Eurozona"
    # Global + project ranked-cache TTL (hours). Default 24h = once/day.
    PROJECT_NEWS_CACHE_TTL_HOURS: float = 24.0
    # Background worker poll interval (seconds). Matches the 24h cache TTL — one
    # DB touch/RapidAPI check per day instead of hourly, so the loop doesn't keep
    # Neon compute awake between real refreshes.
    PROJECT_NEWS_REFRESH_INTERVAL_SEC: int = 86400
    PROJECT_NEWS_MAX_FETCH: int = 60
    PROJECT_NEWS_MAX_ITEMS: int = 24
    PROJECT_NEWS_REQUEST_TIMEOUT_SEC: float = 25.0
    # Article HTML fetch for og:image / twitter:image (not RapidAPI — per daily refresh).
    PROJECT_NEWS_PREVIEW_IMAGE_TIMEOUT_SEC: float = 8.0
    PROJECT_NEWS_PREVIEW_IMAGE_CONCURRENCY: int = 5

settings = Settings()
