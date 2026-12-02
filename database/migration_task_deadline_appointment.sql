-- Link auto-created political calendar row for task Scadenza (due_datetime).
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS deadline_appointment_id UUID REFERENCES appointments(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS ix_tasks_deadline_appointment_id ON tasks(deadline_appointment_id);
