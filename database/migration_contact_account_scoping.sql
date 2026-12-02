-- ONE-TIME migration: per-account contacts + meetings.
-- Run manually once: psql -U <user> -d <db> -f database/migration_contact_account_scoping.sql
-- Safe to re-run: guarded by schema_migrations marker.

CREATE TABLE IF NOT EXISTS schema_migrations (
    name VARCHAR(255) PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_contacts_created_by ON contacts(created_by);
CREATE INDEX IF NOT EXISTS idx_meetings_created_by ON meetings(created_by);

DO $$
DECLARE
    alessandro_id UUID;
    template_ids UUID[];
    u RECORD;
    t RECORD;
BEGIN
    IF EXISTS (SELECT 1 FROM schema_migrations WHERE name = 'account_scoping_v1') THEN
        RAISE NOTICE 'account_scoping_v1 already applied — skipping';
        RETURN;
    END IF;

    SELECT id INTO alessandro_id
    FROM users
    WHERE
        LOWER(TRIM(COALESCE(full_name, ''))) LIKE '%alessandro%sterni%'
        OR LOWER(COALESCE(email, '')) LIKE '%alessandro%sterni%'
        OR LOWER(TRIM(COALESCE(full_name, ''))) = 'alessandro sterni'
    ORDER BY created_at
    LIMIT 1;

    SELECT ARRAY_AGG(id) INTO template_ids
    FROM contacts
    WHERE
        (LOWER(TRIM(COALESCE(first_name, ''))) = 'luca'
         AND LOWER(TRIM(COALESCE(last_name, ''))) = 'bazzanella')
        OR (LOWER(TRIM(COALESCE(first_name, ''))) = 'sintija'
            AND LOWER(TRIM(COALESCE(last_name, ''))) = 'birgele')
        OR (LOWER(TRIM(COALESCE(first_name, ''))) = 'alessandro'
            AND LOWER(TRIM(COALESCE(last_name, ''))) = 'sterni');

    -- Legacy bulk import → Alessandro only (exclude the 3 seed templates)
    IF alessandro_id IS NOT NULL THEN
        UPDATE contacts
        SET created_by = alessandro_id
        WHERE template_ids IS NULL OR id != ALL(template_ids);

        UPDATE meetings
        SET created_by = alessandro_id
        WHERE created_by IS NULL;
    END IF;

    -- Copy the 3 seed contacts to every user registered at migration time.
    -- New users who register later will NOT receive these copies.
    IF template_ids IS NOT NULL THEN
        FOR u IN SELECT id FROM users LOOP
            FOR t IN SELECT * FROM contacts WHERE id = ANY(template_ids) LOOP
                INSERT INTO contacts (
                    first_name, last_name, phone, email, telegram_chat_id, telegram_username,
                    address, province, gender, birth_date, birth_place, marital_status,
                    citizenship, tax_code, emergency_contacts, latitude, longitude,
                    profile_photo_path, notes, confidence_level, enrichment_status,
                    profile_data, created_by
                ) VALUES (
                    t.first_name, t.last_name, t.phone, t.email, t.telegram_chat_id, t.telegram_username,
                    t.address, t.province, t.gender, t.birth_date, t.birth_place, t.marital_status,
                    t.citizenship, t.tax_code, t.emergency_contacts, t.latitude, t.longitude,
                    t.profile_photo_path, t.notes, t.confidence_level, t.enrichment_status,
                    t.profile_data, u.id
                );
            END LOOP;
        END LOOP;

        DELETE FROM contacts WHERE id = ANY(template_ids);
    END IF;

    INSERT INTO schema_migrations (name) VALUES ('account_scoping_v1');
    RAISE NOTICE 'account_scoping_v1 applied successfully';
END $$;
