-- Fully replace psychometric questionnaires with Italian versions
-- Safe, deterministic replacement using DELETE + INSERT with stable UUIDs
BEGIN;

-- Temporarily drop FK to allow re-pointing responses and replacing questionnaires
DO $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM information_schema.table_constraints 
    WHERE constraint_name = 'questionnaire_responses_questionnaire_id_fkey'
      AND table_name = 'questionnaire_responses'
  ) THEN
    ALTER TABLE questionnaire_responses DROP CONSTRAINT questionnaire_responses_questionnaire_id_fkey;
  END IF;
END$$;

-- Repoint existing responses to the new stable IDs per type
UPDATE questionnaire_responses SET questionnaire_id = 'a1b2c3d4-e5f6-7890-abcd-ef1234567890'
WHERE questionnaire_id IN (SELECT id FROM questionnaires WHERE type = 'Cacioppo1982');

UPDATE questionnaire_responses SET questionnaire_id = 'b2c3d4e5-f6a7-8901-bcde-f23456789012'
WHERE questionnaire_id IN (SELECT id FROM questionnaires WHERE type = 'IPIP-IPC');

UPDATE questionnaire_responses SET questionnaire_id = 'c3d4e5f6-a7b8-9012-cdef-345678901234'
WHERE questionnaire_id IN (SELECT id FROM questionnaires WHERE type = 'BIS_BAS');

UPDATE questionnaire_responses SET questionnaire_id = 'd4e5f6a7-b8c9-0123-defa-456789012345'
WHERE questionnaire_id IN (SELECT id FROM questionnaires WHERE type = 'Levenson1981');

UPDATE questionnaire_responses SET questionnaire_id = 'e1f2a3b4-c5d6-7890-aaaa-bb1234567890'
WHERE questionnaire_id IN (SELECT id FROM questionnaires WHERE type = 'Engagement');

UPDATE questionnaire_responses SET questionnaire_id = 'f2a3b4c5-d6e7-8901-bbbb-cc2345678901'
WHERE questionnaire_id IN (SELECT id FROM questionnaires WHERE type = 'Leadership');

UPDATE questionnaire_responses SET questionnaire_id = 'a3b4c5d6-e7f8-9012-cccc-dd3456789012'
WHERE questionnaire_id IN (SELECT id FROM questionnaires WHERE type = 'Influence');

UPDATE questionnaire_responses SET questionnaire_id = 'b4c5d6e7-f8a9-0123-dddd-ee4567890123'
WHERE questionnaire_id IN (SELECT id FROM questionnaires WHERE type = 'Enneagram');

-- Remove existing entries for these types
DELETE FROM questionnaires WHERE type IN (
  'Cacioppo1982','IPIP-IPC','BIS_BAS','Levenson1981','Engagement','Leadership','Influence','Enneagram'
);

-- Need for Cognition (Cacioppo, 1982) – Italian
INSERT INTO questionnaires (id, name, type, questions, scoring_algorithm) VALUES
(
  'a1b2c3d4-e5f6-7890-abcd-ef1234567890',
  'Need for Cognition (Cacioppo, 1982)',
  'Cacioppo1982',
  $json$[
    {"question": "Preferisco problemi complessi a quelli semplici.", "category": "Bisogno di Cognizione", "reverse": false, "formula": null},
    {"question": "Mi piace avere la responsabilità di gestire situazioni che richiedono molto pensiero.", "category": "Bisogno di Cognizione", "reverse": false, "formula": null},
    {"question": "Pensare non è la mia idea di divertimento.", "category": "Bisogno di Cognizione", "reverse": true, "formula": null},
    {"question": "Preferisco fare qualcosa che richiede poco pensiero rispetto a qualcosa che metterebbe alla prova le mie capacità di ragionamento.", "category": "Bisogno di Cognizione", "reverse": true, "formula": null},
    {"question": "Cerco di anticipare ed evitare situazioni in cui potrei dover pensare in profondità a qualcosa.", "category": "Bisogno di Cognizione", "reverse": true, "formula": null},
    {"question": "Trovo soddisfazione nel riflettere intensamente e per molte ore.", "category": "Bisogno di Cognizione", "reverse": false, "formula": null},
    {"question": "Penso intensamente solo quanto necessario.", "category": "Bisogno di Cognizione", "reverse": true, "formula": null},
    {"question": "Preferisco pensare a piccoli progetti quotidiani piuttosto che a quelli a lungo termine.", "category": "Bisogno di Cognizione", "reverse": true, "formula": null},
    {"question": "Mi piacciono i compiti che richiedono poco pensiero una volta imparati.", "category": "Bisogno di Cognizione", "reverse": true, "formula": null},
    {"question": "Mi attrae l'idea di affidarmi al pensiero per emergere.", "category": "Bisogno di Cognizione", "reverse": false, "formula": null},
    {"question": "Mi piace molto trovare nuove soluzioni ai problemi.", "category": "Bisogno di Cognizione", "reverse": false, "formula": null},
    {"question": "Imparare nuovi modi di pensare non mi entusiasma molto.", "category": "Bisogno di Cognizione", "reverse": true, "formula": null},
    {"question": "Preferisco una vita piena di enigmi da risolvere.", "category": "Bisogno di Cognizione", "reverse": false, "formula": null},
    {"question": "Trovo attraente l'idea di pensare in modo astratto.", "category": "Bisogno di Cognizione", "reverse": false, "formula": null},
    {"question": "Preferisco un compito intellettuale, difficile e importante rispetto a uno che richiede poco pensiero.", "category": "Bisogno di Cognizione", "reverse": false, "formula": null},
    {"question": "Provo sollievo più che soddisfazione dopo un compito che ha richiesto molto sforzo mentale.", "category": "Bisogno di Cognizione", "reverse": true, "formula": null},
    {"question": "Mi basta che qualcosa funzioni; non mi interessa come o perché.", "category": "Bisogno di Cognizione", "reverse": true, "formula": null},
    {"question": "Rifletto spesso su questioni anche quando non mi riguardano personalmente.", "category": "Bisogno di Cognizione", "reverse": false, "formula": null}
  ]$json$::jsonb,
  $desc$Descrizione: misura il piacere per l'attività cognitiva e la tendenza a impegnarsi in pensiero complesso. Valuta la faccia: Bisogno di Cognizione (reverse applicati). Punteggi alti = maggiore coinvolgimento cognitivo.$desc$
);

-- IPIP-IPC – Italian
INSERT INTO questionnaires (id, name, type, questions, scoring_algorithm) VALUES
(
  'b2c3d4e5-f6a7-8901-bcde-f23456789012',
  'IPC (Interpersonal Circumplex)',
  'IPIP-IPC',
  $json$[
    {"question": "Prendo il comando.", "category": "Dominanza", "reverse": false, "formula": null},
    {"question": "Ho una personalità forte.", "category": "Dominanza", "reverse": false, "formula": null},
    {"question": "So come affascinare le persone.", "category": "Dominanza", "reverse": false, "formula": null},
    {"question": "Faccio amicizia facilmente.", "category": "Calore", "reverse": false, "formula": null},
    {"question": "Mi sento a mio agio tra le persone.", "category": "Calore", "reverse": false, "formula": null},
    {"question": "Mi apro rapidamente con gli altri.", "category": "Calore", "reverse": false, "formula": null},
    {"question": "Sono silenzioso con gli sconosciuti.", "category": "Introversione", "reverse": false, "formula": null},
    {"question": "Resto sullo sfondo.", "category": "Introversione", "reverse": false, "formula": null},
    {"question": "Non mi piace attirare l'attenzione su di me.", "category": "Introversione", "reverse": false, "formula": null},
    {"question": "Ho un cuore tenero.", "category": "Tolleranza", "reverse": false, "formula": null},
    {"question": "Dedico tempo agli altri.", "category": "Tolleranza", "reverse": false, "formula": null},
    {"question": "Sento le emozioni degli altri.", "category": "Tolleranza", "reverse": false, "formula": null},
    {"question": "Non sono interessato ai problemi degli altri.", "category": "Insensibilità", "reverse": false, "formula": null},
    {"question": "In realtà non sono interessato agli altri.", "category": "Insensibilità", "reverse": false, "formula": null},
    {"question": "Provo poca preoccupazione per gli altri.", "category": "Insensibilità", "reverse": false, "formula": null},
    {"question": "Sono l'anima della festa.", "category": "Socievolezza", "reverse": false, "formula": null},
    {"question": "Parlo con molte persone diverse alle feste.", "category": "Socievolezza", "reverse": false, "formula": null},
    {"question": "Non mi dispiace essere al centro dell'attenzione.", "category": "Socievolezza", "reverse": false, "formula": null},
    {"question": "Lascio che siano gli altri a prendere le decisioni.", "category": "Sottomissione", "reverse": false, "formula": null},
    {"question": "Non dedico tempo agli altri.", "category": "Denigrazione", "reverse": false, "formula": null}
  ]$json$::jsonb,
  $desc$Descrizione: l'Interpersonal Circumplex misura lo stile interpersonale lungo gli assi Agenzia (Dominanza) e Comunione (Calore). Valuta facce: Dominanza, Calore, Introversione, Tolleranza, Insensibilità, Socievolezza, Sottomissione, Denigrazione. Scoring binario (>0=1).$desc$
);

-- BIS/BAS – Italian
INSERT INTO questionnaires (id, name, type, questions, scoring_algorithm) VALUES
(
  'c3d4e5f6-a7b8-9012-cdef-345678901234',
  'BIS/BAS (Behavioral Inhibition / Activation)',
  'BIS_BAS',
  $json$[
    {"question": "Mi preoccupa commettere errori.", "category": "BIS", "reverse": false, "formula": null},
    {"question": "Le critiche o i rimproveri mi fanno soffrire molto.", "category": "BIS", "reverse": false, "formula": null},
    {"question": "Mi sento molto preoccupato o turbato quando penso o so che qualcuno è arrabbiato con me.", "category": "BIS", "reverse": false, "formula": null},
    {"question": "Anche se sta per capitarmi qualcosa di brutto, raramente provo paura o nervosismo.", "category": "BIS", "reverse": true, "formula": null},
    {"question": "Mi preoccupo quando penso di aver fatto male qualcosa.", "category": "BIS", "reverse": false, "formula": null},
    {"question": "Ho pochissime paure rispetto ai miei amici.", "category": "BIS", "reverse": true, "formula": null},
    {"question": "Quando ottengo ciò che voglio, mi sento eccitato ed energico.", "category": "BAS Risposta alla Ricompensa", "reverse": false, "formula": null},
    {"question": "Quando sto andando bene in qualcosa, adoro continuare.", "category": "BAS Risposta alla Ricompensa", "reverse": false, "formula": null},
    {"question": "Quando mi capitano cose belle, mi influenzano molto.", "category": "BAS Risposta alla Ricompensa", "reverse": false, "formula": null},
    {"question": "Faccio di tutto per ottenere ciò che desidero.", "category": "BAS Spinta", "reverse": false, "formula": null},
    {"question": "Se vedo un'opportunità per ottenere ciò che voglio, agisco subito.", "category": "BAS Spinta", "reverse": false, "formula": null},
    {"question": "Quando voglio qualcosa, di solito do il massimo per ottenerla.", "category": "BAS Spinta", "reverse": false, "formula": null},
    {"question": "Sono sempre disposto a provare qualcosa di nuovo se penso che sarà divertente.", "category": "BAS Ricerca del Divertimento", "reverse": false, "formula": null},
    {"question": "Desidero eccitazione e nuove sensazioni.", "category": "BAS Ricerca del Divertimento", "reverse": false, "formula": null},
    {"question": "Spesso faccio cose solo perché potrebbero essere divertenti.", "category": "BAS Ricerca del Divertimento", "reverse": false, "formula": null},
    {"question": "Agisco spesso d'impulso.", "category": "BAS Ricerca del Divertimento", "reverse": false, "formula": null}
  ]$json$::jsonb,
  $desc$Descrizione: BIS/BAS misurano evitamento (BIS) e approccio (BAS). Valuta facce: BIS, BAS Spinta, BAS Ricerca del Divertimento, BAS Risposta alla Ricompensa. Punteggi alti BIS = sensibilità alla punizione; BAS = motivazione all'approccio.$desc$
);

-- Levenson Locus of Control – Italian
INSERT INTO questionnaires (id, name, type, questions, scoring_algorithm) VALUES
(
  'd4e5f6a7-b8c9-0123-defa-456789012345',
  'Levenson Locus of Control (1981)',
  'Levenson1981',
  $json$[
    {"question": "Diventare leader dipende soprattutto dalle mie capacità.", "category": "Internalità", "reverse": false, "formula": null},
    {"question": "Quando faccio piani, sono quasi certo di riuscire a realizzarli.", "category": "Internalità", "reverse": false, "formula": null},
    {"question": "Ciò che mi accade dipende da me.", "category": "Internalità", "reverse": false, "formula": null},
    {"question": "La mia vita è determinata dalle mie azioni.", "category": "Internalità", "reverse": false, "formula": null},
    {"question": "Quando ottengo ciò che voglio, di solito è perché ho lavorato duramente.", "category": "Internalità", "reverse": false, "formula": null},
    {"question": "La mia vita è principalmente controllata da persone potenti.", "category": "Altri Potenti", "reverse": false, "formula": null},
    {"question": "Sento che ciò che accade nella mia vita è perlopiù determinato da persone influenti.", "category": "Altri Potenti", "reverse": false, "formula": null},
    {"question": "Anche se ho capacità, non mi affideranno responsabilità di leadership senza le giuste conoscenze.", "category": "Altri Potenti", "reverse": false, "formula": null},
    {"question": "Per far funzionare i miei piani, mi assicuro che siano in linea con i desideri di chi ha potere su di me.", "category": "Altri Potenti", "reverse": false, "formula": null},
    {"question": "La mia vita è principalmente controllata da eventi casuali.", "category": "Caso", "reverse": false, "formula": null},
    {"question": "Quando ottengo ciò che voglio, di solito è perché sono fortunato.", "category": "Caso", "reverse": false, "formula": null},
    {"question": "Se ho o meno un incidente dipende soprattutto da quanto sono un buon guidatore.", "category": "Caso", "reverse": true, "formula": null},
    {"question": "Spesso sento di avere poca influenza sul comportamento degli altri verso di me.", "category": "Caso", "reverse": false, "formula": null},
    {"question": "Non è sempre saggio pianificare troppo in anticipo: molte cose dipendono dalla fortuna o dalla sfortuna.", "category": "Caso", "reverse": false, "formula": null},
    {"question": "Ottenere ciò che voglio ha poco o nulla a che fare con la fortuna.", "category": "Caso", "reverse": true, "formula": null},
    {"question": "Mi è impossibile credere che caso o fortuna giochino un ruolo importante nella mia vita.", "category": "Caso", "reverse": true, "formula": null}
  ]$json$::jsonb,
  $desc$Descrizione: Locus of Control di Levenson misura la percezione del controllo: Interno vs Esterno (Altri Potenti, Caso). Valuta facce: Internalità, Altri Potenti, Caso. Punteggi più alti in Internalità = controllo personale.$desc$
);

-- Engagement – Italian
INSERT INTO questionnaires (id, name, type, questions, scoring_algorithm) VALUES
(
  'e1f2a3b4-c5d6-7890-aaaa-bb1234567890',
  'Indice di Coinvolgimento (Engagement)',
  'Engagement',
  $json$[
    {"question": "Partecipo attivamente alle riunioni.", "category": "Partecipazione Attiva", "reverse": false, "formula": null},
    {"question": "Contribuisco con idee e suggerimenti durante gli incontri.", "category": "Partecipazione Attiva", "reverse": false, "formula": null},
    {"question": "Tendo a restare passivo e ascoltare senza intervenire.", "category": "Partecipazione Attiva", "reverse": true, "formula": null},

    {"question": "Mi offro spontaneamente per supportare azioni dopo le riunioni.", "category": "Proattività", "reverse": false, "formula": null},
    {"question": "Cerco attivamente soluzioni ai problemi discussi.", "category": "Proattività", "reverse": false, "formula": null},
    {"question": "Aspetto che siano gli altri a decidere i passi successivi.", "category": "Proattività", "reverse": true, "formula": null},

    {"question": "Mantengo l'attenzione per tutta la durata della riunione.", "category": "Attenzione", "reverse": false, "formula": null},
    {"question": "Prendo appunti e sintetizzo i punti chiave.", "category": "Attenzione", "reverse": false, "formula": null},
    {"question": "Mi distraggo facilmente durante le discussioni.", "category": "Attenzione", "reverse": true, "formula": null},

    {"question": "Mi impegno a rispettare le responsabilità concordate.", "category": "Impegno", "reverse": false, "formula": null},
    {"question": "Consegno tempestivamente quanto promesso.", "category": "Impegno", "reverse": false, "formula": null},
    {"question": "Rimando spesso le attività assegnate.", "category": "Impegno", "reverse": true, "formula": null}
  ]$json$::jsonb,
  $desc$Engagement: media per categoria (Partecipazione Attiva, Proattività, Attenzione, Impegno). Punteggi più alti indicano maggiore coinvolgimento complessivo.$desc$
);

-- Leadership – Italian
INSERT INTO questionnaires (id, name, type, questions, scoring_algorithm) VALUES
(
  'f2a3b4c5-d6e7-8901-bbbb-cc2345678901',
  'Autovalutazione della Leadership',
  'Leadership',
  $json$[
    {"question": "Comunico una visione chiara e motivante.", "category": "Visione", "reverse": false, "formula": null},
    {"question": "Definisco obiettivi realistici e misurabili.", "category": "Visione", "reverse": false, "formula": null},
    {"question": "Fatico a collegare le attività alla strategia.", "category": "Visione", "reverse": true, "formula": null},

    {"question": "Prendo decisioni tempestive anche in condizioni di incertezza.", "category": "Decisione", "reverse": false, "formula": null},
    {"question": "Valuto rischi e alternative prima di decidere.", "category": "Decisione", "reverse": false, "formula": null},
    {"question": "Rimando le decisioni finché possibile.", "category": "Decisione", "reverse": true, "formula": null},

    {"question": "Attribuisco responsabilità e autonomia al team (empowerment).", "category": "Empowerment", "reverse": false, "formula": null},
    {"question": "Riconosco e valorizzo i contributi degli altri.", "category": "Empowerment", "reverse": false, "formula": null},
    {"question": "Centralizzo le attività e controllo ogni dettaglio.", "category": "Empowerment", "reverse": true, "formula": null},

    {"question": "Comunico in modo chiaro e rispettoso.", "category": "Comunicazione", "reverse": false, "formula": null},
    {"question": "Ascolto attivamente e incoraggio feedback.", "category": "Comunicazione", "reverse": false, "formula": null},
    {"question": "Interrompo spesso e impongo il mio punto di vista.", "category": "Comunicazione", "reverse": true, "formula": null}
  ]$json$::jsonb,
  $desc$Leadership: media per categoria (Visione, Decisione, Empowerment, Comunicazione). Punteggi alti indicano leadership efficace orientata a visione, decisione, empowerment e comunicazione.$desc$
);

-- Influence – Italian
INSERT INTO questionnaires (id, name, type, questions, scoring_algorithm) VALUES
(
  'a3b4c5d6-e7f8-9012-cccc-dd3456789012',
  'Indice di Influenza',
  'Influence',
  $json$[
    {"question": "Argomento le mie proposte con esempi e dati convincenti.", "category": "Comunicazione Persuasiva", "reverse": false, "formula": null},
    {"question": "Adatto il messaggio al pubblico.", "category": "Comunicazione Persuasiva", "reverse": false, "formula": null},
    {"question": "Fatico a rendere persuasive le mie comunicazioni.", "category": "Comunicazione Persuasiva", "reverse": true, "formula": null},

    {"question": "Coltivo attivamente relazioni utili e durature.", "category": "Rete Relazionale", "reverse": false, "formula": null},
    {"question": "Mi appoggio alla rete per diffondere le iniziative.", "category": "Rete Relazionale", "reverse": false, "formula": null},
    {"question": "Evito di coinvolgere altri anche quando sarebbe utile.", "category": "Rete Relazionale", "reverse": true, "formula": null},

    {"question": "Sono percepito come credibile e coerente.", "category": "Credibilità", "reverse": false, "formula": null},
    {"question": "Mantengo gli impegni presi.", "category": "Credibilità", "reverse": false, "formula": null},
    {"question": "Prometto più di quanto realizzo.", "category": "Credibilità", "reverse": true, "formula": null},

    {"question": "Esercito autorevolezza senza ricorrere all'autoritarismo.", "category": "Autorità", "reverse": false, "formula": null},
    {"question": "Gestisco conflitti con fermezza e rispetto.", "category": "Autorità", "reverse": false, "formula": null},
    {"question": "Perdo facilmente il controllo della situazione.", "category": "Autorità", "reverse": true, "formula": null}
  ]$json$::jsonb,
  $desc$Influence: media per categoria (Comunicazione Persuasiva, Rete Relazionale, Credibilità, Autorità). Punteggi più alti indicano maggiore capacità di influenza efficace.$desc$
);

-- Enneagram – Italian (original scaffold)
INSERT INTO questionnaires (id, name, type, questions, scoring_algorithm) VALUES
(
  'b4c5d6e7-f8a9-0123-dddd-ee4567890123',
  'Enneagramma (Autovalutazione)',
  'Enneagram',
  $json$[
    {"question": "Cerco coerenza e correttezza, punto alla qualità e alle regole.", "category": "Tipo 1 – Riformatore", "reverse": false, "formula": null},
    {"question": "Mi infastidiscono errori e disorganizzazione.", "category": "Tipo 1 – Riformatore", "reverse": false, "formula": null},

    {"question": "Mi prendo cura degli altri e voglio essere utile.", "category": "Tipo 2 – Aiutante", "reverse": false, "formula": null},
    {"question": "Tendo a mettere i bisogni altrui prima dei miei.", "category": "Tipo 2 – Aiutante", "reverse": false, "formula": null},

    {"question": "Cerco risultati e riconoscimenti, mi adapto per raggiungere obiettivi.", "category": "Tipo 3 – Realizzatore", "reverse": false, "formula": null},
    {"question": "Valuto il successo anche attraverso l'immagine e la performance.", "category": "Tipo 3 – Realizzatore", "reverse": false, "formula": null},

    {"question": "Vivo intensamente emozioni e identità, cerco autenticità.", "category": "Tipo 4 – Individualista", "reverse": false, "formula": null},
    {"question": "Mi sento diverso e voglio esprimere unicità.", "category": "Tipo 4 – Individualista", "reverse": false, "formula": null},

    {"question": "Analizzo e osservo, preferisco competenza e autonomia.", "category": "Tipo 5 – Investigatore", "reverse": false, "formula": null},
    {"question": "Gestisco le energie e cerco spazi personali.", "category": "Tipo 5 – Investigatore", "reverse": false, "formula": null},

    {"question": "Cerco sicurezza e supporto, valuto rischi e mi preparo.", "category": "Tipo 6 – Leale", "reverse": false, "formula": null},
    {"question": "Mi affido a persone o sistemi di fiducia.", "category": "Tipo 6 – Leale", "reverse": false, "formula": null},

    {"question": "Cerco varietà e opportunità, tendo all'ottimismo.", "category": "Tipo 7 – Entusiasta", "reverse": false, "formula": null},
    {"question": "Mi attira il nuovo e pianifico molte possibilità.", "category": "Tipo 7 – Entusiasta", "reverse": false, "formula": null},

    {"question": "Sono deciso, diretto e orientato al controllo.", "category": "Tipo 8 – Leader", "reverse": false, "formula": null},
    {"question": "Difendo i miei e prendo posizione con fermezza.", "category": "Tipo 8 – Leader", "reverse": false, "formula": null},

    {"question": "Cerco armonia, mediazione e stabilità.", "category": "Tipo 9 – Pacificatore", "reverse": false, "formula": null},
    {"question": "Evito conflitti e preferisco ritmi costanti.", "category": "Tipo 9 – Pacificatore", "reverse": false, "formula": null}
  ]$json$::jsonb,
  $desc$Enneagram: media per categoria (Tipi 1–9) per stimare la prevalenza del tipo. Mappa ai centri: Testa (5,6,7), Cuore (2,3,4), Istinto (8,9,1).$desc$
);

-- Recreate FK with CASCADE for easier future replacements
ALTER TABLE questionnaire_responses
  ADD CONSTRAINT questionnaire_responses_questionnaire_id_fkey
  FOREIGN KEY (questionnaire_id) REFERENCES questionnaires(id) ON DELETE CASCADE;

-- Enforce uniqueness by type for future upserts (after replacement)
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_indexes WHERE indexname = 'uq_questionnaires_type'
  ) THEN
    CREATE UNIQUE INDEX uq_questionnaires_type ON questionnaires (type);
  END IF;
END$$;

COMMIT;
