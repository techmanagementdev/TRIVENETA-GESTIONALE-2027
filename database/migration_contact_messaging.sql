-- Optional Telegram Bot chat_id per contact (user must /start your bot; use @userinfobot or bot logs to obtain id).
ALTER TABLE contacts ADD COLUMN IF NOT EXISTS telegram_chat_id VARCHAR(64);

CREATE INDEX IF NOT EXISTS idx_contacts_telegram_chat_id ON contacts(telegram_chat_id) WHERE telegram_chat_id IS NOT NULL AND telegram_chat_id <> '';
