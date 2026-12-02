#!/bin/bash

# OSINT HUMINT - Local Setup Script (Without Docker)

set -e

echo "🚀 Setting up OSINT HUMINT for local development..."
echo ""

# Check prerequisites
echo "🔍 Checking prerequisites..."

# Check Python
if ! command -v python3 &> /dev/null; then
    echo "❌ Python 3 is not installed. Please install Python 3.11+"
    exit 1
fi
PYTHON_VERSION=$(python3 --version | cut -d' ' -f2)
echo "✅ Python $PYTHON_VERSION found"

# Check Node.js
if ! command -v node &> /dev/null; then
    echo "❌ Node.js is not installed. Please install Node.js 18+"
    exit 1
fi
NODE_VERSION=$(node --version)
echo "✅ Node.js $NODE_VERSION found"

# Check npm
if ! command -v npm &> /dev/null; then
    echo "❌ npm is not installed"
    exit 1
fi
echo "✅ npm found"

# Check PostgreSQL
if ! command -v psql &> /dev/null; then
    echo "⚠️  PostgreSQL client (psql) not found in PATH"
    echo "   You may need to install PostgreSQL or use a cloud database"
    echo "   Continue anyway? (y/n)"
    read -r response
    if [[ ! "$response" =~ ^[Yy]$ ]]; then
        exit 1
    fi
else
    echo "✅ PostgreSQL client found"
fi

echo ""
echo "📝 Setting up environment files..."

# Create backend .env
if [ ! -f backend/.env ]; then
    echo "Creating backend/.env..."
    cat > backend/.env << EOF
DATABASE_URL=postgresql://osint_user:secure_password_change@localhost:5432/osint_db
SECRET_KEY=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
CORS_ORIGINS=http://localhost:3000,http://localhost:3001
NEXT_PUBLIC_API_URL=http://localhost:8000
EOF
    echo "✅ Created backend/.env"
else
    echo "⚠️  backend/.env already exists, skipping..."
fi

# Create frontend .env.local files
if [ ! -f frontend/real-estate/.env.local ]; then
    echo "Creating frontend/real-estate/.env.local..."
    echo "NEXT_PUBLIC_API_URL=http://localhost:8000" > frontend/real-estate/.env.local
    echo "✅ Created frontend/real-estate/.env.local"
fi

if [ ! -f frontend/political/.env.local ]; then
    echo "Creating frontend/political/.env.local..."
    echo "NEXT_PUBLIC_API_URL=http://localhost:8000" > frontend/political/.env.local
    echo "✅ Created frontend/political/.env.local"
fi

echo ""
echo "🐍 Setting up Python backend..."

cd backend

# Create virtual environment if it doesn't exist
if [ ! -d "venv" ]; then
    echo "Creating Python virtual environment..."
    python3 -m venv venv
    echo "✅ Virtual environment created"
else
    echo "✅ Virtual environment already exists"
fi

# Activate virtual environment and install dependencies
echo "Installing Python dependencies..."
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
echo "✅ Python dependencies installed"

cd ..

echo ""
echo "📦 Setting up Node.js frontends..."

# Real Estate frontend
echo "Installing Real Estate frontend dependencies..."
cd frontend/real-estate
npm install
echo "✅ Real Estate dependencies installed"
cd ../..

# Political frontend
echo "Installing Political/OSINT frontend dependencies..."
cd frontend/political
npm install
echo "✅ Political/OSINT dependencies installed"
cd ../..

echo ""
echo "🗄️  Database setup..."

# Check if database exists and is accessible
if command -v psql &> /dev/null; then
    echo "Checking database connection..."
    
    # Try to connect to database
    if psql -U osint_user -d osint_db -c "SELECT 1;" &> /dev/null 2>&1; then
        echo "✅ Database connection successful"
        
        # Check if schema is initialized
        if psql -U osint_user -d osint_db -tAc "SELECT EXISTS (SELECT FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'users');" | grep -q t; then
            echo "✅ Database schema already initialized"
        else
            echo "Initializing database schema..."
            psql -U osint_user -d osint_db -f database/schema.sql
            echo "✅ Database schema initialized"
        fi
    else
        echo "⚠️  Could not connect to database"
        echo "   Please ensure PostgreSQL is running and database is created:"
        echo "   createdb osint_db"
        echo "   psql osint_db -c \"CREATE USER osint_user WITH PASSWORD 'secure_password_change';\""
        echo "   psql osint_db -c \"GRANT ALL PRIVILEGES ON DATABASE osint_db TO osint_user;\""
        echo ""
        echo "   Then run: psql -U osint_user -d osint_db -f database/schema.sql"
    fi
else
    echo "⚠️  PostgreSQL client not found"
    echo "   Please set up your database manually and run:"
    echo "   psql -U osint_user -d osint_db -f database/schema.sql"
fi

echo ""
echo "📁 Creating necessary directories..."
mkdir -p uploads/properties uploads/contacts uploads/documents recordings
echo "✅ Directories created"

echo ""
echo "🎉 Setup complete!"
echo ""
echo "📋 Next steps:"
echo ""
echo "1. Start the backend (Terminal 1):"
echo "   cd backend"
echo "   source venv/bin/activate"
echo "   uvicorn main:app --reload"
echo ""
echo "2. Start Real Estate frontend (Terminal 2):"
echo "   cd frontend/real-estate"
echo "   npm run dev"
echo ""
echo "3. Start Political/OSINT frontend (Terminal 3):"
echo "   cd frontend/political"
echo "   npm run dev"
echo ""
echo "4. Access applications:"
echo "   - Real Estate:    http://localhost:3000"
echo "   - Political/OSINT: http://localhost:3001"
echo "   - API Docs:        http://localhost:8000/docs"
echo ""
echo "5. Create your first user:"
echo "   curl -X POST 'http://localhost:8000/api/auth/register' \\"
echo "     -H 'Content-Type: application/json' \\"
echo "     -d '{\"email\":\"admin@example.com\",\"password\":\"password123\",\"full_name\":\"Admin\"}'"
echo ""




