#!/bin/bash

# OSINT HUMINT - Quick Start Script

set -e

echo "🚀 Starting OSINT HUMINT Platform..."

# Check if .env exists, create from template if not
if [ ! -f .env ]; then
    echo "📝 Creating .env file from template..."
    
    # Try to use .env.example, fallback to env.template
    if [ -f .env.example ]; then
        cp .env.example .env
    elif [ -f env.template ]; then
        cp env.template .env
    else
        # Create minimal .env file
        cat > .env << 'ENVEOF'
DATABASE_URL=postgresql://osint_user:secure_password_change@localhost:5432/osint_db
POSTGRES_USER=osint_user
POSTGRES_PASSWORD=secure_password_change
POSTGRES_DB=osint_db
SECRET_KEY=change-this-secret-key-in-production-$(openssl rand -hex 32)
CORS_ORIGINS=http://localhost:3000,http://localhost:3001
NEXT_PUBLIC_API_URL=http://localhost:8000
ENVEOF
    fi
    
    echo "✅ Created .env file with default values"
    echo "⚠️  For production, edit .env and change SECRET_KEY and POSTGRES_PASSWORD"
    echo ""
fi

# Start Docker services
echo "🐳 Starting Docker services..."
docker-compose up -d

# Wait for PostgreSQL to be ready
echo "⏳ Waiting for PostgreSQL to be ready..."
sleep 5

# Check if database is initialized
echo "🔍 Checking database initialization..."
DB_INITIALIZED=$(docker-compose exec -T postgres psql -U osint_user -d osint_db -tAc "SELECT EXISTS (SELECT FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'users');" 2>/dev/null || echo "false")

if [ "$DB_INITIALIZED" != "t" ]; then
    echo "📊 Initializing database schema..."
    docker-compose exec -T postgres psql -U osint_user -d osint_db < database/schema.sql
    echo "✅ Database initialized!"
else
    echo "✅ Database already initialized"
fi

# Wait for services to be ready
echo "⏳ Waiting for services to start..."
sleep 10

# Check service health
echo "🏥 Checking service health..."

# Check backend
if curl -s http://localhost:8000/health > /dev/null; then
    echo "✅ Backend is running at http://localhost:8000"
else
    echo "⚠️  Backend may still be starting..."
fi

echo ""
echo "🎉 Setup complete!"
echo ""
echo "📱 Applications:"
echo "   - Real Estate App:    http://localhost:3000"
echo "   - Political/OSINT App: http://localhost:3001"
echo "   - API Documentation:   http://localhost:8000/docs"
echo "   - API Health Check:    http://localhost:8000/health"
echo ""
echo "📝 Next steps:"
echo "   1. Register a user via API docs: http://localhost:8000/docs"
echo "   2. Or use curl:"
echo "      curl -X POST 'http://localhost:8000/api/auth/register' \\"
echo "        -H 'Content-Type: application/json' \\"
echo "        -d '{\"email\":\"admin@example.com\",\"password\":\"password123\",\"full_name\":\"Admin\"}'"
echo ""
echo "🛑 To stop services: docker-compose down"

