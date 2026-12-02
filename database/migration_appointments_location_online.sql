-- Add location and online-meeting flags to appointments for Google sync parity
ALTER TABLE appointments
ADD COLUMN IF NOT EXISTS location TEXT;

ALTER TABLE appointments
ADD COLUMN IF NOT EXISTS is_online_meeting BOOLEAN DEFAULT FALSE;
