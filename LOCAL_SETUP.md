# Local Development Setup (Without Docker)

This guide will help you run the OSINT HUMINT platform locally without Docker.

## Prerequisites

- **Python 3.11+** - [Download](https://www.python.org/downloads/)
- **Node.js 18+** - [Download](https://nodejs.org/)
- **PostgreSQL 15+** - [Download](https://www.postgresql.org/download/) or use a cloud database

## Step 1: Set Up PostgreSQL Database

### Option A: Install PostgreSQL Locally

**macOS:**
```bash
# Using Homebrew
brew install postgresql@15
brew services start postgresql@15

# Create database and user
createdb osint_db
psql osint_db -c "CREATE USER osint_user WITH PASSWORD 'secure_password_change';"
psql osint_db -c "GRANT ALL PRIVILEGES ON DATABASE osint_db TO osint_user;"
```

**Linux (Ubuntu/Debian):**
```bash
sudo apt-get update
sudo apt-get install postgresql-15 postgresql-contrib

# Create database and user
sudo -u postgres createdb osint_db
sudo -u postgres psql -c "CREATE USER osint_user WITH PASSWORD 'secure_password_change';"
sudo -u postgres psql -c "GRANT ALL PRIVILEGES ON DATABASE osint_db TO osint_user;"
```

**Windows:**
- Download and install from [PostgreSQL website](https://www.postgresql.org/download/windows/)
- Use pgAdmin or psql to create database and user

### Option B: Use Cloud Database (Easier) ⭐ Recommended

Use a free PostgreSQL service:
- **Neon** (recommended - serverless with branching): https://neon.tech
- **Supabase** (free tier with PostGIS): https://supabase.com
- **Railway** (free tier): https://railway.app

**For Neon setup:**
1. Sign up at https://neon.tech
2. Create a new project
3. Copy the connection string from "Connection Details"
4. Use it in your `.env` file: `DATABASE_URL=postgresql://user:password@host.neon.tech/dbname?sslmode=require`
5. Run `database/schema.sql` in Neon's SQL Editor

See [CLOUD_DATABASE_SETUP.md](./CLOUD_DATABASE_SETUP.md) for detailed instructions.

### Initialize Database Schema

```bash
# Run the schema SQL file
psql -U osint_user -d osint_db -f database/schema.sql

# Or if using cloud database, copy the contents of database/schema.sql
# and run it in your database admin tool
```

## Step 2: Set Up Backend

```bash
# Navigate to backend directory
cd backend

# Create virtual environment
python3 -m venv venv

# Activate virtual environment
# On macOS/Linux:
source venv/bin/activate
# On Windows:
# venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Create .env file
cp ../env.template .env

# Edit .env file with your database URL
# For local PostgreSQL:
# DATABASE_URL=postgresql://osint_user:secure_password_change@localhost:5432/osint_db
# For cloud database, use the connection string provided

# Generate a secret key (optional but recommended)
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
# Copy the output and set it as SECRET_KEY in .env

# Start the backend server
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

Backend will be available at: **http://localhost:8000**

Test it: http://localhost:8000/health

## Step 3: Set Up Real Estate Frontend

Open a **new terminal window**:

```bash
# Navigate to frontend directory
cd frontend/real-estate

# Install dependencies
npm install

# Create .env.local file
cat > .env.local << EOF
NEXT_PUBLIC_API_URL=http://localhost:8000
EOF

# Start development server
npm run dev
```

Real Estate app will be available at: **http://localhost:3000**

## Step 4: Set Up Political/OSINT Frontend

Open **another terminal window**:

```bash
# Navigate to frontend directory
cd frontend/political

# Install dependencies
npm install

# Create .env.local file
cat > .env.local << EOF
NEXT_PUBLIC_API_URL=http://localhost:8000
EOF

# Start development server
npm run dev
```

Political/OSINT app will be available at: **http://localhost:3001**

## Step 5: Create Your First User

```bash
# Register a user via API
curl -X POST "http://localhost:8000/api/auth/register" \
  -H "Content-Type: application/json" \
  -d '{
    "email": "admin@example.com",
    "password": "password123",
    "full_name": "Admin User"
  }'
```

Or use the interactive API docs at: **http://localhost:8000/docs**

## Quick Start Script (All-in-One)

I'll create a script that sets everything up for you:

```bash
# Make sure you're in the OSINT directory
cd /Users/sintijabirgele/Desktop/OSINT

# Run the setup script
./setup-local.sh
```

## Troubleshooting

### Backend Issues

**Python version:**
```bash
python3 --version  # Should be 3.11+
```

**Virtual environment not activated:**
```bash
# Make sure you see (venv) in your terminal prompt
# If not, activate it:
source venv/bin/activate  # macOS/Linux
# or
venv\Scripts\activate  # Windows
```

**Database connection error:**
```bash
# Test PostgreSQL connection
psql -U osint_user -d osint_db -c "SELECT 1;"

# Check if PostgreSQL is running
# macOS:
brew services list | grep postgresql
# Linux:
sudo systemctl status postgresql
```

**Port 8000 already in use:**
```bash
# Find what's using port 8000
lsof -i :8000
# Kill the process or change port in uvicorn command
```

### Frontend Issues

**Node version:**
```bash
node --version  # Should be 18+
npm --version
```

**Port conflicts:**
```bash
# Real Estate uses 3000, Political uses 3001
# If ports are in use, change them in package.json scripts
```

**Module not found errors:**
```bash
# Clear and reinstall
rm -rf node_modules package-lock.json
npm install
```

**API connection errors:**
```bash
# Make sure backend is running on port 8000
# Check .env.local has correct NEXT_PUBLIC_API_URL
```

## Development Workflow

### Starting All Services

You need **3 terminal windows**:

1. **Terminal 1 - Backend:**
   ```bash
   cd backend
   source venv/bin/activate
   uvicorn main:app --reload
   ```

2. **Terminal 2 - Real Estate Frontend:**
   ```bash
   cd frontend/real-estate
   npm run dev
   ```

3. **Terminal 3 - Political Frontend:**
   ```bash
   cd frontend/political
   npm run dev
   ```

### Stopping Services

- Press `Ctrl+C` in each terminal window
- Or close the terminal windows

## File Structure for Local Development

```
OSINT/
├── backend/
│   ├── venv/              # Virtual environment (created)
│   ├── .env               # Environment variables (create from env.template)
│   └── ...
├── frontend/
│   ├── real-estate/
│   │   ├── .env.local     # Frontend env (create)
│   │   └── ...
│   └── political/
│       ├── .env.local     # Frontend env (create)
│       └── ...
└── uploads/               # Created automatically
└── recordings/            # Created automatically
```

## Environment Variables

### Backend (.env in backend/ directory)

Minimum required:
```env
DATABASE_URL=postgresql://osint_user:secure_password_change@localhost:5432/osint_db
SECRET_KEY=your-secret-key-here
CORS_ORIGINS=http://localhost:3000,http://localhost:3001
```

### Frontend (.env.local in each frontend app)

```env
NEXT_PUBLIC_API_URL=http://localhost:8000
```

## Next Steps

1. ✅ All services running
2. ✅ Database initialized
3. ✅ User registered
4. 🎉 Start developing!

## Tips

- **Hot Reload**: Both frontend and backend support hot reload - changes will automatically refresh
- **API Docs**: Always check http://localhost:8000/docs for API documentation
- **Database**: Use a GUI tool like pgAdmin, DBeaver, or TablePlus to manage your database
- **Logs**: Check terminal output for errors and debugging information



