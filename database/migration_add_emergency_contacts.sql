-- Add contacts.emergency_contacts (required by backend Contact model).
-- Run on any DB that throws: UndefinedColumnError: column contacts.emergency_contacts does not exist
-- Safe to run multiple times.

ALTER TABLE contacts
  ADD COLUMN IF NOT EXISTS emergency_contacts JSONB;
