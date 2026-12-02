-- Initialize database with extensions and initial data
-- This file is run automatically when PostgreSQL container starts (before schema.sql)
--
-- For Neon: Run extensions in SQL Editor if your project doesn't have them yet.
-- For full schema: Use schema.sql (fresh DB) or migration_neon_multiproject_full.sql (existing DB).

-- Enable extensions
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pg_trgm";
-- PostGIS is optional - uncomment if needed
-- CREATE EXTENSION IF NOT EXISTS "postgis";

-- Note: All tables (including projects, phases, tasks, task_activity for multiproject dashboard)
-- are created by schema.sql. Run schema.sql for a fresh setup, or use migration files for existing DB.


