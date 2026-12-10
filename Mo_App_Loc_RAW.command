#!/bin/bash
cd "$(dirname "$0")"
pkill -f "raw-photo-picker/server.py" 2>/dev/null || true
sleep 0.3
python3 "$(pwd)/server.py"
