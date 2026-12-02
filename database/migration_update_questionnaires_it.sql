-- Update existing core psychometric questionnaires to Italian content
-- Safe to run multiple times: updates rows by type

-- Need for Cognition (Cacioppo1982)
UPDATE questionnaires
SET name = 'Need for Cognition (Cacioppo, 1982)',
    questions = $json$[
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
    scoring_algorithm = 'Descrizione: misura il piacere per l\'attività cognitiva e la tendenza a impegnarsi in pensiero complesso. Valuta la faccia: Bisogno di Cognizione (reverse applicati). Punteggi alti = maggiore coinvolgimento cognitivo.'
WHERE type = 'Cacioppo1982';

-- IPIP-IPC
UPDATE questionnaires
SET name = 'IPC (Interpersonal Circumplex)',
    questions = $json$[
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
    scoring_algorithm = 'Descrizione: l\'Interpersonal Circumplex misura lo stile interpersonale lungo gli assi Agenzia (Dominanza) e Comunione (Calore). Valuta facce: Dominanza, Calore, Introversione, Tolleranza, Insensibilità, Socievolezza, Sottomissione, Denigrazione. Scoring binario (>0=1).'
WHERE type = 'IPIP-IPC';

-- BIS/BAS
UPDATE questionnaires
SET name = 'BIS/BAS (Behavioral Inhibition / Activation)',
    questions = $json$[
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
    scoring_algorithm = 'Descrizione: BIS/BAS misurano evitamento (BIS) e approccio (BAS). Valuta facce: BIS, BAS Spinta, BAS Ricerca del Divertimento, BAS Risposta alla Ricompensa. Punteggi alti BIS = sensibilità alla punizione; BAS = motivazione all\'approccio.'
WHERE type = 'BIS_BAS';

-- Levenson Locus of Control
UPDATE questionnaires
SET name = 'Levenson Locus of Control (1981)',
    questions = $json$[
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
    scoring_algorithm = 'Descrizione: Locus of Control di Levenson misura la percezione del controllo: Interno vs Esterno (Altri Potenti, Caso). Valuta facce: Internalità, Altri Potenti, Caso. Punteggi più alti in Internalità = controllo personale.'
WHERE type = 'Levenson1981';
