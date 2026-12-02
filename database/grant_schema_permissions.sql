-- Grant schema permissions (fixes "permission denied for schema public")
-- Run this as a SUPERUSER or schema owner (e.g. postgres, or Neon project owner)
--
-- Docker:   docker-compose exec postgres psql -U postgres -d osint_db -f - < database/grant_schema_permissions.sql
--           (If postgres user exists - otherwise use the DB owner)
-- Neon:     Paste in Neon SQL Editor and execute

GRANT ALL ON SCHEMA public TO osint_user;
GRANT CREATE ON SCHEMA public TO osint_user;
GRANT ALL ON ALL TABLES IN SCHEMA public TO osint_user;
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO osint_user;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO osint_user;
