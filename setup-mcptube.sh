#!/usr/bin/env bash
# setup-mcptube.sh — Build and start mcptube as a Docker container.
# Run on the host, not inside the container.
set -euo pipefail

cd "$(dirname "$0")"

echo "=== 1. Building mcptube image (fresh build for latest yt-dlp) ==="
docker compose build --pull --no-cache

echo ""
echo "=== 2. Starting container ==="
docker compose up -d

echo ""
echo "=== 3. Waiting for the server ==="
URL="http://127.0.0.1:9093/mcp"
READY=false
for _ in $(seq 1 30); do
  if curl -s -o /dev/null --max-time 2 "$URL"; then
    READY=true
    break
  fi
  sleep 1
done

if [ "$READY" = true ]; then
  echo "mcptube responds at $URL"
else
  echo "No response at $URL — check 'docker logs mcptube'"
fi

echo ""
echo "=== Done ==="
echo "MCP endpoint: $URL"
echo "Configure your MCP client to use that URL (see README MCP Client Setup)."
echo "Add LLM API keys to .env (see .env.example) and run 'docker compose up -d' to apply them."
echo "To update yt-dlp later, rerun this script or:"
echo "  docker compose build --pull --no-cache && docker compose up -d"
