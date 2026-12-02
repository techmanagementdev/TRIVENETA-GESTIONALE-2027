-- Explicit task start (datetime) + multi-slot deadline calendar (replaces single deadline_appointment_id).
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS start_datetime TIMESTAMPTZ;

ALTER TABLE tasks ADD COLUMN IF NOT EXISTS deadline_calendar_appointment_ids UUID[] NOT NULL DEFAULT '{}';

DO $mig$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'tasks' AND column_name = 'deadline_appointment_id'
  ) THEN
    UPDATE tasks
    SET deadline_calendar_appointment_ids = ARRAY[deadline_appointment_id]::uuid[]
    WHERE deadline_appointment_id IS NOT NULL;
  END IF;
END
$mig$;

DROP INDEX IF EXISTS ix_tasks_deadline_appointment_id;

ALTER TABLE tasks DROP COLUMN IF EXISTS deadline_appointment_id;
