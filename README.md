# TRIVENETA GESTIONALE 2027

Gestionale immobiliare di Triveneta Immobiliare (Trentino, Veneto, Friuli).
Copia del gestionale "Real estate" (origine: `european-management-institute/OSINT`, commit d45120e),
separata per poterla modificare in autonomia con Claude.

## Struttura
- `frontend/real-estate` — app Next.js del gestionale (Dockerfile: `frontend/Dockerfile.real-estate`)
- `backend` — API FastAPI (Dockerfile in `backend/`, porta 8000)
- `database` — schema e migrazioni SQL

## Deploy (Railway)
- Frontend: root `/frontend/real-estate`, Dockerfile `frontend/Dockerfile.real-estate`, variabile `NEXT_PUBLIC_API_URL` = URL del backend
- Backend: root `/backend`, Dockerfile `./Dockerfile`, variabili come da `env.template`

Chiavi e password stanno solo nelle variabili di Railway, mai nel repository.
