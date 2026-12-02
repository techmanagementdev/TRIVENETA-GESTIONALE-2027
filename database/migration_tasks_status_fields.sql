-- Migration: Add status, output_atteso, note, output_consuntivo, completed_at to tasks

ALTER TABLE tasks ADD COLUMN IF NOT EXISTS status VARCHAR(50) DEFAULT 'todo';
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS output_atteso TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS note TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS output_consuntivo TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS completed_at TIMESTAMP WITH TIME ZONE;

-- Backfill existing rows
UPDATE tasks SET status = 'todo' WHERE status IS NULL;
