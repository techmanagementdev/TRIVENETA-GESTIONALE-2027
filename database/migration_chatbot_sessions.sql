-- Migration: Chatbot session history
-- Stores per-user, per-project AI chat sessions with messages and summaries.
-- Messages stored as JSONB (same pattern as meeting_analysis.data).

CREATE TABLE IF NOT EXISTS chat_sessions (
    id          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    project_id  UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title       VARCHAR(120),                          -- first user message truncated
    summary     TEXT,                                  -- AI-generated session summary
    messages    JSONB NOT NULL DEFAULT '[]',           -- [{role, content}]
    turn_count  INTEGER NOT NULL DEFAULT 0,
    created_at  TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    ended_at    TIMESTAMP WITH TIME ZONE              -- set when session is closed/rotated
);

CREATE INDEX IF NOT EXISTS idx_chat_sessions_project_user
    ON chat_sessions(project_id, user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_chat_sessions_user
    ON chat_sessions(user_id, created_at DESC);
