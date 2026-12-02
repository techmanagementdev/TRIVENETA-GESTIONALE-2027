#!/bin/bash

# OSINT HUMINT - Start All Services Locally (Without Docker)

# Colors for output
GREEN='\033[0;32m'
BLUE='\033[0;34m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

echo -e "${BLUE}🚀 Starting OSINT HUMINT (Local Development)${NC}"
echo ""

# Check if setup has been run
if [ ! -d "backend/venv" ]; then
    echo -e "${YELLOW}⚠️  Setup not detected. Running setup first...${NC}"
    ./setup-local.sh
    echo ""
fi

# Function to check if a port is in use
check_port() {
    if lsof -Pi :$1 -sTCP:LISTEN -t >/dev/null 2>&1 ; then
        return 0  # Port is in use
    else
        return 1  # Port is free
    fi
}

# Check ports
echo "🔍 Checking ports..."
PORTS_OK=true

if check_port 8000; then
    echo -e "${YELLOW}⚠️  Port 8000 (backend) is already in use${NC}"
    PORTS_OK=false
fi

if check_port 3000; then
    echo -e "${YELLOW}⚠️  Port 3000 (real-estate) is already in use${NC}"
    PORTS_OK=false
fi

if check_port 3001; then
    echo -e "${YELLOW}⚠️  Port 3001 (political) is already in use${NC}"
    PORTS_OK=false
fi

if [ "$PORTS_OK" = false ]; then
    echo ""
    echo "Please stop the services using these ports or change the ports in configuration."
    exit 1
fi

echo -e "${GREEN}✅ All ports are available${NC}"
echo ""

# Start backend
echo -e "${BLUE}Starting backend...${NC}"
cd backend
source venv/bin/activate
uvicorn main:app --reload --host 0.0.0.0 --port 8000 > ../logs/backend.log 2>&1 &
BACKEND_PID=$!
cd ..
echo -e "${GREEN}✅ Backend started (PID: $BACKEND_PID)${NC}"

# Wait a bit for backend to start
sleep 3

# Start Real Estate frontend
echo -e "${BLUE}Starting Real Estate frontend...${NC}"
cd frontend/real-estate
npm run dev > ../../logs/real-estate.log 2>&1 &
REAL_ESTATE_PID=$!
cd ../..
echo -e "${GREEN}✅ Real Estate frontend started (PID: $REAL_ESTATE_PID)${NC}"

# Start Political frontend
echo -e "${BLUE}Starting Political/OSINT frontend...${NC}"
cd frontend/political
npm run dev > ../../logs/political.log 2>&1 &
POLITICAL_PID=$!
cd ../..
echo -e "${GREEN}✅ Political/OSINT frontend started (PID: $POLITICAL_PID)${NC}"

# Create logs directory if it doesn't exist
mkdir -p logs

# Wait a bit for services to fully start
sleep 2

# Save PIDs to file for easy stopping
echo "$BACKEND_PID" > logs/backend.pid
echo "$REAL_ESTATE_PID" > logs/real-estate.pid
echo "$POLITICAL_PID" > logs/political.pid

echo ""
echo -e "${GREEN}🎉 All services started!${NC}"
echo ""
echo "📱 Applications:"
echo -e "   ${BLUE}- Real Estate App:${NC}    http://localhost:3000"
echo -e "   ${BLUE}- Political/OSINT App:${NC} http://localhost:3001"
echo -e "   ${BLUE}- API Documentation:${NC}   http://localhost:8000/docs"
echo -e "   ${BLUE}- API Health Check:${NC}    http://localhost:8000/health"
echo ""
echo "📋 Process IDs saved to logs/*.pid"
echo "📝 Logs are in logs/*.log"
echo ""
echo "🛑 To stop all services, run: ./stop-local.sh"
echo "   Or manually: kill $BACKEND_PID $REAL_ESTATE_PID $POLITICAL_PID"

