-- Migration: Change tasks.assigned_to from users to contacts
-- Run this on existing Neon/production DBs that have tasks.assigned_to referencing users

-- 1. Drop the foreign key constraint (default name from schema)
ALTER TABLE tasks DROP CONSTRAINT IF EXISTS tasks_assigned_to_fkey;

-- 2. Clear existing assigned_to (user IDs won't match contacts)
UPDATE tasks SET assigned_to = NULL WHERE assigned_to IS NOT NULL;

-- 3. Add new foreign key to contacts
ALTER TABLE tasks
  ADD CONSTRAINT tasks_assigned_to_fkey
  FOREIGN KEY (assigned_to) REFERENCES contacts(id) ON DELETE SET NULL;

-- 4. Recreate index (name may have been dropped with constraint; idx_tasks_assigned should remain)
CREATE INDEX IF NOT EXISTS idx_tasks_assigned ON tasks(assigned_to);
