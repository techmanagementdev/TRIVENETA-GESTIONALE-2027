-- =============================================================================
-- Google Calendar two-way sync
-- Run this in Neon SQL Editor or psql for an existing database.
-- Idempotent: safe to run multiple times (uses IF NOT EXISTS / ADD COLUMN IF NOT EXISTS where supported).
-- =============================================================================

-- 1. Google Calendar connections (one per user for political module)
CREATE TABLE IF NOT EXISTS google_calendar_connections (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    google_account_email VARCHAR(255),
    access_token TEXT,
    refresh_token TEXT NOT NULL,
    token_expiry TIMESTAMP WITH TIME ZONE,
    calendar_id VARCHAR(255) DEFAULT 'primary',
    sync_token TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id)
);

CREATE INDEX IF NOT EXISTS idx_google_calendar_connections_user ON google_calendar_connections(user_id);

-- 2. Add Google sync columns to appointments (for political appointments only)
-- Note: If your PostgreSQL is older, use separate ALTER statements without IF NOT EXISTS
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'appointments' AND column_name = 'google_event_id'
    ) THEN
        ALTER TABLE appointments ADD COLUMN google_event_id VARCHAR(255);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'appointments' AND column_name = 'google_calendar_id'
    ) THEN
        ALTER TABLE appointments ADD COLUMN google_calendar_id VARCHAR(255);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'appointments' AND column_name = 'google_etag'
    ) THEN
        ALTER TABLE appointments ADD COLUMN google_etag VARCHAR(255);
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'appointments' AND column_name = 'last_synced_at'
    ) THEN
        ALTER TABLE appointments ADD COLUMN last_synced_at TIMESTAMP WITH TIME ZONE;
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'appointments' AND column_name = 'source'
    ) THEN
        ALTER TABLE appointments ADD COLUMN source VARCHAR(50) DEFAULT 'local';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'appointments' AND column_name = 'needs_google_sync'
    ) THEN
        ALTER TABLE appointments ADD COLUMN needs_google_sync BOOLEAN DEFAULT false;
    END IF;
END
$$;

CREATE INDEX IF NOT EXISTS idx_appointments_google_event ON appointments(created_by, google_calendar_id, google_event_id) WHERE google_event_id IS NOT NULL;
