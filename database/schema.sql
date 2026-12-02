-- OSINT HUMINT - Database Schema
-- PostgreSQL 15+

-- Enable extensions
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pg_trgm"; -- For fuzzy text search
-- PostGIS is optional - uncomment if you have PostGIS installed
-- CREATE EXTENSION IF NOT EXISTS "postgis"; -- For geographic data

-- ============================================
-- COMMON TABLES (Shared between applications)
-- ============================================

-- Users and Authentication
CREATE TABLE users (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    email VARCHAR(255) UNIQUE NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    full_name VARCHAR(255),
    is_active BOOLEAN DEFAULT true,
    is_superuser BOOLEAN DEFAULT false,
    two_factor_enabled BOOLEAN DEFAULT false,
    two_factor_secret VARCHAR(255),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Applications (Real Estate, Political)
CREATE TABLE applications (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(100) UNIQUE NOT NULL,
    slug VARCHAR(100) UNIQUE NOT NULL,
    description TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- User-Application Access
CREATE TABLE user_applications (
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    application_id UUID REFERENCES applications(id) ON DELETE CASCADE,
    role VARCHAR(50) DEFAULT 'user',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, application_id)
);

-- ============================================
-- REAL ESTATE APPLICATION TABLES
-- ============================================

-- Properties (Immobili)
CREATE TABLE properties (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    code VARCHAR(100) UNIQUE NOT NULL,
    owner VARCHAR(255),
    address TEXT NOT NULL,
    zone VARCHAR(255), -- Tag/Area
    cadastral_data TEXT,
    description TEXT,
    sensible_notes TEXT, -- Max 1000 chars
    price DECIMAL(12, 2),
    status VARCHAR(50) DEFAULT 'active', -- active, inactive, sold, etc.
    is_active BOOLEAN DEFAULT true,
    -- Location: Use PostGIS POINT if available, otherwise use lat/lng
    -- Uncomment one of the following based on your setup:
    -- location POINT, -- PostGIS point for map (requires PostGIS extension)
    latitude NUMERIC(10, 8), -- Latitude (use if PostGIS not available)
    longitude NUMERIC(11, 8), -- Longitude (use if PostGIS not available)
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    created_by UUID REFERENCES users(id)
);

-- Property Photos
CREATE TABLE property_photos (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    property_id UUID REFERENCES properties(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    file_name VARCHAR(255),
    file_size INTEGER,
    mime_type VARCHAR(100),
    order_index INTEGER DEFAULT 0,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Property Documents
CREATE TABLE property_documents (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    property_id UUID REFERENCES properties(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    file_name VARCHAR(255),
    file_size INTEGER,
    mime_type VARCHAR(100),
    document_type VARCHAR(100), -- edil_manager, contract, etc.
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Clients (Real Estate)
CREATE TABLE real_estate_clients (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    first_name VARCHAR(255),
    last_name VARCHAR(255),
    phone VARCHAR(50),
    email VARCHAR(255),
    area_of_interest VARCHAR(255), -- Tag
    budget DECIMAL(12, 2),
    notes TEXT,
    status VARCHAR(50), -- presentation, visits, client_ok, etc.
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    created_by UUID REFERENCES users(id)
);

-- Appointments (Real Estate)
CREATE TABLE appointments (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    property_id UUID REFERENCES properties(id) ON DELETE SET NULL,
    client_id UUID REFERENCES real_estate_clients(id) ON DELETE SET NULL,
    title VARCHAR(255),
    start_time TIMESTAMP WITH TIME ZONE NOT NULL,
    end_time TIMESTAMP WITH TIME ZONE,
    notes TEXT,
    status VARCHAR(50) DEFAULT 'scheduled',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    created_by UUID REFERENCES users(id)
);

-- ============================================
-- POLITICAL/OSINT APPLICATION TABLES
-- ============================================

-- Contacts (Political/OSINT)
CREATE TABLE contacts (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    first_name VARCHAR(255),
    last_name VARCHAR(255),
    phone VARCHAR(50),
    email VARCHAR(255),
    telegram_chat_id VARCHAR(64),
    telegram_username VARCHAR(64),
    address TEXT,
    province VARCHAR(100),
    -- Location: Use PostGIS POINT if available, otherwise use lat/lng
    -- Uncomment one of the following based on your setup:
    -- location POINT, -- PostGIS point (requires PostGIS extension)
    latitude NUMERIC(10, 8), -- Latitude (use if PostGIS not available)
    longitude NUMERIC(11, 8), -- Longitude (use if PostGIS not available)
    profile_photo_path TEXT,
    notes TEXT,
    emergency_contacts JSONB, -- optional list of emergency contact objects
    confidence_level VARCHAR(50) DEFAULT 'low', -- low, medium, high, black (manual)
    enrichment_status VARCHAR(50) DEFAULT 'pending', -- pending, manual, osint, ai, completed
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    created_by UUID REFERENCES users(id)
);

-- Tags System (per-account catalog)
CREATE TABLE tags (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(255) NOT NULL,
    category VARCHAR(100), -- professional, age_range, behavioral, geographical, interest_group
    color VARCHAR(7), -- Hex color code
    description TEXT,
    created_by UUID REFERENCES users(id),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (created_by, name)
);

CREATE INDEX idx_tags_created_by ON tags(created_by);

-- Contact Tags
CREATE TABLE contact_tags (
    contact_id UUID REFERENCES contacts(id) ON DELETE CASCADE,
    tag_id UUID REFERENCES tags(id) ON DELETE CASCADE,
    level VARCHAR(50), -- top (leader), middle (management), low (participant)
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (contact_id, tag_id)
);

-- Interest Groups (per-account)
CREATE TABLE interest_groups (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(255) NOT NULL,
    description TEXT,
    tag_id UUID REFERENCES tags(id),
    created_by UUID REFERENCES users(id),
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_interest_groups_created_by ON interest_groups(created_by);

-- Contact Interest Groups
CREATE TABLE contact_interest_groups (
    contact_id UUID REFERENCES contacts(id) ON DELETE CASCADE,
    interest_group_id UUID REFERENCES interest_groups(id) ON DELETE CASCADE,
    role VARCHAR(50), -- leader, management, participant
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (contact_id, interest_group_id)
);

-- OSINT Enrichment Data
CREATE TABLE osint_data (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    contact_id UUID REFERENCES contacts(id) ON DELETE CASCADE,
    source VARCHAR(100), -- osint_api, ai_agent, manual
    data_type VARCHAR(100), -- social_media, public_records, etc.
    raw_data JSONB,
    processed_data JSONB,
    confidence_score DECIMAL(3, 2), -- 0.00 to 1.00
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Psychometric Profiles
CREATE TABLE psychometric_profiles (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    contact_id UUID REFERENCES contacts(id) ON DELETE CASCADE,
    profile_type VARCHAR(100), -- big5, need_for_cognition, ipc, bis_bas, locus_of_control
    scores JSONB NOT NULL,
    analysis_text TEXT,
    confidence_level VARCHAR(50),
    source VARCHAR(100), -- osint, meeting_analysis, questionnaire, manual
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Meetings (Political/OSINT)
CREATE TABLE meetings (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    title VARCHAR(255),
    description TEXT,
    start_time TIMESTAMP WITH TIME ZONE NOT NULL,
    end_time TIMESTAMP WITH TIME ZONE,
    scheduled_start TIMESTAMP WITH TIME ZONE, -- For scheduled recordings
    audio_file_path TEXT,
    transcription TEXT,
    transcription_diarized JSONB,
    speaker_contact_map JSONB DEFAULT '{}'::jsonb,
    transcription_summary TEXT,
    ai_summary TEXT,
    main_topic VARCHAR(255), -- AI-generated subtitle
    status VARCHAR(50) DEFAULT 'scheduled', -- scheduled, recording, completed, cancelled
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    created_by UUID REFERENCES users(id)
);

-- Meeting Participants
CREATE TABLE meeting_participants (
    meeting_id UUID REFERENCES meetings(id) ON DELETE CASCADE,
    contact_id UUID REFERENCES contacts(id) ON DELETE CASCADE,
    voice_id VARCHAR(255), -- For voice recognition
    participation_data JSONB, -- Engagement, speaking time, etc.
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (meeting_id, contact_id)
);

-- Meeting Documents
CREATE TABLE meeting_documents (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    meeting_id UUID REFERENCES meetings(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    file_name VARCHAR(255),
    file_size INTEGER,
    mime_type VARCHAR(100),
    analysis_data JSONB, -- AI analysis of document content
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Meeting Analysis
CREATE TABLE meeting_analysis (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    meeting_id UUID REFERENCES meetings(id) ON DELETE CASCADE,
    contact_id UUID REFERENCES contacts(id) ON DELETE CASCADE,
    analysis_type VARCHAR(100), -- sentiment, psychometric, communication_strategy
    data JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Psychometric Questionnaires
CREATE TABLE questionnaires (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(255) NOT NULL,
    type VARCHAR(100) NOT NULL, -- need_for_cognition, ipc, bis_bas, locus_of_control, big5
    questions JSONB NOT NULL,
    scoring_algorithm TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Questionnaire Responses
CREATE TABLE questionnaire_responses (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    questionnaire_id UUID REFERENCES questionnaires(id),
    contact_id UUID REFERENCES contacts(id) ON DELETE CASCADE,
    meeting_id UUID REFERENCES meetings(id) ON DELETE SET NULL,
    responses JSONB NOT NULL,
    scores JSONB,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Communication Strategies
CREATE TABLE communication_strategies (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    contact_id UUID REFERENCES contacts(id) ON DELETE CASCADE,
    strategy_type VARCHAR(100), -- individual, campaign, negotiation
    recommendations JSONB NOT NULL,
    tone_of_voice VARCHAR(255),
    topics_of_interest TEXT[],
    topics_to_avoid TEXT[],
    key_talking_points TEXT[],
    emotional_triggers JSONB,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Contact Documents
CREATE TABLE contact_documents (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    contact_id UUID REFERENCES contacts(id) ON DELETE CASCADE,
    file_path TEXT NOT NULL,
    file_name VARCHAR(255),
    file_size INTEGER,
    mime_type VARCHAR(100),
    title VARCHAR(255),
    analysis_data JSONB,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- ============================================
-- MULTIPROJECT DASHBOARD (Political OSINT)
-- ============================================

-- Projects (top level)
CREATE TABLE projects (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    name VARCHAR(255) NOT NULL,
    owner_id UUID REFERENCES users(id) ON DELETE SET NULL,
    description TEXT,
    project_order INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    created_by UUID REFERENCES users(id)
);

-- Phases (middle level - belong to project)
CREATE TABLE phases (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name VARCHAR(255) NOT NULL,
    phase_order INTEGER DEFAULT 0,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

-- Tasks (operational level - belong to phase)
CREATE TABLE tasks (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    phase_id UUID NOT NULL REFERENCES phases(id) ON DELETE CASCADE,
    name VARCHAR(500),
    description TEXT,
    task_order INTEGER DEFAULT 0,
    priority VARCHAR(50) DEFAULT 'media',  -- alta, media, bassa
    assigned_to UUID REFERENCES contacts(id) ON DELETE SET NULL,
    status VARCHAR(50) DEFAULT 'todo',  -- todo, in_progress, done
    note TEXT,
    completed_at TIMESTAMP WITH TIME ZONE,
    planned_progress INTEGER DEFAULT 0,  -- 0-100
    actual_progress INTEGER DEFAULT 0,   -- 0-100
    start_date DATE,
    end_date DATE,
    start_datetime TIMESTAMP WITH TIME ZONE,
    due_datetime TIMESTAMP WITH TIME ZONE,
    deadline_calendar_appointment_ids UUID[] NOT NULL DEFAULT '{}',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    created_by UUID REFERENCES users(id)
);

-- Task activity (changes, comments) - CET/CEST via TIMESTAMPTZ
CREATE TABLE task_activity (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    task_id UUID NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    user_id UUID REFERENCES users(id) ON DELETE SET NULL,
    activity_type VARCHAR(50) NOT NULL,
    field_name VARCHAR(100),
    old_value TEXT,
    new_value TEXT,
    content TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_task_activity_task ON task_activity(task_id);
CREATE INDEX idx_task_activity_created ON task_activity(created_at);

-- Project news cache (RapidAPI Global Economy News + AI ranking)
CREATE TABLE project_news_refresh (
    project_id UUID PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    topic_query TEXT,
    status VARCHAR(32) NOT NULL DEFAULT 'empty',
    error_message TEXT,
    fetched_at TIMESTAMP WITH TIME ZONE,
    expires_at TIMESTAMP WITH TIME ZONE,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE project_news_items (
    id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    project_id UUID NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    external_id VARCHAR(512),
    title VARCHAR(1000) NOT NULL,
    url TEXT NOT NULL,
    source VARCHAR(255),
    image_url TEXT,
    summary TEXT,
    published_at TIMESTAMP WITH TIME ZONE,
    relevance_score DOUBLE PRECISION NOT NULL DEFAULT 0,
    is_featured BOOLEAN NOT NULL DEFAULT FALSE,
    rank_order INTEGER NOT NULL DEFAULT 0,
    fetched_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX idx_project_news_items_project_rank ON project_news_items(project_id, rank_order ASC);
CREATE INDEX idx_project_news_refresh_expires ON project_news_refresh(expires_at);
CREATE UNIQUE INDEX uq_project_news_items_project_url ON project_news_items(project_id, url);

-- ============================================
-- INDEXES FOR PERFORMANCE
-- ============================================

-- Users
CREATE INDEX idx_users_email ON users(email);
CREATE INDEX idx_users_active ON users(is_active);

-- Properties
CREATE INDEX idx_properties_code ON properties(code);
CREATE INDEX idx_properties_status ON properties(status);
CREATE INDEX idx_properties_active ON properties(is_active);
-- Location indexes (uncomment based on your setup)
-- For PostGIS:
-- CREATE INDEX idx_properties_location ON properties USING GIST(location);
-- For lat/lng columns:
CREATE INDEX idx_properties_lat_lng ON properties(latitude, longitude);
CREATE INDEX idx_properties_zone ON properties(zone);

-- Appointments
CREATE INDEX idx_appointments_start_time ON appointments(start_time);
CREATE INDEX idx_appointments_property ON appointments(property_id);
CREATE INDEX idx_appointments_client ON appointments(client_id);

-- Contacts
CREATE INDEX idx_contacts_name ON contacts USING GIN(to_tsvector('italian', COALESCE(first_name, '') || ' ' || COALESCE(last_name, '')));
CREATE INDEX idx_contacts_phone ON contacts(phone);
CREATE INDEX idx_contacts_email ON contacts(email);
-- Location indexes (uncomment based on your setup)
-- For PostGIS:
-- CREATE INDEX idx_contacts_location ON contacts USING GIST(location);
-- For lat/lng columns:
CREATE INDEX idx_contacts_lat_lng ON contacts(latitude, longitude);
CREATE INDEX idx_contacts_province ON contacts(province);

-- Tags
CREATE INDEX idx_tags_category ON tags(category);
CREATE INDEX idx_tags_name ON tags(name);

-- Meetings
CREATE INDEX idx_meetings_start_time ON meetings(start_time);
CREATE INDEX idx_meetings_status ON meetings(status);

-- Psychometric Profiles
CREATE INDEX idx_psychometric_contact ON psychometric_profiles(contact_id);
CREATE INDEX idx_psychometric_type ON psychometric_profiles(profile_type);

-- Multiproject
CREATE INDEX idx_projects_owner ON projects(owner_id);
CREATE INDEX idx_phases_project ON phases(project_id);
CREATE INDEX idx_phases_order ON phases(project_id, phase_order);
CREATE INDEX idx_tasks_phase ON tasks(phase_id);
CREATE INDEX idx_tasks_assigned ON tasks(assigned_to);
CREATE INDEX idx_tasks_dates ON tasks(start_date, end_date);

-- ============================================
-- FUNCTIONS AND TRIGGERS
-- ============================================

-- Update timestamp trigger
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ language 'plpgsql';

-- Apply update triggers
CREATE TRIGGER update_properties_updated_at BEFORE UPDATE ON properties
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER update_contacts_updated_at BEFORE UPDATE ON contacts
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER update_meetings_updated_at BEFORE UPDATE ON meetings
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER update_projects_updated_at BEFORE UPDATE ON projects
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER update_phases_updated_at BEFORE UPDATE ON phases
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE TRIGGER update_tasks_updated_at BEFORE UPDATE ON tasks
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

-- ============================================
-- INITIAL DATA
-- ============================================

INSERT INTO applications (name, slug, description) VALUES
    ('Real Estate Management', 'real-estate', 'Property and client management system'),
    ('Political OSINT HUMINT', 'political', 'OSINT and HUMINT intelligence gathering and analysis platform');


