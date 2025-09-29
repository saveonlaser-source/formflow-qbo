#!/usr/bin/env bash
set -euo pipefail

# >>> EDIT THESE <<<
export INTUIT_CLIENT_ID=ABT3NcD5z5q3cetKmd9uNoGRCMzNJ14J7TGDNLWGexIPuPgcaE
export INTUIT_CLIENT_SECRET=6lf0QBvFVciOciKiofNQOSewy9yGVWt6XyN9Zo34

export INTUIT_ENV=production
export PORT=${PORT:-8000}

# start ngrok
pkill -f "ngrok http" >/dev/null 2>&1 || true
ngrok http --log=stdout ${PORT} > .ngrok.log 2>&1 &

# wait for https public url
PUBLIC_URL=""
for i in {1..30}; do
  sleep 0.5
  PUBLIC_URL=$(curl -s http://127.0.0.1:4040/api/tunnels | \
    python3 -c 'import sys,json;t=json.load(sys.stdin).get("tunnels",[]);print(next((u.get("public_url","") for u in t if u.get("proto")=="https"),""))' || true)
  [ -n "$PUBLIC_URL" ] && break
done

[ -z "$PUBLIC_URL" ] && { echo "ngrok URL not found"; exit 1; }
echo "Public URL: $PUBLIC_URL"

export PUBLIC_BASE_URL="$PUBLIC_URL"
export INTUIT_REDIRECT_URI="$PUBLIC_URL/oauth/callback"

# start app
[ -f .venv/bin/activate ] && . .venv/bin/activate
PID=$(lsof -ti tcp:${PORT} || true); [ -n "$PID" ] && kill -9 $PID || true
nohup uvicorn app:app --host 0.0.0.0 --port ${PORT} > uvicorn.prod.log 2>&1 &
sleep 1

echo "Server started. Log: $(pwd)/uvicorn.prod.log"
echo "Open this in your browser to connect Intuit:"
echo "  $PUBLIC_URL/oauth/start"
