-- Migration: Add geocoding_data and location columns
-- Date: 2024
-- Description: Adds geocoding_data JSONB column to properties and real_estate_clients tables
--              Also adds latitude/longitude to real_estate_clients if missing

-- Add geocoding_data to properties table
ALTER TABLE properties 
ADD COLUMN IF NOT EXISTS geocoding_data JSONB;

-- Add latitude, longitude, and geocoding_data to real_estate_clients table
ALTER TABLE real_estate_clients 
ADD COLUMN IF NOT EXISTS latitude NUMERIC(10, 8);

ALTER TABLE real_estate_clients 
ADD COLUMN IF NOT EXISTS longitude NUMERIC(11, 8);

ALTER TABLE real_estate_clients 
ADD COLUMN IF NOT EXISTS geocoding_data JSONB;

-- Add indexes for better query performance on location columns
CREATE INDEX IF NOT EXISTS idx_real_estate_clients_lat_lng ON real_estate_clients(latitude, longitude);

-- Add GIN index for geocoding_data JSONB queries (if needed for searching within JSON)
CREATE INDEX IF NOT EXISTS idx_properties_geocoding_data ON properties USING GIN(geocoding_data);
CREATE INDEX IF NOT EXISTS idx_real_estate_clients_geocoding_data ON real_estate_clients USING GIN(geocoding_data);













