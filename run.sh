#!/bin/sh
# Start BrailleForge. Usage: ./run.sh [port]   (default 8765)
cd "$(dirname "$0")"
PORT="${1:-8765}"
echo "BrailleForge running at http://127.0.0.1:$PORT/"
exec python3 app.py --host 127.0.0.1 --port "$PORT"
