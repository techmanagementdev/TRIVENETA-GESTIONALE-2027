#!/bin/bash

# OSINT HUMINT - Stop All Local Services

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

echo "🛑 Stopping OSINT HUMINT services..."

# Stop backend
if [ -f logs/backend.pid ]; then
    BACKEND_PID=$(cat logs/backend.pid)
    if kill -0 $BACKEND_PID 2>/dev/null; then
        kill $BACKEND_PID
        echo -e "${GREEN}✅ Backend stopped${NC}"
    else
        echo -e "${YELLOW}⚠️  Backend process not found${NC}"
    fi
    rm logs/backend.pid
fi

# Stop Real Estate frontend
if [ -f logs/real-estate.pid ]; then
    REAL_ESTATE_PID=$(cat logs/real-estate.pid)
    if kill -0 $REAL_ESTATE_PID 2>/dev/null; then
        kill $REAL_ESTATE_PID
        echo -e "${GREEN}✅ Real Estate frontend stopped${NC}"
    else
        echo -e "${YELLOW}⚠️  Real Estate process not found${NC}"
    fi
    rm logs/real-estate.pid
fi

# Stop Political frontend
if [ -f logs/political.pid ]; then
    POLITICAL_PID=$(cat logs/political.pid)
    if kill -0 $POLITICAL_PID 2>/dev/null; then
        kill $POLITICAL_PID
        echo -e "${GREEN}✅ Political/OSINT frontend stopped${NC}"
    else
        echo -e "${YELLOW}⚠️  Political/OSINT process not found${NC}"
    fi
    rm logs/political.pid
fi

# Also try to kill any remaining processes on these ports
echo "Cleaning up any remaining processes..."
lsof -ti:8000 | xargs kill -9 2>/dev/null || true
lsof -ti:3000 | xargs kill -9 2>/dev/null || true
lsof -ti:3001 | xargs kill -9 2>/dev/null || true

echo ""
echo "✅ All services stopped"




