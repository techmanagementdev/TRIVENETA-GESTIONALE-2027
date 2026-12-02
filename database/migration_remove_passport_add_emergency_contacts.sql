-- Migration: remove passport fields and add emergency_contacts JSONB column
ALTER TABLE contacts
  DROP COLUMN IF EXISTS passport_number,
  DROP COLUMN IF EXISTS passport_authority,
  DROP COLUMN IF EXISTS passport_expiration;

ALTER TABLE contacts
  ADD COLUMN IF NOT EXISTS emergency_contacts JSONB;

-- Note: Apply this migration to your database (psql -f migration_remove_passport_add_emergency_contacts.sql)
