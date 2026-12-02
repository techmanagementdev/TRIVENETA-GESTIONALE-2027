-- Migration: Add task description, due_datetime, and activity tracking
-- Supports full task editing with YouTrack-style activity history

-- Add description and due_datetime to tasks
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS description TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS due_datetime TIMESTAMP WITH TIME ZONE;

-- Task activity (changes, comments) - CET/CEST handled via TIMESTAMPTZ
CREATE TABLE IF NOT EXISTS task_activity (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    task_id UUID NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    activity_type VARCHAR(50) NOT NULL,  -- 'created', 'updated', 'comment'
    field_name VARCHAR(100),             -- name, description, planned_progress, actual_progress, assigned_to, due_datetime, priority
    old_value TEXT,
    new_value TEXT,
    content TEXT,                        -- for comments
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_task_activity_task ON task_activity(task_id);
CREATE INDEX IF NOT EXISTS idx_task_activity_created ON task_activity(created_at);
