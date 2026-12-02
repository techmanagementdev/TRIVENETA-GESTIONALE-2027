"""
Database connection and session management
"""

from __future__ import annotations

import ipaddress
import logging
import os
import socket
import ssl
from typing import List, Optional
from urllib.parse import parse_qs, quote, urlencode, urlparse, urlunparse

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import declarative_base

from app.core.config import settings

logger = logging.getLogger(__name__)


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.split("%")[0])
        return True
    except ValueError:
        return False


def _rebuild_netloc(parsed, new_host: str) -> str:
    if parsed.username is not None:
        u = quote(parsed.username, safe="")
        if parsed.password is not None:
            auth = f"{u}:{quote(parsed.password, safe='')}@"
        else:
            auth = f"{u}@"
    else:
        auth = ""
    port = f":{parsed.port}" if parsed.port else ""
    return f"{auth}{new_host}{port}"


def _ssl_cloud_relaxed() -> ssl.SSLContext:
    """TLS to the server, but no cert hostname check (needed when connecting to an IPv4 literal)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _neon_endpoint_id(hostname: str) -> Optional[str]:
    """
    Neon compute id for ?options=endpoint=<id> when TLS SNI cannot carry the hostname
    (e.g. DATABASE_FORCE_IPV4). See https://neon.tech/sni
    """
    h = (hostname or "").lower()
    if ".neon.tech" not in h:
        return None
    if ".c-" in h:
        return h.split(".c-", 1)[0]
    parts = h.split(".")
    return parts[0] if parts else None


def parse_database_url(url: str, *, force_ipv4: bool = False):
    """
    Parse database URL and handle parameters for asyncpg.
    asyncpg doesn't support many psycopg2-style parameters (sslmode, channel_binding, etc.),
    so we need to:
    1. Extract and remove unsupported parameters from query string
    2. Convert sslmode to asyncpg's ssl parameter
    3. Return clean URL and connect_args
    """
    used_ipv4_workaround = False
    original_hostname = (urlparse(url).hostname or "").lower()

    if force_ipv4:
        p0 = urlparse(url)
        h, port = p0.hostname, p0.port or 5432
        if h and not _is_ip_literal(h):
            infos = socket.getaddrinfo(h, port, socket.AF_INET, socket.SOCK_STREAM)
            if not infos:
                raise RuntimeError(
                    f"DATABASE_FORCE_IPV4 is set but no IPv4 address was found for {h!r}"
                )
            ipv4 = infos[0][4][0]
            url = urlunparse(
                p0._replace(netloc=_rebuild_netloc(p0, ipv4))
            )
            used_ipv4_workaround = True
            logger.warning(
                "DATABASE_FORCE_IPV4: connecting to %s instead of %s (TLS without cert hostname verification)",
                ipv4,
                h,
            )

    parsed = urlparse(url)
    query_params = parse_qs(parsed.query)
    
    # Parameters that asyncpg doesn't support and should be removed from the URL
    # (some are mapped to connect_args first — see connect_timeout below).
    unsupported_params = [
        'sslmode',           # Use ssl context instead
        'channel_binding',    # Not supported by asyncpg
        'connect_timeout',    # Mapped to asyncpg connect() `timeout` (seconds)
        'application_name',  # Can be set via server_settings if needed
    ]
    
    # Extract sslmode if present (before removing it)
    sslmode = None
    if 'sslmode' in query_params:
        sslmode = query_params['sslmode'][0].lower()

    connect_timeout_sec = None
    if 'connect_timeout' in query_params:
        try:
            connect_timeout_sec = float(query_params['connect_timeout'][0])
        except (ValueError, TypeError):
            connect_timeout_sec = None

    # libpq `options` must not stay on the URL: SQLAlchemy passes query params as asyncpg.connect()
    # kwargs, and asyncpg does not accept `options=` as a keyword (only via server_settings / DSN).
    options_parts: List[str] = []
    if "options" in query_params:
        opt_val = query_params.pop("options")[-1].strip()
        if opt_val:
            options_parts.append(opt_val)
    
    # Remove all unsupported parameters
    for param in unsupported_params:
        if param in query_params:
            del query_params[param]

    # Neon transaction pooler + asyncpg: disable server-side prepared statement cache
    # (use original hostname — after DATABASE_FORCE_IPV4 the host in the URL is an IP)
    if "neon.tech" in original_hostname and "-pooler" in original_hostname:
        query_params.setdefault("prepared_statement_cache_size", ["0"])

    # Connecting by IPv4 drops TLS SNI; Neon then requires endpoint id (startup options)
    if used_ipv4_workaround:
        ep = _neon_endpoint_id(original_hostname)
        if ep:
            needle = f"endpoint={ep}"
            merged_existing = " ".join(options_parts)
            if needle not in merged_existing:
                options_parts.append(needle)
    
    # Rebuild query string without unsupported params
    # Keep only supported params if any remain
    new_query = urlencode(query_params, doseq=True) if query_params else ""
    new_parsed = parsed._replace(query=new_query)
    clean_url = urlunparse(new_parsed)
    
    # Convert postgresql:// to postgresql+asyncpg://
    if clean_url.startswith("postgresql://"):
        clean_url = clean_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    
    # Configure SSL for asyncpg
    connect_args = {}
    if sslmode:
        if sslmode in ['require', 'prefer', 'verify-ca', 'verify-full']:
            connect_args['ssl'] = (
                _ssl_cloud_relaxed()
                if used_ipv4_workaround
                else ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
            )
        elif sslmode == 'disable':
            connect_args['ssl'] = False
        # For 'allow', asyncpg defaults to trying SSL first, then non-SSL
    elif "neon.tech" in original_hostname or "supabase.co" in original_hostname:
        connect_args['ssl'] = (
            _ssl_cloud_relaxed()
            if used_ipv4_workaround
            else ssl.create_default_context(ssl.Purpose.SERVER_AUTH)
        )

    if connect_timeout_sec is not None and connect_timeout_sec > 0:
        connect_args['timeout'] = connect_timeout_sec

    if options_parts:
        connect_args["server_settings"] = {"options": " ".join(options_parts)}

    return clean_url, connect_args

# Parse database URL and extract SSL configuration
database_url, connect_args = parse_database_url(
    settings.DATABASE_URL, force_ipv4=settings.DATABASE_FORCE_IPV4
)

# Filter out any unsupported parameters that might have slipped through
# asyncpg only supports: host, port, user, password, database, ssl, command_timeout, server_settings
unsupported_connect_args = ['sslmode', 'channel_binding', 'connect_timeout']
filtered_connect_args = {k: v for k, v in connect_args.items() if k not in unsupported_connect_args}

if settings.DATABASE_CONNECT_TIMEOUT is not None:
    filtered_connect_args['timeout'] = float(settings.DATABASE_CONNECT_TIMEOUT)
elif (
    ('neon.tech' in settings.DATABASE_URL or 'supabase.co' in settings.DATABASE_URL)
    and 'timeout' not in filtered_connect_args
):
    # Longer than asyncpg default (60s): cold starts + TLS on slow paths
    filtered_connect_args['timeout'] = 120.0

engine = create_async_engine(
    database_url,
    connect_args=filtered_connect_args,
    echo=False,
    future=True,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20
)


# Some Neon pooled ("-pooler") endpoints reset search_path to empty on every new
# connection, ignoring both the database's default and asyncpg's server_settings
# (sent at startup). An explicit SET after connecting is the only thing that sticks.
@event.listens_for(engine.sync_engine, "connect")
def _set_search_path(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("SET search_path TO public")
    cursor.close()

AsyncSessionLocal = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False
)

Base = declarative_base()

async def get_db():
    """Dependency for getting database session"""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()

async def _run_migrations(conn) -> None:
    """Run lightweight additive migrations (ADD COLUMN IF NOT EXISTS)."""
    from sqlalchemy import text as _text

    migrations = [
        "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS profile_data JSONB",
        # Usage dashboard: capture stored object sizes for precise storage accounting
        "ALTER TABLE meetings ADD COLUMN IF NOT EXISTS audio_file_size BIGINT",
        "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS profile_photo_size BIGINT",
        "CREATE INDEX IF NOT EXISTS idx_ai_usage_events_user_created ON ai_usage_events(user_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_ai_usage_events_created ON ai_usage_events(created_at)",
        "CREATE INDEX IF NOT EXISTS idx_ai_usage_events_module ON ai_usage_events(module)",
        "CREATE INDEX IF NOT EXISTS idx_ai_usage_events_model ON ai_usage_events(model)",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS settings JSONB DEFAULT '{}'::jsonb",
        "CREATE INDEX IF NOT EXISTS idx_contacts_created_by ON contacts(created_by)",
        "CREATE INDEX IF NOT EXISTS idx_meetings_created_by ON meetings(created_by)",
        "CREATE INDEX IF NOT EXISTS idx_projects_owner_id ON projects(owner_id)",
        "CREATE INDEX IF NOT EXISTS idx_projects_created_by ON projects(created_by)",
        "CREATE INDEX IF NOT EXISTS idx_appointments_created_by ON appointments(created_by)",
        "ALTER TABLE google_calendar_connections ADD COLUMN IF NOT EXISTS granted_scopes TEXT",
        "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS geocode_status VARCHAR(32)",
        "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS geocode_error TEXT",
        "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS geocode_attempts INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS geocoded_at TIMESTAMPTZ",
        "ALTER TABLE contacts ADD COLUMN IF NOT EXISTS geocode_address_hash VARCHAR(64)",
        "CREATE INDEX IF NOT EXISTS idx_contacts_geocode_status ON contacts(geocode_status)",
        "CREATE TABLE IF NOT EXISTS schema_migrations (name VARCHAR(255) PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        "ALTER TABLE tags ADD COLUMN IF NOT EXISTS created_by UUID REFERENCES users(id)",
        "ALTER TABLE interest_groups ADD COLUMN IF NOT EXISTS created_by UUID REFERENCES users(id)",
        "CREATE INDEX IF NOT EXISTS idx_tags_created_by ON tags(created_by)",
        "CREATE INDEX IF NOT EXISTS idx_interest_groups_created_by ON interest_groups(created_by)",
        """
        CREATE TABLE IF NOT EXISTS user_tag_categories (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            value VARCHAR(100) NOT NULL,
            label VARCHAR(150) NOT NULL,
            is_default BOOLEAN NOT NULL DEFAULT FALSE,
            is_locked BOOLEAN NOT NULL DEFAULT FALSE,
            sort_order INTEGER NOT NULL DEFAULT 100,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_user_tag_categories_user_value UNIQUE (user_id, value)
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_user_tag_categories_user_id ON user_tag_categories(user_id)",
        """
        CREATE TABLE IF NOT EXISTS global_news_refresh (
            id INTEGER PRIMARY KEY DEFAULT 1,
            status VARCHAR(32) NOT NULL DEFAULT 'empty',
            error_message TEXT,
            categories_fetched JSONB NOT NULL DEFAULT '[]'::jsonb,
            request_count INTEGER NOT NULL DEFAULT 0,
            fetched_at TIMESTAMPTZ,
            expires_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT global_news_refresh_singleton CHECK (id = 1)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS global_news_items (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            external_id VARCHAR(512),
            title VARCHAR(1000) NOT NULL,
            url TEXT NOT NULL,
            source VARCHAR(255),
            image_url TEXT,
            summary TEXT,
            category VARCHAR(64),
            api_category VARCHAR(64),
            published_at TIMESTAMPTZ,
            fetched_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_global_news_items_url ON global_news_items(url)",
        "CREATE INDEX IF NOT EXISTS idx_global_news_items_category ON global_news_items(category)",
        "CREATE INDEX IF NOT EXISTS idx_global_news_items_published ON global_news_items(published_at DESC NULLS LAST)",
        """
        CREATE TABLE IF NOT EXISTS project_news_refresh (
            project_id UUID PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
            topic_query TEXT,
            categories JSONB NOT NULL DEFAULT '[]'::jsonb,
            status VARCHAR(32) NOT NULL DEFAULT 'empty',
            error_message TEXT,
            fetched_at TIMESTAMPTZ,
            expires_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS project_news_items (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            external_id VARCHAR(512),
            title VARCHAR(1000) NOT NULL,
            url TEXT NOT NULL,
            source VARCHAR(255),
            image_url TEXT,
            summary TEXT,
            category VARCHAR(64),
            published_at TIMESTAMPTZ,
            relevance_score DOUBLE PRECISION NOT NULL DEFAULT 0,
            is_featured BOOLEAN NOT NULL DEFAULT FALSE,
            rank_order INTEGER NOT NULL DEFAULT 0,
            fetched_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_project_news_items_project_rank ON project_news_items(project_id, rank_order ASC)",
        "CREATE INDEX IF NOT EXISTS idx_project_news_refresh_expires ON project_news_refresh(expires_at)",
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_project_news_items_project_url ON project_news_items(project_id, url)",
        "ALTER TABLE project_news_refresh ADD COLUMN IF NOT EXISTS categories JSONB NOT NULL DEFAULT '[]'::jsonb",
        "ALTER TABLE project_news_items ADD COLUMN IF NOT EXISTS category VARCHAR(64)",
        "CREATE INDEX IF NOT EXISTS idx_project_news_items_project_category ON project_news_items(project_id, category)",
        "ALTER TABLE global_news_items ADD COLUMN IF NOT EXISTS api_category VARCHAR(64)",
        "ALTER TABLE global_news_refresh ADD COLUMN IF NOT EXISTS categories_fetched JSONB NOT NULL DEFAULT '[]'::jsonb",
        "ALTER TABLE global_news_refresh ADD COLUMN IF NOT EXISTS request_count INTEGER NOT NULL DEFAULT 0",
        # Plaud OAuth: bind refresh to issuing client_id + surface reconnect after invalid_grant
        "ALTER TABLE plaud_connections ADD COLUMN IF NOT EXISTS oauth_client_id VARCHAR(255)",
        "ALTER TABLE plaud_connections ADD COLUMN IF NOT EXISTS oauth_needs_reconnect BOOLEAN NOT NULL DEFAULT FALSE",
        # Usage dashboard: per-day AI spend cap alongside the existing per-month cap
        "ALTER TABLE user_usage_limits ADD COLUMN IF NOT EXISTS daily_ai_cost_limit_usd NUMERIC(12, 4)",
    ]
    for sql in migrations:
        try:
            await conn.execute(_text(sql))
        except Exception as e:
            import logging as _log
            _log.getLogger(__name__).warning("Migration skipped (%s): %s", sql[:60], e)

    try:
        from app.services.tag_ig_scoping_migration import run_tag_ig_account_scoping

        await run_tag_ig_account_scoping(conn)
    except Exception as e:
        import logging as _log
        _log.getLogger(__name__).warning("tag_ig_account_scoping migration failed: %s", e)

    try:
        from app.services.category_cleanup import run_stale_interest_group_cleanup

        await run_stale_interest_group_cleanup(conn)
    except Exception as e:
        import logging as _log
        _log.getLogger(__name__).warning("stale interest group cleanup failed: %s", e)


async def init_db():
    """Initialize database (create tables if they don't exist)"""
    # Import all models to register them with Base
    from app.models import user, property, contact, meeting, tag, psychometric, webauthn, project, google_calendar, appointment_task_link, chatbot, plaud_connection, usage, project_news  # noqa: F401 — chatbot registers ContactChatSession; usage registers AiUsageEvent/UserUsageLimit; project_news registers cache tables

    try:
        async with engine.begin() as conn:
            # Try to create all tables
            # If tables already exist or user doesn't have permissions, this will fail gracefully
            await conn.run_sync(Base.metadata.create_all)
            # Run additive column migrations
            await _run_migrations(conn)
    except Exception as e:
        # If auto-creation fails (e.g., insufficient permissions or tables already exist),
        # that's okay - tables should be created manually using schema.sql
        import logging
        logging.warning(f"Could not auto-create tables: {e}")
        logging.info("If tables don't exist, please run: psql -U <user> -d <database> -f database/schema.sql")
