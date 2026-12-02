-- Internal links between political appointments and multiproject tasks (not synced to Google Calendar).

CREATE TABLE IF NOT EXISTS appointment_task_links (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    appointment_id UUID NOT NULL REFERENCES appointments(id) ON DELETE CASCADE,
    task_id UUID NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_by UUID REFERENCES users(id) ON DELETE SET NULL,
    CONSTRAINT uq_appointment_task_link UNIQUE (appointment_id, task_id)
);

CREATE INDEX IF NOT EXISTS ix_appointment_task_links_appointment_id ON appointment_task_links(appointment_id);
CREATE INDEX IF NOT EXISTS ix_appointment_task_links_task_id ON appointment_task_links(task_id);
