# Project Structure

## Directory Layout

```
OSINT/
├── backend/
│   ├── app/
│   │   ├── core/
│   │   │   ├── config.py           # All env var definitions (Pydantic Settings)
│   │   │   └── security.py         # JWT, bcrypt helpers
│   │   ├── models/
│   │   │   ├── contact.py          # Contact, OSINTData, ContactDocument
│   │   │   ├── meeting.py          # Meeting, MeetingParticipant, MeetingDocument, MeetingAnalysis
│   │   │   ├── psychometric.py     # PsychometricProfile, CommunicationStrategy, Questionnaire, QuestionnaireResponse
│   │   │   ├── tag.py              # Tag, ContactTag, InterestGroup
│   │   │   ├── user.py             # User
│   │   │   ├── property.py         # Property, PropertyPhoto, Appointment, etc.
│   │   │   ├── project.py          # Project, Phase, Task, TaskActivity
│   │   │   ├── google_calendar.py  # GoogleCalendarConnection
│   │   │   ├── webauthn.py         # WebAuthnCredential, WebAuthnChallenge
│   │   │   └── appointment_task_link.py
│   │   ├── routers/
│   │   │   ├── auth.py             # /api/auth — registration, login, JWT, multi-password
│   │   │   ├── biometric.py        # /api/biometric — WebAuthn passkey flows
│   │   │   ├── political.py        # /api/political — contacts, profile extraction, questionnaires, appointments
│   │   │   ├── meetings.py         # /api/meetings — recording, transcription, analysis, documents
│   │   │   ├── messaging.py        # /api/messaging — Gmail, Telegram, WhatsApp bulk send
│   │   │   ├── projects.py         # /api/projects — projects, phases, tasks
│   │   │   ├── real_estate.py      # /api/real-estate — properties, clients, photos
│   │   │   ├── maps.py             # /api/maps — contact geo data for heatmaps
│   │   │   ├── osint.py            # /api/osint — enrichment framework
│   │   │   ├── psychometric.py     # /api/psychometric — profiles, strategies
│   │   │   ├── google_calendar.py  # /api/google-calendar — OAuth + event sync
│   │   │   ├── contact.py          # /api/contact — vCard/contact import helpers
│   │   │   ├── tags.py             # /api/tags
│   │   │   └── phone_verification.py
│   │   ├── services/
│   │   │   ├── contact_extraction_service.py   # Two-pass AI profile extraction
│   │   │   ├── meeting_analysis_service.py     # Per-person opinion/sentiment analysis
│   │   │   ├── whisper_service.py              # Audio transcription (OpenAI Whisper)
│   │   │   ├── whisper_diarization_service.py  # whisper-diarization subprocess wrapper
│   │   │   ├── speaker_diarization_pyannote.py # pyannote.audio diarization
│   │   │   ├── psychometric_scoring.py         # Questionnaire scoring algorithms
│   │   │   ├── gmail_send_service.py           # Gmail OAuth bulk send
│   │   │   ├── telegram_send_service.py        # Telegram Bot API bulk send
│   │   │   ├── telegram_invite_link.py         # Per-contact Telegram invite URLs
│   │   │   ├── telegram_webhook_handler.py     # Incoming Telegram updates
│   │   │   ├── google_calendar_service.py      # Calendar CRUD (service account)
│   │   │   ├── google_oauth_service.py         # OAuth token management
│   │   │   ├── google_service_account.py       # SA credentials + calendar client
│   │   │   ├── geocoding_service.py            # Address → lat/lng (Nominatim)
│   │   │   ├── ai_service.py                   # Shared AI call helpers
│   │   │   ├── b2_service.py                   # Backblaze B2 generic helpers
│   │   │   ├── sms_service.py                  # SMS (stub / Twilio)
│   │   │   ├── phone_service.py                # Phone number utilities
│   │   │   ├── meeting_cleanup.py              # Orphan recording cleanup
│   │   │   ├── task_deadline_calendar.py       # Task → calendar event sync
│   │   │   └── appointment_task_links.py
│   │   └── utils/
│   │       ├── photo_upload.py         # Backblaze B2 upload (real estate bucket)
│   │       ├── document_upload.py      # Backblaze B2 upload (political bucket)
│   │       ├── political_b2_storage.py # Political bucket credentials + client
│   │       ├── b2_diagnostics.py       # B2 connection diagnostics endpoint
│   │       ├── datetime_api.py         # ISO datetime serialisation helpers
│   │       ├── file_utils.py           # MIME detection, safe filenames
│   │       ├── message_template.py     # Template token rendering ({{first_name}} etc.)
│   │       └── vcard_parser.py         # vCard / phone contact import
│   ├── database.py             # Async engine, session, startup migrations
│   ├── main.py                 # FastAPI app, router registration, lifespan
│   └── requirements.txt
│
├── frontend/
│   ├── political/                          # OSINT / HUMINT app → :3001
│   │   ├── app/
│   │   │   ├── page.tsx                    # Home / redirect
│   │   │   ├── contacts/
│   │   │   │   ├── page.tsx               # Contacts list + bulk import
│   │   │   │   ├── gruppi/page.tsx         # Interest groups + bulk messaging
│   │   │   │   └── [id]/page.tsx          # Contact detail (profile, AI extraction, meetings)
│   │   │   ├── meetings/
│   │   │   │   ├── page.tsx               # Meetings list
│   │   │   │   ├── [id]/page.tsx          # Meeting detail + analysis dashboard
│   │   │   │   └── start-now/page.tsx     # Recording UI (MeetingRecorder)
│   │   │   ├── calendar/page.tsx           # Full calendar view
│   │   │   ├── appointments/page.tsx       # Appointments list
│   │   │   ├── analysis/page.tsx           # Psychometric analysis dashboard
│   │   │   ├── map/page.tsx               # Contact heatmap
│   │   │   ├── schema/page.tsx            # DB schema visualisation
│   │   │   ├── mock/page.tsx              # Mock data mode UI
│   │   │   ├── preview/page.tsx           # Feature previews
│   │   │   └── auth/ · login/ · account/  # Auth pages
│   │   ├── components/
│   │   │   ├── ContactsList.tsx            # Contact table with filters + selection
│   │   │   ├── AppointmentModal.tsx        # Schedule meeting (with participant pre-fill)
│   │   │   ├── BulkMessagingBar.tsx        # Gmail / Telegram / WhatsApp bulk send
│   │   │   ├── MeetingAnalysisDashboard.tsx
│   │   │   ├── MultiprojectTaskTable.tsx   # Gantt-style project board
│   │   │   ├── MeetingRecorder.tsx         # Audio recording + live transcript
│   │   │   └── ...
│   │   └── lib/
│   │       └── api.ts                      # All API client functions
│   │
│   └── real-estate/                        # Real Estate app → :3000
│       ├── app/
│       │   ├── page.tsx                    # Weekly agenda
│       │   ├── properties/                 # Property list + detail
│       │   └── clients/                    # Client management
│       └── lib/api.ts
│
├── database/
│   ├── schema.sql                          # Complete PostgreSQL schema (source of truth)
│   ├── migration_neon_multiproject_full.sql
│   ├── migration_add_emergency_contacts.sql
│   ├── migration_google_calendar.sql
│   └── biometric_schema.sql
│
├── docker-compose.yml
├── env.template                            # All env vars with descriptions
└── *.md
```

## Political / OSINT App — Key Pages

### `/contacts` — Contact List
- Table with search, province, tag, and confidence-level filters
- Checkbox multi-select with bulk delete
- Each row links to the contact detail page

### `/contacts/[id]` — Contact Detail
- **Header:** profile photo (click to upload → Backblaze B2), name, tags
- **Action buttons:** messaging dropdown (Gmail/WhatsApp/Telegram), meetings history modal, schedule meeting modal, start recording, AI extract, AI fill questionnaires, save profile
- **Left sidebar (scrollable):** 30 accordion sections covering all CRM fields:
  - Profilo demografico, Dati personali, Contatti di emergenza, Indirizzi precedenti
  - Esperienze lavorative, Istruzione, Lingue, Competenze, Preferenze di lavoro
  - Disponibilità, Certificazioni, Progetti, Riferimenti, Hobby e interessi
  - Social media e portfolio, Dati geografici, Relazioni e reti sociali
  - Identità personale & comportamentale, Emozioni e benessere, Motivazioni e obiettivi
  - Abitudini, Limitazioni e sfide, Abitudini negative, Finanze personali
  - Piani di vita, Religione e spiritualità
  - Dichiarazioni legali (manual-only), Preferenze di comunicazione, Note aggiuntive, Dettagli cura
- **Right panel:** AI overview cards — opinions, insights, strengths, risks, communication strategy, psychometric profiles, recent meetings, timeline
- **Extraction confidence badge:** indicates data reliability (none/low/medium/high + direct quote count)

### `/meetings/[id]` — Meeting Detail
- Transcript viewer with speaker assignment (drag/click to assign contact to speaker)
- Analysis dashboard (per-person breakdown, sentiment, decisions, risks)
- Document attachments
- Questionnaire responses linked to this meeting

### `/meetings/start-now` — Recording
- Live audio capture with waveform
- Real-time partial transcript
- Participant list with speaker assignment

### `/contacts/gruppi` — Interest Groups + Bulk Messaging
- Group contacts by interest tags
- Send Gmail / Telegram / WhatsApp to all selected contacts using template messages

## API Reference (Political)

| Method | Path | Description |
|---|---|---|
| GET | `/api/political/contacts` | List contacts (search, tag, province, confidence filters) |
| POST | `/api/political/contacts` | Create contact |
| GET | `/api/political/contacts/{id}` | Contact detail with profile, meetings, questionnaires |
| PUT | `/api/political/contacts/{id}` | Update contact basic fields |
| DELETE | `/api/political/contacts` | Bulk delete contacts |
| POST | `/api/political/contacts/{id}/photo` | Upload profile photo → B2 |
| PUT | `/api/political/contacts/{id}/profile-data` | Save profile_data (JSONB merge) |
| POST | `/api/political/contacts/{id}/extract-profile` | Trigger AI two-pass extraction |
| POST | `/api/political/contacts/{id}/fill-questionnaires` | AI pre-fill all questionnaires |
| POST | `/api/political/contacts/import` | Bulk import (CSV/Excel/vCard) |
| GET | `/api/meetings` | List meetings |
| POST | `/api/meetings/start-recording` | Create meeting in recording state |
| POST | `/api/meetings/{id}/stop-recording` | Stop, upload audio, transcribe |
| POST | `/api/meetings/{id}/analyze` | Run AI meeting analysis |
| POST | `/api/meetings/{id}/participants` | Add participant contact |
| POST | `/api/political/appointments` | Create appointment |

## Database Migrations

The project does **not** use Alembic. Schema changes are managed as:

1. **`database/schema.sql`** — full schema, used for fresh installs
2. **`database/migration_*.sql`** — incremental, idempotent (`IF NOT EXISTS`)
3. **`database.py` startup migrations** — additive column additions run automatically on every backend start (currently adds `profile_data JSONB` to contacts)

To apply a migration manually:
```bash
psql "$DATABASE_URL" -f database/migration_neon_multiproject_full.sql
```

Or paste the file contents into the Neon SQL Editor.
