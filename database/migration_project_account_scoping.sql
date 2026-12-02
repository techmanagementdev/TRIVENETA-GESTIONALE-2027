-- ONE-TIME migration: per-account projects, tasks, meetings, and political appointments.
-- Run manually once: psql -U <user> -d <db> -f database/migration_project_account_scoping.sql
-- Safe to re-run: guarded by schema_migrations marker.

CREATE TABLE IF NOT EXISTS schema_migrations (
    name VARCHAR(255) PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_projects_owner_id ON projects(owner_id);
CREATE INDEX IF NOT EXISTS idx_projects_created_by ON projects(created_by);
CREATE INDEX IF NOT EXISTS idx_appointments_created_by ON appointments(created_by);

DO $$
DECLARE
    r_user RECORD;
    r_proj RECORD;
    r_phase RECORD;
    r_task RECORD;
    r_task_act RECORD;
    r_meeting RECORD;
    r_mtg_part RECORD;
    r_mtg_doc RECORD;
    r_mtg_analysis RECORD;
    r_appt RECORD;
    r_link RECORD;
    new_project_id UUID;
    new_phase_id UUID;
    new_task_id UUID;
    new_meeting_id UUID;
    new_appt_id UUID;
    new_meeting_for_appt UUID;
    fallback_user_id UUID;
BEGIN
    IF EXISTS (SELECT 1 FROM schema_migrations WHERE name = 'project_account_scoping_v1') THEN
        RAISE NOTICE 'project_account_scoping_v1 already applied — skipping';
        RETURN;
    END IF;

    SELECT id INTO fallback_user_id FROM users ORDER BY created_at LIMIT 1;
    IF fallback_user_id IS NULL THEN
        RAISE NOTICE 'No users registered — skipping project_account_scoping_v1';
        INSERT INTO schema_migrations (name) VALUES ('project_account_scoping_v1');
        RETURN;
    END IF;

    -- Normalize legacy ownership before cloning.
    UPDATE projects
    SET owner_id = COALESCE(owner_id, created_by, fallback_user_id),
        created_by = COALESCE(created_by, owner_id, fallback_user_id)
    WHERE owner_id IS NULL OR created_by IS NULL;

    UPDATE tasks
    SET created_by = COALESCE(created_by, fallback_user_id)
    WHERE created_by IS NULL;

    UPDATE appointments appt
    SET created_by = COALESCE(appt.created_by, mtg.created_by, fallback_user_id)
    FROM meetings mtg
    WHERE appt.meeting_id = mtg.id
      AND appt.created_by IS NULL
      AND appt.property_id IS NULL
      AND appt.client_id IS NULL;

    UPDATE appointments
    SET created_by = fallback_user_id
    WHERE created_by IS NULL
      AND property_id IS NULL
      AND client_id IS NULL;

    UPDATE meetings
    SET created_by = fallback_user_id
    WHERE created_by IS NULL;

    CREATE TEMP TABLE orig_projects ON COMMIT DROP AS SELECT id FROM projects;
    CREATE TEMP TABLE orig_meetings ON COMMIT DROP AS SELECT id FROM meetings;
    CREATE TEMP TABLE orig_appts ON COMMIT DROP AS
        SELECT id FROM appointments WHERE property_id IS NULL AND client_id IS NULL;

    CREATE TEMP TABLE proj_map (
        user_id UUID NOT NULL,
        old_id UUID NOT NULL,
        new_id UUID NOT NULL,
        PRIMARY KEY (user_id, old_id)
    ) ON COMMIT DROP;

    CREATE TEMP TABLE phase_map (
        user_id UUID NOT NULL,
        old_id UUID NOT NULL,
        new_id UUID NOT NULL,
        PRIMARY KEY (user_id, old_id)
    ) ON COMMIT DROP;

    CREATE TEMP TABLE task_map (
        user_id UUID NOT NULL,
        old_id UUID NOT NULL,
        new_id UUID NOT NULL,
        PRIMARY KEY (user_id, old_id)
    ) ON COMMIT DROP;

    CREATE TEMP TABLE meeting_map (
        user_id UUID NOT NULL,
        old_id UUID NOT NULL,
        new_id UUID NOT NULL,
        PRIMARY KEY (user_id, old_id)
    ) ON COMMIT DROP;

    CREATE TEMP TABLE appt_map (
        user_id UUID NOT NULL,
        old_id UUID NOT NULL,
        new_id UUID NOT NULL,
        PRIMARY KEY (user_id, old_id)
    ) ON COMMIT DROP;

    -- Clone projects / phases / tasks for every registered user.
    FOR r_user IN SELECT id FROM users LOOP
        FOR r_proj IN SELECT * FROM projects WHERE id IN (SELECT id FROM orig_projects) LOOP
            new_project_id := gen_random_uuid();
            INSERT INTO projects (
                id, name, owner_id, description, project_order, created_at, updated_at, created_by
            ) VALUES (
                new_project_id, r_proj.name, r_user.id, r_proj.description, r_proj.project_order,
                r_proj.created_at, r_proj.updated_at, r_user.id
            );
            INSERT INTO proj_map (user_id, old_id, new_id) VALUES (r_user.id, r_proj.id, new_project_id);
        END LOOP;

        FOR r_phase IN
            SELECT *
            FROM phases
            WHERE project_id IN (SELECT id FROM orig_projects)
        LOOP
            SELECT pm.new_id INTO new_project_id
            FROM proj_map pm
            WHERE pm.user_id = r_user.id AND pm.old_id = r_phase.project_id;

            new_phase_id := gen_random_uuid();
            INSERT INTO phases (id, project_id, name, phase_order, created_at, updated_at)
            VALUES (
                new_phase_id, new_project_id, r_phase.name, r_phase.phase_order,
                r_phase.created_at, r_phase.updated_at
            );
            INSERT INTO phase_map (user_id, old_id, new_id) VALUES (r_user.id, r_phase.id, new_phase_id);
        END LOOP;

        FOR r_task IN
            SELECT tasks.*
            FROM tasks
            JOIN phases ON tasks.phase_id = phases.id
            WHERE phases.project_id IN (SELECT id FROM orig_projects)
        LOOP
            SELECT pm.new_id INTO new_phase_id
            FROM phase_map pm
            WHERE pm.user_id = r_user.id AND pm.old_id = r_task.phase_id;

            new_task_id := gen_random_uuid();
            INSERT INTO tasks (
                id, phase_id, name, description, task_order, priority, assigned_to, status, note,
                completed_at, planned_progress, actual_progress, start_date, end_date,
                start_datetime, due_datetime, deadline_calendar_appointment_ids,
                created_at, updated_at, created_by
            ) VALUES (
                new_task_id, new_phase_id, r_task.name, r_task.description, r_task.task_order, r_task.priority,
                r_task.assigned_to, r_task.status, r_task.note, r_task.completed_at, r_task.planned_progress,
                r_task.actual_progress, r_task.start_date, r_task.end_date, r_task.start_datetime, r_task.due_datetime,
                ARRAY[]::uuid[],
                r_task.created_at, r_task.updated_at, r_user.id
            );
            INSERT INTO task_map (user_id, old_id, new_id) VALUES (r_user.id, r_task.id, new_task_id);
        END LOOP;

        FOR r_task_act IN
            SELECT task_activity.*
            FROM task_activity
            JOIN tasks ON task_activity.task_id = tasks.id
            JOIN phases ON tasks.phase_id = phases.id
            WHERE phases.project_id IN (SELECT id FROM orig_projects)
        LOOP
            SELECT tm.new_id INTO new_task_id
            FROM task_map tm
            WHERE tm.user_id = r_user.id AND tm.old_id = r_task_act.task_id;

            INSERT INTO task_activity (
                id, task_id, user_id, activity_type, field_name, old_value, new_value, content, created_at
            ) VALUES (
                gen_random_uuid(), new_task_id, r_task_act.user_id, r_task_act.activity_type, r_task_act.field_name,
                r_task_act.old_value, r_task_act.new_value, r_task_act.content, r_task_act.created_at
            );
        END LOOP;
    END LOOP;

    -- Remap chat sessions to each user's cloned project ids.
    UPDATE chat_sessions cs
    SET project_id = pm.new_id
    FROM proj_map pm
    WHERE cs.user_id = pm.user_id
      AND cs.project_id = pm.old_id;

    -- Clone meetings and related rows per user.
    FOR r_user IN SELECT id FROM users LOOP
        FOR r_meeting IN SELECT * FROM meetings WHERE id IN (SELECT id FROM orig_meetings) LOOP
            new_meeting_id := gen_random_uuid();
            INSERT INTO meetings (
                id, title, description, start_time, end_time, scheduled_start,
                audio_file_path, transcription, transcription_diarized, speaker_contact_map,
                transcription_summary, ai_summary, main_topic, status,
                created_at, updated_at, created_by
            ) VALUES (
                new_meeting_id, r_meeting.title, r_meeting.description, r_meeting.start_time, r_meeting.end_time,
                r_meeting.scheduled_start, r_meeting.audio_file_path, r_meeting.transcription,
                r_meeting.transcription_diarized, r_meeting.speaker_contact_map,
                r_meeting.transcription_summary, r_meeting.ai_summary, r_meeting.main_topic, r_meeting.status,
                r_meeting.created_at, r_meeting.updated_at, r_user.id
            );
            INSERT INTO meeting_map (user_id, old_id, new_id) VALUES (r_user.id, r_meeting.id, new_meeting_id);
        END LOOP;

        FOR r_mtg_part IN
            SELECT *
            FROM meeting_participants
            WHERE meeting_id IN (SELECT id FROM orig_meetings)
        LOOP
            SELECT mm.new_id INTO new_meeting_id
            FROM meeting_map mm
            WHERE mm.user_id = r_user.id AND mm.old_id = r_mtg_part.meeting_id;

            INSERT INTO meeting_participants (meeting_id, contact_id, voice_id, participation_data, created_at)
            VALUES (
                new_meeting_id, r_mtg_part.contact_id, r_mtg_part.voice_id,
                r_mtg_part.participation_data, r_mtg_part.created_at
            )
            ON CONFLICT DO NOTHING;
        END LOOP;

        FOR r_mtg_doc IN
            SELECT *
            FROM meeting_documents
            WHERE meeting_id IN (SELECT id FROM orig_meetings)
        LOOP
            SELECT mm.new_id INTO new_meeting_id
            FROM meeting_map mm
            WHERE mm.user_id = r_user.id AND mm.old_id = r_mtg_doc.meeting_id;

            INSERT INTO meeting_documents (
                id, meeting_id, file_path, file_name, file_size, mime_type, analysis_data, created_at
            ) VALUES (
                gen_random_uuid(), new_meeting_id, r_mtg_doc.file_path, r_mtg_doc.file_name, r_mtg_doc.file_size,
                r_mtg_doc.mime_type, r_mtg_doc.analysis_data, r_mtg_doc.created_at
            );
        END LOOP;

        FOR r_mtg_analysis IN
            SELECT *
            FROM meeting_analysis
            WHERE meeting_id IN (SELECT id FROM orig_meetings)
        LOOP
            SELECT mm.new_id INTO new_meeting_id
            FROM meeting_map mm
            WHERE mm.user_id = r_user.id AND mm.old_id = r_mtg_analysis.meeting_id;

            INSERT INTO meeting_analysis (id, meeting_id, contact_id, analysis_type, data, created_at)
            VALUES (
                gen_random_uuid(), new_meeting_id, r_mtg_analysis.contact_id, r_mtg_analysis.analysis_type,
                r_mtg_analysis.data, r_mtg_analysis.created_at
            );
        END LOOP;
    END LOOP;

    -- Clone political appointments and task links per user.
    FOR r_user IN SELECT id FROM users LOOP
        FOR r_appt IN SELECT * FROM appointments WHERE id IN (SELECT id FROM orig_appts) LOOP
            new_meeting_for_appt := NULL;
            IF r_appt.meeting_id IS NOT NULL THEN
                SELECT mm.new_id INTO new_meeting_for_appt
                FROM meeting_map mm
                WHERE mm.user_id = r_user.id AND mm.old_id = r_appt.meeting_id;
            END IF;

            new_appt_id := gen_random_uuid();
            INSERT INTO appointments (
                id, property_id, client_id, contact_id, meeting_id, title, start_time, end_time,
                notes, location, is_online_meeting, status, created_at, updated_at, created_by,
                google_event_id, google_calendar_id, google_etag, last_synced_at, source, needs_google_sync
            ) VALUES (
                new_appt_id, NULL, NULL, r_appt.contact_id, new_meeting_for_appt, r_appt.title,
                r_appt.start_time, r_appt.end_time, r_appt.notes, r_appt.location, r_appt.is_online_meeting,
                r_appt.status, r_appt.created_at, r_appt.updated_at, r_user.id,
                NULL, NULL, NULL, NULL, 'local', FALSE
            );
            INSERT INTO appt_map (user_id, old_id, new_id) VALUES (r_user.id, r_appt.id, new_appt_id);
        END LOOP;

        FOR r_link IN
            SELECT *
            FROM appointment_task_links
            WHERE appointment_id IN (SELECT id FROM orig_appts)
        LOOP
            SELECT am.new_id INTO new_appt_id
            FROM appt_map am
            WHERE am.user_id = r_user.id AND am.old_id = r_link.appointment_id;

            SELECT tm.new_id INTO new_task_id
            FROM task_map tm
            WHERE tm.user_id = r_user.id AND tm.old_id = r_link.task_id;

            IF new_appt_id IS NOT NULL AND new_task_id IS NOT NULL THEN
                INSERT INTO appointment_task_links (id, appointment_id, task_id, created_at, created_by)
                VALUES (gen_random_uuid(), new_appt_id, new_task_id, r_link.created_at, r_user.id)
                ON CONFLICT DO NOTHING;
            END IF;
        END LOOP;
    END LOOP;

    -- Remap task deadline calendar appointment id arrays to cloned appointments.
    UPDATE tasks dst
    SET deadline_calendar_appointment_ids = sub.mapped
    FROM (
        SELECT
            tm.new_id AS task_id,
            COALESCE(
                array_agg(am.new_id ORDER BY ord) FILTER (WHERE am.new_id IS NOT NULL),
                ARRAY[]::uuid[]
            ) AS mapped
        FROM task_map tm
        JOIN tasks src ON src.id = tm.old_id
        CROSS JOIN LATERAL unnest(src.deadline_calendar_appointment_ids) WITH ORDINALITY AS aid_row(old_aid, ord)
        LEFT JOIN appt_map am
            ON am.user_id = tm.user_id AND am.old_id = aid_row.old_aid
        GROUP BY tm.new_id
    ) sub
    WHERE dst.id = sub.task_id;

    -- Remove shared originals (per-user copies remain).
    DELETE FROM appointment_task_links WHERE appointment_id IN (SELECT id FROM orig_appts);
    DELETE FROM appointments WHERE id IN (SELECT id FROM orig_appts);
    DELETE FROM meetings WHERE id IN (SELECT id FROM orig_meetings);
    DELETE FROM projects WHERE id IN (SELECT id FROM orig_projects);

    INSERT INTO schema_migrations (name) VALUES ('project_account_scoping_v1');
    RAISE NOTICE 'project_account_scoping_v1 applied successfully';
END $$;
