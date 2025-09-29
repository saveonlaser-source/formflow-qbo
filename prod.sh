set -euo pipefail
cd ~/formflow-qbo
[ -f .venv/bin/activate ] && . .venv/bin/activate
: "${INTUIT_CLIENT_ID?set INTUIT_CLIENT_ID}"
: "${INTUIT_CLIENT_SECRET?set INTUIT_CLIENT_SECRET}"
PORT=${PORT:-8000}
pkill -f "ngrok http" >/dev/null 2>&1 || true
ngrok http --log=stdout ${PORT} > .ngrok.log 2>&1 &
for i in {1..40}; do
  sleep 0.5
  PUBLIC_URL=$(curl -s http://127.0.0.1:4040/api/tunnels | python3 -c 'import sys,json;t=json.load(sys.stdin).get("tunnels",[]);print(next((u.get("public_url","") for u in t if u.get("proto")=="https"),""))' || true)
  [ -n "$PUBLIC_URL" ] && break
done
[ -z "${PUBLIC_URL}" ] && { echo NO_NGROK_URL; exit 1; }
export INTUIT_ENV=production
export PUBLIC_BASE_URL="$PUBLIC_URL"
export INTUIT_REDIRECT_URI="$PUBLIC_URL/oauth/callback"
PID=$(lsof -ti tcp:${PORT} || true); [ -n "$PID" ] && kill -9 "$PID" || true
nohup uvicorn app:app --host 0.0.0.0 --port ${PORT} > uvicorn.prod.log 2>&1 &
sleep 1
open "$PUBLIC_BASE_URL/oauth/start"
echo "$PUBLIC_BASE_URL"
