# Architecture Overview

## System Diagram

```
┌──────────────────────────────────────────────────────────────┐
│                     Browser / Client                         │
├──────────────────────┬───────────────────────────────────────┤
│  Real Estate App     │  Political / OSINT App                │
│  Next.js 14 :3000    │  Next.js 14 :3001                     │
│  TypeScript          │  TypeScript                           │
└──────────┬───────────┴──────────────┬────────────────────────┘
           └──────────────┬───────────┘
                          │ HTTPS / JWT Bearer
          ┌───────────────▼───────────────────────┐
          │         FastAPI Backend :8000          │
          │                                        │
          │  Routers:                              │
          │    auth · biometric · political        │
          │    meetings · messaging · projects     │
          │    real_estate · maps · osint          │
          │    google_calendar · psychometric      │
          │                                        │
          │  Services:                             │
          │    contact_extraction_service          │
          │    meeting_analysis_service            │
          │    whisper_service (transcription)     │
          │    speaker_diarization_pyannote        │
          │    psychometric_scoring                │
          │    gmail_send_service                  │
          │    telegram_send_service               │
          │    google_calendar_service             │
          │    geocoding_service                   │
          └──┬─────────┬────────────┬─────────────┘
             │         │            │
    ┌────────▼───┐ ┌───▼──────┐ ┌──▼────────────────┐
    │ PostgreSQL  │ │Backblaze │ │  External APIs     │
    │ (Neon /     │ │   B2     │ │                    │
    │  local)     │ │          │ │  OpenRouter / LLMs │
    │             │ │ Buckets: │ │  Google Calendar   │
    │  Async      │ │  real-   │ │  Telegram Bot API  │
    │  SQLAlchemy │ │  estate  │ │  Gmail OAuth       │
    │  + asyncpg  │ │  osint   │ │  Whisper (local)   │
    └─────────────┘ └──────────┘ │  pyannote (local)  │
                                  └───────────────────┘
```

## Authentication & Security

### JWT flow
```
POST /api/auth/login
  → validate email + bcrypt password
  → issue JWT (default 30 min, configurable)
  → client stores token in localStorage
  → every request: Authorization: Bearer <token>
  → backend validates with SECRET_KEY
```

### Multi-password mode
Each user can have three passwords:
- **Real** — normal access
- **Mock** — serves sanitised / dummy data (plausible deniability)
- **Purge** — wipes sensitive data after login; requires `PURGE_ENABLED=true` and `PURGE_CONFIRM_PHRASE` in env

### WebAuthn / Passkeys
Anonymous registration (no email required) and biometric login via the WebAuthn standard. Credentials are stored in `webauthn_credentials`; challenges in `webauthn_challenges`. Configure `WEBAUTHN_RP_ID` to your domain in production.

## Database

- **Engine:** PostgreSQL 15+ (asyncpg driver via SQLAlchemy async)
- **Recommended host:** Neon (serverless, branching, free tier)
- **Schema:** managed via `database/schema.sql` + incremental `migration_*.sql` files
- **Startup migrations:** `database.py` runs `ALTER TABLE … ADD COLUMN IF NOT EXISTS` at startup for additive changes (safe to re-run)

### Schema overview

**Shared**
- `users`, `webauthn_credentials`, `webauthn_challenges`

**Political / OSINT**
- `contacts` — core CRM record; `profile_data` JSONB stores AI-extracted profile
- `tags`, `contact_tags`, `interest_groups`, `contact_interest_groups`
- `meetings`, `meeting_participants`, `meeting_documents`, `meeting_analysis`
- `questionnaires`, `questionnaire_responses`
- `psychometric_profiles`, `communication_strategies`
- `osint_data`
- `projects`, `phases`, `tasks`, `task_activity`
- `appointments`, `appointment_task_links`
- `google_calendar_connections`

**Real Estate**
- `properties`, `property_photos`, `property_documents`
- `real_estate_clients`
- `appointments` (shared table, scoped by type)

## AI / ML Pipelines

### Contact Profile Extraction

```
Trigger: POST /political/contacts/{id}/extract-profile
         │
         ├─ Query all meetings for contact
         │    ├─ transcription_diarized (utterances + timestamps)
         │    ├─ speaker_contact_map   (speaker_label → contact_id)
         │    │    ├─ global: {"Speaker 1": "uuid"}
         │    │    └─ per-utterance override: {"__u__{ms}_{ms}_{idx}": "uuid"}
         │    ├─ transcription_summary / ai_summary
         │    ├─ MeetingDocument.analysis_data
         │    └─ MeetingAnalysis.data (per-person positions, opinions, style)
         │
         ├─ Build MeetingContent
         │    ├─ direct_quotes  (speaker-attributed, with timestamps)
         │    └─ other_content  (summaries, docs, general analysis)
         │
         ├─ Pass 1 — Factual extraction (all content, temp=0.05)
         │    └─ demographics, work, education, skills, links, social media
         │
         ├─ Pass 2 — Behavioural analysis (direct quotes only)
         │    ├─ skipped if quote_count < 1
         │    └─ opinions, communication style, leadership, sentiment
         │         ← must cite specific quote as evidence
         │
         └─ Merge into Contact.profile_data
              ├─ AI only fills empty fields (manual edits always win)
              ├─ legal_declarations: never touched by AI
              └─ extraction_confidence: none|low|medium|high
                   none   = 0 meetings
                   low    = >0 meetings but <3 direct quotes
                   medium = 3–9 direct quotes
                   high   = 10+ direct quotes
```

### Meeting Analysis

```
Trigger: POST /meetings/{id}/analyze
         │
         ├─ Extract utterances from transcription_diarized
         ├─ Map speaker_label → display name via speaker_contact_map
         ├─ Baseline analysis (talk time %, lead/follower detection)
         │
         └─ AI analysis (OpenRouter or Ollama)
              ├─ main_details: summary, topics, keywords, conversation dynamics
              ├─ per_person[]: positions, opinion_analysis, style_behavior,
              │                influence, decision_making_style
              ├─ general_sentiment: overall, trend, tone, dynamics
              ├─ risks_criticalities
              ├─ psychology: biases, persuasion_techniques
              ├─ economic_numeric_aspects
              ├─ decisions_actions
              └─ speaker_assignment_review (suggestions to correct speaker mapping)
```

### Whisper Transcription + Diarization

```
Audio upload → WhisperService.transcribe()
    │
    ├─ Option A: Plain Whisper (WHISPER_MODEL, local)
    │    └─ text-only transcription → stored in meetings.transcription
    │
    ├─ Option B: whisper-diarization (WHISPER_DIARIZATION_ROOT set)
    │    └─ word-level timestamps + speaker labels
    │
    └─ Option C: pyannote.audio (PYANNOTE_AUTH_TOKEN set, recommended)
         └─ speaker segments → merged with Whisper text
              → stored in meetings.transcription_diarized
                {utterances: [{speaker_label, text, start_ms, end_ms}]}
```

### Questionnaire Pre-fill

```
Trigger: POST /political/contacts/{id}/fill-questionnaires
         │
         ├─ Load contact.profile_data (ai_summary, opinions, behavioural fields)
         ├─ Load recent meeting summaries (up to 4)
         │
         └─ Per questionnaire → AI assigns Likert 1–5 per question
              ├─ Must cite evidence; uses 3 (neutral) when insufficient
              └─ Returns {responses, confidence (0–1), notes}
```

## File Storage

All binary files go to **Backblaze B2** (S3-compatible). Two buckets are supported:

| Bucket env var | Contents |
|---|---|
| `B2_BUCKET_NAME` | Real Estate photos + documents |
| `B2_POLITICAL_BUCKET_NAME` | Contact photos, meeting recordings, meeting documents |

Key layout inside the OSINT bucket:
```
contacts/{contact_id}/photo/{filename}
meetings/{meeting_id}/{filename}
recordings/{meeting_id}/{filename}
```

Signed (pre-signed) URLs are generated for retrieval when `B2_USE_SIGNED_URLS=true` (default).

## Messaging

| Channel | Mechanism |
|---|---|
| Email | Gmail OAuth — user authorises once; backend sends via Gmail API |
| Telegram | Bot API — contacts must first `/start` the bot to receive messages |
| WhatsApp | `wa.me` deep links (no API key required for direct links) |

Bulk messaging uses template variables: `{{first_name}}`, `{{last_name}}`, `{{telegram_invite_link}}`, etc.

## Google Calendar

Two integration modes:
1. **Service account (recommended):** share a Google Calendar with the SA email; backend pushes events without user consent.
2. **Per-user OAuth:** each user connects their own Google account; tokens stored in `google_calendar_connections`.

## API Design

All endpoints are under `/api/`:

| Prefix | Router | Scope |
|---|---|---|
| `/api/auth` | `auth.py` | Registration, login, JWT, multi-password |
| `/api/biometric` | `biometric.py` | WebAuthn passkey registration + login |
| `/api/political` | `political.py` | Contacts, tags, questionnaires, psychometric, appointments |
| `/api/meetings` | `meetings.py` | Meeting CRUD, recording, transcription, analysis |
| `/api/messaging` | `messaging.py` | Gmail, Telegram, WhatsApp bulk send |
| `/api/projects` | `projects.py` | Projects, phases, tasks, activity |
| `/api/real-estate` | `real_estate.py` | Properties, clients, photos, documents |
| `/api/maps` | `maps.py` | Contact heatmap data |
| `/api/osint` | `osint.py` | OSINT enrichment |
| `/api/psychometric` | `psychometric.py` | Profiles, communication strategies |
| `/api/google-calendar` | `google_calendar.py` | OAuth flow, event sync |

Interactive API docs: **http://localhost:8000/docs**

## Scalability Notes

- SQLAlchemy async with asyncpg — non-blocking DB queries throughout
- Whisper transcription runs in a thread pool (CPU-bound)
- AI analysis calls are async HTTP (OpenRouter / Ollama)
- B2 uploads are synchronous (run in thread executor for large files)
- Connection pool: 10 base + 20 overflow (configurable)
- Neon transaction pooler: `prepared_statement_cache_size=0` applied automatically when `*-pooler.*` hostname detected
