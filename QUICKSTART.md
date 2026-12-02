# Quick Start Guide

## Option 1: Run with Docker (Recommended - Easiest)

### Step 1: Create Environment File
```bash
# Option A: Use the template file
cp env.template .env

# Option B: Let the start script create it automatically
# (Just run ./start.sh and it will create .env for you)
```

**Minimum required in .env:**
- `SECRET_KEY` - Generate a random string (or use defaults for testing)
- `POSTGRES_PASSWORD` - Choose a secure password (or use default for testing)

### Step 2: Start All Services
```bash
# Use the automated script
./start.sh

# OR manually:
docker-compose up -d
```

This will start:
- PostgreSQL database (port 5432)
- Backend API (port 8000)
- Real Estate Frontend (port 3000)
- Political/OSINT Frontend (port 3001)

### Step 3: Initialize Database
```bash
# If using start.sh, this is done automatically
# Otherwise, run manually:
docker-compose exec -T postgres psql -U osint_user -d osint_db < database/schema.sql
```

### Step 4: Access Applications
- **Real Estate App**: http://localhost:3000
- **Political/OSINT App**: http://localhost:3001
- **API Documentation**: http://localhost:8000/docs
- **API Health Check**: http://localhost:8000/health

### Step 5: Create Your First User
```bash
# Register via API
curl -X POST "http://localhost:8000/api/auth/register" \
  -H "Content-Type: application/json" \
  -d '{
    "email": "admin@example.com",
    "password": "your_password",
    "full_name": "Admin User"
  }'
```

Or use the API docs at http://localhost:8000/docs to register/login.

---

## Option 2: Local Development (Without Docker)

### Prerequisites
- Python 3.11+
- Node.js 18+
- PostgreSQL 15+ (or use Docker just for PostgreSQL)

### Step 1: Set Up Database

**Option A: Use Docker for PostgreSQL only**
```bash
# Start just PostgreSQL
docker run -d \
  --name osint_postgres \
  -e POSTGRES_USER=osint_user \
  -e POSTGRES_PASSWORD=secure_password_change \
  -e POSTGRES_DB=osint_db \
  -p 5432:5432 \
  postgres:15-alpine

# Initialize schema
psql -h localhost -U osint_user -d osint_db -f database/schema.sql
```

**Option B: Use existing PostgreSQL**
```bash
# Create database
createdb osint_db
psql -U your_user -d osint_db -f database/schema.sql
```

### Step 2: Set Up Backend

```bash
cd backend

# Create virtual environment
python3 -m venv venv
source venv/bin/activate  # On Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Create .env file
cp ../env.template .env
# Edit .env with your database URL

# Start backend
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

Backend will be available at: http://localhost:8000

### Step 3: Set Up Real Estate Frontend

```bash
# Open new terminal
cd frontend/real-estate

# Install dependencies
npm install

# Create .env.local
echo "NEXT_PUBLIC_API_URL=http://localhost:8000" > .env.local

# Start development server
npm run dev
```

App will be available at: http://localhost:3000

### Step 4: Set Up Political/OSINT Frontend

```bash
# Open another terminal
cd frontend/political

# Install dependencies
npm install

# Create .env.local
echo "NEXT_PUBLIC_API_URL=http://localhost:8000" > .env.local

# Start development server
npm run dev
```

App will be available at: http://localhost:3001

---

## Troubleshooting

### Database Connection Error
```bash
# Check if PostgreSQL is running
docker-compose ps  # For Docker
# or
pg_isready -h localhost -p 5432  # For local PostgreSQL

# Test connection
psql -h localhost -U osint_user -d osint_db -c "SELECT 1;"
```

### Backend Won't Start
```bash
# Check Python version (needs 3.11+)
python3 --version

# Reinstall dependencies
cd backend
pip install -r requirements.txt --force-reinstall
```

### Frontend Build Errors
```bash
# Clear cache and reinstall
cd frontend/real-estate  # or frontend/political
rm -rf node_modules .next
npm install
npm run dev
```

### Port Already in Use
```bash
# Find what's using the port
lsof -i :8000  # Backend
lsof -i :3000  # Real Estate
lsof -i :3001  # Political
lsof -i :5432  # PostgreSQL

# Kill the process or change ports in docker-compose.yml
```

### .env File Issues
```bash
# If .env.example doesn't exist, use env.template instead:
cp env.template .env

# Or let start.sh create it automatically
./start.sh
```

---

## Verify Everything Works

1. **Check Backend Health:**
   ```bash
   curl http://localhost:8000/health
   # Should return: {"status":"healthy"}
   ```

2. **Check API Docs:**
   Open http://localhost:8000/docs in browser

3. **Test Registration:**
   ```bash
   curl -X POST "http://localhost:8000/api/auth/register" \
     -H "Content-Type: application/json" \
     -d '{"email":"test@example.com","password":"test123","full_name":"Test User"}'
   ```

4. **Check Frontend:**
   - Real Estate: http://localhost:3000
   - Political: http://localhost:3001

---

## Next Steps

1. **Register/Login** via API or frontend
2. **Create test data:**
   - Add properties (Real Estate app)
   - Import contacts (Political app)
3. **Explore features** in each application
4. **Configure AI services** (OpenAI API key) for advanced features

---

## Stop Services

**Docker:**
```bash
docker-compose down
# To also remove volumes:
docker-compose down -v
```

**Local Development:**
- Press `Ctrl+C` in each terminal running services
- Stop PostgreSQL if running separately
