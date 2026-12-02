-- Project display order for multiproject dashboard (drag-and-drop).
-- Run after projects table exists.

ALTER TABLE projects ADD COLUMN IF NOT EXISTS project_order INTEGER NOT NULL DEFAULT 0;

-- Preserve current behavior: newest first (created_at DESC) → lowest project_order first.
WITH ranked AS (
  SELECT id, (ROW_NUMBER() OVER (ORDER BY created_at DESC)) - 1 AS ord
  FROM projects
)
UPDATE projects p
SET project_order = ranked.ord
FROM ranked
WHERE p.id = ranked.id;
