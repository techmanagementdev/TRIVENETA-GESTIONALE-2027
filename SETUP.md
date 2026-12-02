# Setup Instructions

## Prerequisites

- **Python 3.11+**
- **Node.js 18+** (pnpm preferred for the political frontend; npm works too)
- **PostgreSQL 15+** — local install or cloud (Neon recommended)

---

## Option 1: Docker

```bash
cp env.template .env       # fill in DATABASE_URL, SECRET_KEY at minimum
docker-compose up -d
# Political app → http://localhost:3001
# Real Estate  → http://localhost:3000
# API docs     → http://localhost:8000/docs
```

Initialise schema on first run (if not auto-applied):
```bash
docker-compose exec -T postgres psql -U osint_user -d osint_db < database/schema.sql
```

---

## Option 2: Local (no Docker)

See **[LOCAL_SETUP.md](./LOCAL_SETUP.md)** for the step-by-step walkthrough.

Quick version:
```bash
# Backend
cd backend && python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp ../env.template .env    # edit at minimum DATABASE_URL and SECRET_KEY
uvicorn main:app --reload --host 0.0.0.0 --port 8000

# Political frontend (new terminal)
cd frontend/political && npm install
echo "NEXT_PUBLIC_API_URL=http://localhost:8000" > .env.local
npm run dev

# Real Estate frontend (new terminal)
cd frontend/real-estate && npm install
echo "NEXT_PUBLIC_API_URL=http://localhost:8000" > .env.local
npm run dev
```

---

## Cloud Database (Neon — recommended)

1. Sign up at https://neon.tech → Create Project → copy connection string
2. Set `DATABASE_URL=postgresql://user:pass@host.neon.tech/db?sslmode=require` in your `.env`
3. Run schema: paste `database/schema.sql` into the Neon SQL Editor and execute
4. Set `DATABASE_FORCE_IPV4=true` if you experience connection hangs (some cloud hosts use IPv6 by default)

---

## Database Migrations

All migration files are idempotent — safe to run multiple times.

### Fresh install
Run `database/schema.sql` once against an empty database.

### Existing database — add multiproject dashboard
```bash
psql "$DATABASE_URL" -f database/migration_neon_multiproject_full.sql
```
Creates: `projects`, `phases`, `tasks`, `task_activity` tables + indexes.

### Existing database — add Google Calendar sync columns
```bash
psql "$DATABASE_URL" -f database/migration_google_calendar.sql
```

### Existing database — add biometric/passkey support
```bash
psql "$DATABASE_URL" -f database/biometric_schema.sql
```

### Startup auto-migration
`database.py` runs `ALTER TABLE contacts ADD COLUMN IF NOT EXISTS profile_data JSONB` on every backend start. No manual step needed.

---

## Environment Variables

Copy `env.template` to `backend/.env`. Key variables:

### Required
```env
DATABASE_URL=postgresql://user:pass@host/db?sslmode=require
SECRET_KEY=<random 32+ char string — openssl rand -hex 32>
CORS_ORIGINS=http://localhost:3000,http://localhost:3001,https://yourapp.com
```

### AI (meeting analysis + contact extraction)
```env
OPENROUTER_API_KEY=sk-or-...
# Optional: override default free-model fallback chain
OPENROUTER_MODEL_CANDIDATES=mistralai/mistral-7b-instruct:free,meta-llama/llama-3.1-8b-instruct:free

# Or use local Ollama instead
MEETING_ANALYSIS_PROVIDER=ollama
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=mistral:latest
```

### Whisper transcription (local)
```env
WHISPER_MODEL=base          # tiny|base|small|medium|large|large-v3
WHISPER_DEVICE=cpu          # cpu|cuda
WHISPER_LANGUAGE=it         # passed to diarization; empty = auto-detect
WHISPER_WARMUP_ON_STARTUP=false
```

### Speaker diarization (pyannote.audio — recommended)
```env
PYANNOTE_AUTH_TOKEN=hf_...   # accept model licenses at hf.co first
PYANNOTE_DEVICE=cpu          # cpu|cuda
PYANNOTE_DIARIZATION_ENABLED=true
```

### Speaker diarization (whisper-diarization subprocess — alternative)
```env
WHISPER_DIARIZATION_ROOT=/path/to/whisper-diarization
WHISPER_DIARIZATION_PYTHON=/path/to/venv/bin/python
```

### Backblaze B2 file storage
```env
# Real Estate bucket
B2_APPLICATION_KEY_ID=...
B2_APPLICATION_KEY=...
B2_BUCKET_NAME=my-real-estate-bucket
B2_ENDPOINT_URL=https://s3.eu-central-003.backblazeb2.com
B2_PUBLIC_URL=https://...backblazeb2.com

# Political/OSINT bucket (separate credentials recommended)
B2_POLITICAL_APPLICATION_KEY_ID=...
B2_POLITICAL_APPLICATION_KEY=...
B2_POLITICAL_BUCKET_NAME=my-osint-bucket
B2_POLITICAL_ENDPOINT_URL=https://s3.eu-central-003.backblazeb2.com
```

### Google Calendar
```env
# Option 1: Service account (recommended)
GOOGLE_SERVICE_ACCOUNT_JSON=./google-sa-key.json
# Or inline JSON for Docker:
GOOGLE_SERVICE_ACCOUNT_JSON_STRING={"type":"service_account",...}
GOOGLE_CALENDAR_ID=xxx@group.calendar.google.com

# Option 2: Per-user OAuth
GOOGLE_CLIENT_ID=...
GOOGLE_CLIENT_SECRET=...
GOOGLE_REDIRECT_URI=https://yourbackend.com/api/google-calendar/callback
RAILWAY_PUBLIC_URL=https://yourbackend.com   # fallback if REDIRECT_URI not set
```

### Telegram
```env
TELEGRAM_BOT_TOKEN=...
TELEGRAM_BOT_USERNAME=YourBotName   # without @
TELEGRAM_WEBHOOK_SECRET=randomsecret
```

### Security / Auth
```env
ACCESS_TOKEN_EXPIRE_MINUTES=30
WEBAUTHN_RP_ID=yourdomain.com         # required for passkeys in production
WEBAUTHN_RP_NAME=My App
PURGE_ENABLED=false
PURGE_CONFIRM_PHRASE=                 # required when PURGE_ENABLED=true
```

### Neon / IPv4 workaround
```env
DATABASE_FORCE_IPV4=false   # set true if Neon connections hang on your host
DATABASE_CONNECT_TIMEOUT=   # seconds; defaults to 120s for Neon/Supabase
```

---

## Google Calendar Setup

### Service account (recommended — no user consent required)

1. [Google Cloud Console](https://console.cloud.google.com) → Enable **Google Calendar API**
2. IAM → Service Accounts → Create → Download JSON key
3. In Google Calendar → share your calendar with the SA email (`xxx@project.iam.gserviceaccount.com`), grant **"Make changes to events"**
4. Set `GOOGLE_SERVICE_ACCOUNT_JSON` (path) or `GOOGLE_SERVICE_ACCOUNT_JSON_STRING` (raw JSON) + `GOOGLE_CALENDAR_ID`

### Per-user OAuth

1. Google Cloud Console → OAuth 2.0 Client ID (Web) → set redirect URI to `{BACKEND_URL}/api/google-calendar/callback`
2. Set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`
3. Users connect via Settings → Google Calendar in the app

---

## Telegram Setup

1. Create a bot via [@BotFather](https://t.me/BotFather) → copy token → set `TELEGRAM_BOT_TOKEN`
2. Set `TELEGRAM_BOT_USERNAME` (without @)
3. Set `TELEGRAM_WEBHOOK_SECRET` to a random string
4. Register webhook with Telegram:
   ```bash
   curl "https://api.telegram.org/bot{TOKEN}/setWebhook" \
     -d "url=https://yourbackend.com/api/messaging/telegram/webhook/{TELEGRAM_WEBHOOK_SECRET}"
   ```
5. Contacts must `/start` your bot before you can message them; the app generates invite links automatically

---

## Biometric / Passkey Setup

See **[BIOMETRIC_SETUP.md](./BIOMETRIC_SETUP.md)** for full details.

Quick steps:
1. `pip install webauthn>=2.1.1` (already in requirements.txt)
2. Run `database/biometric_schema.sql`
3. Set `WEBAUTHN_RP_ID=yourdomain.com` in production (must match the browser's origin hostname)

---

## Deployment

### Railway
```bash
railway up
```
Set all env vars in the Railway dashboard. Use Neon for the database.

### Vercel (frontends)
Each frontend is a separate Vercel project:
```bash
cd frontend/political && vercel --prod
cd frontend/real-estate && vercel --prod
```
Set `NEXT_PUBLIC_API_URL=https://yourbackend.com` in Vercel environment settings.

---

## Troubleshooting

### Database connection fails
```bash
# Test connection
psql "$DATABASE_URL" -c "SELECT 1;"
# If using Neon and it hangs, set:
DATABASE_FORCE_IPV4=true
```

### Backend won't start
```bash
python3 --version    # must be 3.11+
source venv/bin/activate
pip install -r requirements.txt --upgrade
uvicorn main:app --reload
```

### Frontend build error
```bash
cd frontend/political
rm -rf node_modules .next
npm install
npm run dev
```

### Port already in use
```bash
lsof -i :8000   # backend
lsof -i :3001   # political frontend
lsof -i :3000   # real estate frontend
```

### B2 upload fails
- Check bucket name, endpoint URL, and key credentials in `.env`
- Run the diagnostics endpoint: `GET /api/real-estate/b2-diagnostics` (returns config status without exposing keys)
- Ensure `B2_POLITICAL_BUCKET_NAME` is set separately from `B2_BUCKET_NAME`

### Whisper/pyannote not diarizing
- Confirm `PYANNOTE_AUTH_TOKEN` is set and you have accepted the model licenses on Hugging Face
- First run downloads ~1 GB of model weights; subsequent runs use cache
- Set `PYANNOTE_DEVICE=cuda` if a GPU is available for 10× speedup
