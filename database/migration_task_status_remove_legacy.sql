-- Remove legacy task statuses: map to supported values (todo, in_progress, done).

UPDATE tasks SET status = 'in_progress' WHERE LOWER(TRIM(status)) = 'in_progress_today';
UPDATE tasks SET status = 'todo' WHERE LOWER(TRIM(status)) = 'blocked';
