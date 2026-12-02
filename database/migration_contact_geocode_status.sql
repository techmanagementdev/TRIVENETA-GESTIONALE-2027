-- Contact geocode status for automated background mapping (import / address change / retry).
ALTER TABLE contacts ADD COLUMN IF NOT EXISTS geocode_status VARCHAR(32);
ALTER TABLE contacts ADD COLUMN IF NOT EXISTS geocode_error TEXT;
ALTER TABLE contacts ADD COLUMN IF NOT EXISTS geocode_attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE contacts ADD COLUMN IF NOT EXISTS geocoded_at TIMESTAMPTZ;
ALTER TABLE contacts ADD COLUMN IF NOT EXISTS geocode_address_hash VARCHAR(64);

CREATE INDEX IF NOT EXISTS idx_contacts_geocode_status ON contacts(geocode_status);

-- Legacy: address present, no coordinates, no status → queue for worker
UPDATE contacts
SET geocode_status = 'pending',
    geocode_attempts = 0,
    geocode_error = NULL
WHERE address IS NOT NULL
  AND TRIM(address) <> ''
  AND (latitude IS NULL OR longitude IS NULL)
  AND geocode_status IS NULL;
