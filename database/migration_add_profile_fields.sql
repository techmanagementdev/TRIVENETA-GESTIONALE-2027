-- Migration: add personal/profile fields to contacts
ALTER TABLE contacts
  ADD COLUMN IF NOT EXISTS gender VARCHAR(50),
  ADD COLUMN IF NOT EXISTS birth_date TIMESTAMP WITH TIME ZONE,
  ADD COLUMN IF NOT EXISTS birth_place VARCHAR(255),
  ADD COLUMN IF NOT EXISTS marital_status VARCHAR(100),
  ADD COLUMN IF NOT EXISTS citizenship VARCHAR(255),
  ADD COLUMN IF NOT EXISTS tax_code VARCHAR(50);

-- Note: Apply this migration to your database (psql -f migration_add_profile_fields.sql)
