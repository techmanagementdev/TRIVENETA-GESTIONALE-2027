-- Per-user account settings (chatbot avatar, future preferences)
ALTER TABLE users ADD COLUMN IF NOT EXISTS settings JSONB DEFAULT '{}'::jsonb;
