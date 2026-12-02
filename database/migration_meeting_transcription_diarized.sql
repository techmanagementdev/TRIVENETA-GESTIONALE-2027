-- Structured diarized transcript (from whisper-diarization pipeline) + user mapping of anonymous speakers to contacts
ALTER TABLE meetings
  ADD COLUMN IF NOT EXISTS transcription_diarized JSONB,
  ADD COLUMN IF NOT EXISTS speaker_contact_map JSONB DEFAULT '{}'::jsonb;
