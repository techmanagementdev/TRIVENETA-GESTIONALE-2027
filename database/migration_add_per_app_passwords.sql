-- Migration: add per-application password hashes to users
ALTER TABLE users ADD COLUMN IF NOT EXISTS re_real_password_hash VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS re_mock_password_hash VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS re_purge_password_hash VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS po_real_password_hash VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS po_mock_password_hash VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS po_purge_password_hash VARCHAR(255);
