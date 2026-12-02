-- Telegram @username from bot webhook (message.from.username), optional.
ALTER TABLE contacts ADD COLUMN IF NOT EXISTS telegram_username VARCHAR(64);

CREATE INDEX IF NOT EXISTS idx_contacts_telegram_username ON contacts(telegram_username)
  WHERE telegram_username IS NOT NULL AND telegram_username <> '';
