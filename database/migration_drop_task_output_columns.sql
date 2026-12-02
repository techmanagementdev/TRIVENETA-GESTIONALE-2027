-- Remove task output text columns (replaced by streamlined task table UI).
ALTER TABLE tasks DROP COLUMN IF EXISTS output_atteso;
ALTER TABLE tasks DROP COLUMN IF EXISTS output_consuntivo;
