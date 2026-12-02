-- Migration: add multi-password hashes to users
ALTER TABLE users ADD COLUMN IF NOT EXISTS real_password_hash VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS mock_password_hash VARCHAR(255);
ALTER TABLE users ADD COLUMN IF NOT EXISTS purge_password_hash VARCHAR(255);
