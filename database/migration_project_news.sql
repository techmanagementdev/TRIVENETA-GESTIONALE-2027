-- Migration: Shared daily global news cache + per-project prefs / ranking
-- RapidAPI is called once per day for a minimal category set (shared by all users).
-- UI / project endpoints read DB only — never call RapidAPI per user or per project.
--
-- Free-tier budget (≈50 req/month):
--   default 1 category × 1 refresh/day ≈ 30 requests/month.
--   Raise PROJECT_NEWS_GLOBAL_FETCH_CATEGORIES carefully (each id ≈ +30/month).

CREATE TABLE IF NOT EXISTS global_news_refresh (
    id                  INTEGER PRIMARY KEY DEFAULT 1,
    status              VARCHAR(32) NOT NULL DEFAULT 'empty',  -- empty | ok | error | disabled
    error_message       TEXT,
    categories_fetched  JSONB NOT NULL DEFAULT '[]'::jsonb,
    request_count       INTEGER NOT NULL DEFAULT 0,
    fetched_at          TIMESTAMP WITH TIME ZONE,
    expires_at          TIMESTAMP WITH TIME ZONE,
    updated_at          TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT global_news_refresh_singleton CHECK (id = 1)
);

CREATE TABLE IF NOT EXISTS global_news_items (
    id               UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    external_id      VARCHAR(512),
    title            VARCHAR(1000) NOT NULL,
    url              TEXT NOT NULL,
    source           VARCHAR(255),
    image_url        TEXT,
    summary          TEXT,
    category         VARCHAR(64),
    api_category     VARCHAR(64),
    published_at     TIMESTAMP WITH TIME ZONE,
    fetched_at       TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at       TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_global_news_items_url
    ON global_news_items(url);

CREATE INDEX IF NOT EXISTS idx_global_news_items_category
    ON global_news_items(category);

CREATE INDEX IF NOT EXISTS idx_global_news_items_published
    ON global_news_items(published_at DESC NULLS LAST);

CREATE TABLE IF NOT EXISTS project_news_refresh (
    project_id     UUID PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    topic_query    TEXT,
    categories     JSONB NOT NULL DEFAULT '[]'::jsonb,
    status         VARCHAR(32) NOT NULL DEFAULT 'empty',  -- empty | ok | error | disabled
    error_message  TEXT,
    fetched_at     TIMESTAMP WITH TIME ZONE,
    expires_at     TIMESTAMP WITH TIME ZONE,
    updated_at     TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS project_news_items (
    id               UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    project_id       UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    external_id      VARCHAR(512),
    title            VARCHAR(1000) NOT NULL,
    url              TEXT NOT NULL,
    source           VARCHAR(255),
    image_url        TEXT,
    summary          TEXT,
    category         VARCHAR(64),
    published_at     TIMESTAMP WITH TIME ZONE,
    relevance_score  DOUBLE PRECISION NOT NULL DEFAULT 0,
    is_featured      BOOLEAN NOT NULL DEFAULT FALSE,
    rank_order       INTEGER NOT NULL DEFAULT 0,
    fetched_at       TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at       TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_project_news_items_project_rank
    ON project_news_items(project_id, rank_order ASC);

CREATE INDEX IF NOT EXISTS idx_project_news_refresh_expires
    ON project_news_refresh(expires_at);

CREATE UNIQUE INDEX IF NOT EXISTS uq_project_news_items_project_url
    ON project_news_items(project_id, url);

ALTER TABLE project_news_refresh
    ADD COLUMN IF NOT EXISTS categories JSONB NOT NULL DEFAULT '[]'::jsonb;

ALTER TABLE project_news_items
    ADD COLUMN IF NOT EXISTS category VARCHAR(64);

CREATE INDEX IF NOT EXISTS idx_project_news_items_project_category
    ON project_news_items(project_id, category);
