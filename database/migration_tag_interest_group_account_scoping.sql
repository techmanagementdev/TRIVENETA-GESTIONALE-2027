-- ONE-TIME: per-account tags + interest groups.
-- Clones the shared catalog for every user, remaps contact_tags / memberships by contact owner,
-- then deletes the shared originals. Guarded by schema_migrations marker.

CREATE TABLE IF NOT EXISTS schema_migrations (
    name VARCHAR(255) PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

ALTER TABLE tags ADD COLUMN IF NOT EXISTS created_by UUID REFERENCES users(id);
ALTER TABLE interest_groups ADD COLUMN IF NOT EXISTS created_by UUID REFERENCES users(id);

CREATE INDEX IF NOT EXISTS idx_tags_created_by ON tags(created_by);
CREATE INDEX IF NOT EXISTS idx_interest_groups_created_by ON interest_groups(created_by);

DO $$
DECLARE
    u RECORD;
    t RECORD;
    g RECORD;
    new_tag_id UUID;
    new_group_id UUID;
    mapped_tag UUID;
BEGIN
    IF EXISTS (SELECT 1 FROM schema_migrations WHERE name = 'tag_ig_account_scoping_v1') THEN
        RAISE NOTICE 'tag_ig_account_scoping_v1 already applied — skipping';
        RETURN;
    END IF;

    -- Must drop global UNIQUE(name) before cloning the same names per user
    ALTER TABLE tags DROP CONSTRAINT IF EXISTS tags_name_key;
    DROP INDEX IF EXISTS tags_name_key;

    -- Temp maps: old_id -> new_id for the current user iteration
    CREATE TEMP TABLE IF NOT EXISTS _tag_clone_map (
        user_id UUID NOT NULL,
        old_tag_id UUID NOT NULL,
        new_tag_id UUID NOT NULL,
        PRIMARY KEY (user_id, old_tag_id)
    ) ON COMMIT DROP;

    CREATE TEMP TABLE IF NOT EXISTS _ig_clone_map (
        user_id UUID NOT NULL,
        old_group_id UUID NOT NULL,
        new_group_id UUID NOT NULL,
        PRIMARY KEY (user_id, old_group_id)
    ) ON COMMIT DROP;

    TRUNCATE _tag_clone_map;
    TRUNCATE _ig_clone_map;

    -- Only clone tags that are still shared (created_by IS NULL)
    FOR u IN SELECT id FROM users LOOP
        FOR t IN SELECT * FROM tags WHERE created_by IS NULL LOOP
            new_tag_id := gen_random_uuid();
            INSERT INTO tags (id, name, category, color, description, created_at, created_by)
            VALUES (new_tag_id, t.name, t.category, t.color, t.description, COALESCE(t.created_at, NOW()), u.id);
            INSERT INTO _tag_clone_map (user_id, old_tag_id, new_tag_id)
            VALUES (u.id, t.id, new_tag_id);
        END LOOP;

        FOR g IN SELECT * FROM interest_groups WHERE created_by IS NULL LOOP
            new_group_id := gen_random_uuid();
            mapped_tag := NULL;
            IF g.tag_id IS NOT NULL THEN
                SELECT m.new_tag_id INTO mapped_tag
                FROM _tag_clone_map m
                WHERE m.user_id = u.id AND m.old_tag_id = g.tag_id;
            END IF;
            INSERT INTO interest_groups (id, name, description, tag_id, created_at, created_by)
            VALUES (new_group_id, g.name, g.description, mapped_tag, COALESCE(g.created_at, NOW()), u.id);
            INSERT INTO _ig_clone_map (user_id, old_group_id, new_group_id)
            VALUES (u.id, g.id, new_group_id);
        END LOOP;
    END LOOP;

    -- Remap contact_tags to the clone owned by the contact's account
    UPDATE contact_tags ct
    SET tag_id = m.new_tag_id
    FROM contacts c, _tag_clone_map m
    WHERE ct.contact_id = c.id
      AND c.created_by = m.user_id
      AND ct.tag_id = m.old_tag_id;

    -- Drop assignments that still point at shared (unscoped) tags after remap failures
    DELETE FROM contact_tags ct
    USING tags t
    WHERE ct.tag_id = t.id AND t.created_by IS NULL;

    -- Remap interest group memberships by contact owner
    UPDATE contact_interest_groups cig
    SET interest_group_id = m.new_group_id
    FROM contacts c, _ig_clone_map m
    WHERE cig.contact_id = c.id
      AND c.created_by = m.user_id
      AND cig.interest_group_id = m.old_group_id;

    DELETE FROM contact_interest_groups cig
    USING interest_groups g
    WHERE cig.interest_group_id = g.id AND g.created_by IS NULL;

    -- Delete shared originals
    DELETE FROM interest_groups WHERE created_by IS NULL;
    DELETE FROM tags WHERE created_by IS NULL;

    -- Per-account uniqueness
    ALTER TABLE tags DROP CONSTRAINT IF EXISTS uq_tags_created_by_name;
    ALTER TABLE tags ADD CONSTRAINT uq_tags_created_by_name UNIQUE (created_by, name);

    INSERT INTO schema_migrations (name) VALUES ('tag_ig_account_scoping_v1');
    RAISE NOTICE 'tag_ig_account_scoping_v1 applied successfully';
END $$;
