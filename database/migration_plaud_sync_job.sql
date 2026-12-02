-- Background Plaud sync job status (survives client navigation)
ALTER TABLE plaud_connections
  ADD COLUMN IF NOT EXISTS sync_job JSONB;
