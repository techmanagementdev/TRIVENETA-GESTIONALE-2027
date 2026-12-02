-- DEPRECATED: global tag seeding is replaced by per-account seeding in
-- backend/app/services/tag_seed.py (ensure_system_tags_for_user).
-- Do not run this file against databases that use UNIQUE(created_by, name).
-- Kept for historical reference only.

-- Seed baseline tags for psychometric, engagement, leadership, influence
-- Idempotent inserts using ON CONFLICT DO NOTHING on unique name

INSERT INTO tags (name, category, color, description) VALUES
  ('Engagement: Alto', 'engagement', '#16a34a', 'Livello di coinvolgimento alto (partecipazione, proattività, attenzione, impegno)')
ON CONFLICT (name) DO NOTHING;

INSERT INTO tags (name, category, color, description) VALUES
  ('Engagement: Medio', 'engagement', '#f59e0b', 'Livello di coinvolgimento medio')
ON CONFLICT (name) DO NOTHING;

INSERT INTO tags (name, category, color, description) VALUES
  ('Engagement: Basso', 'engagement', '#ef4444', 'Livello di coinvolgimento basso')
ON CONFLICT (name) DO NOTHING;

INSERT INTO tags (name, category, color, description) VALUES
  ('Leadership: Forte', 'leadership', '#2563eb', 'Leadership efficace: visione, decisione, empowerment, comunicazione')
ON CONFLICT (name) DO NOTHING;

INSERT INTO tags (name, category, color, description) VALUES
  ('Leadership: Sviluppo', 'leadership', '#22c55e', 'Leadership in crescita, necessita consolidamento in alcune aree')
ON CONFLICT (name) DO NOTHING;

INSERT INTO tags (name, category, color, description) VALUES
  ('Leadership: Limitata', 'leadership', '#ef4444', 'Leadership limitata, preferisce ruoli operativi o di supporto')
ON CONFLICT (name) DO NOTHING;

INSERT INTO tags (name, category, color, description) VALUES
  ('Influenza: Alta', 'influence', '#7c3aed', 'Elevata capacità di influenza: persuasione, rete, credibilità, autorità')
ON CONFLICT (name) DO NOTHING;

INSERT INTO tags (name, category, color, description) VALUES
  ('Influenza: Media', 'influence', '#a855f7', 'Influenza efficace in contesti noti, da rafforzare in nuovi ambienti')
ON CONFLICT (name) DO NOTHING;

INSERT INTO tags (name, category, color, description) VALUES
  ('Influenza: Bassa', 'influence', '#d8b4fe', 'Bassa influenza, preferisce seguire piuttosto che orientare')
ON CONFLICT (name) DO NOTHING;

-- Generic psychometric umbrella tag to mark presence of profiles
INSERT INTO tags (name, category, color, description) VALUES
  ('Profilo Psicometrico', 'psychometric', '#0ea5e9', 'Il contatto dispone di uno o più profili psicometrici')
ON CONFLICT (name) DO NOTHING;

-- Enneagram Types (1–9)
INSERT INTO tags (name, category, color, description) VALUES
  ('Enneagram: Tipo 1 – Riformatore', 'enneagram', '#3b82f6', 'Ricerca qualità, correttezza, autocontrollo')
ON CONFLICT (name) DO NOTHING;
INSERT INTO tags (name, category, color, description) VALUES
  ('Enneagram: Tipo 2 – Aiutante', 'enneagram', '#22c55e', 'Cura degli altri, bisogno di essere utile e amato')
ON CONFLICT (name) DO NOTHING;
INSERT INTO tags (name, category, color, description) VALUES
  ('Enneagram: Tipo 3 – Realizzatore', 'enneagram', '#f59e0b', 'Orientato al successo, immagine e performance')
ON CONFLICT (name) DO NOTHING;
INSERT INTO tags (name, category, color, description) VALUES
  ('Enneagram: Tipo 4 – Individualista', 'enneagram', '#a855f7', 'Autenticità, unicità, profondità emotiva')
ON CONFLICT (name) DO NOTHING;
INSERT INTO tags (name, category, color, description) VALUES
  ('Enneagram: Tipo 5 – Investigatore', 'enneagram', '#06b6d4', 'Analisi, autonomia, gestione delle energie')
ON CONFLICT (name) DO NOTHING;
INSERT INTO tags (name, category, color, description) VALUES
  ('Enneagram: Tipo 6 – Leale', 'enneagram', '#10b981', 'Sicurezza, responsabilità, valutazione dei rischi')
ON CONFLICT (name) DO NOTHING;
INSERT INTO tags (name, category, color, description) VALUES
  ('Enneagram: Tipo 7 – Entusiasta', 'enneagram', '#ef4444', 'Ottimismo, varietà, pianificazione di possibilità')
ON CONFLICT (name) DO NOTHING;
INSERT INTO tags (name, category, color, description) VALUES
  ('Enneagram: Tipo 8 – Leader', 'enneagram', '#7c3aed', 'Decisione, controllo, protezione del gruppo')
ON CONFLICT (name) DO NOTHING;
INSERT INTO tags (name, category, color, description) VALUES
  ('Enneagram: Tipo 9 – Pacificatore', 'enneagram', '#64748b', 'Armonia, mediazione, stabilità')
ON CONFLICT (name) DO NOTHING;
