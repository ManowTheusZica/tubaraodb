#!/usr/bin/env bash
# Mantem o demo do TubaraoDB no ar: servidor + tunel efemero + config da pagina estatica.
# Sem saida quando esta tudo no ar e nada mudou (padrao watchdog do cron).
set -u

REPO="/opt/data/projetos/tubaraodb"
PORT="8125"
API="http://127.0.0.1:$PORT"
BANCO="/tmp/demo_live.db"
URL_FILE="/tmp/tubarao_tunnel_url"
LOG="/tmp/tubarao_keepalive.log"
CF_LOG="/tmp/tubarao_cf.log"

# 1) servidor responde?
if ! curl -fsS --max-time 5 "$API/health" >/dev/null 2>&1; then
  pkill -f "tubaraodb.server .*--porta $PORT" >/dev/null 2>&1
  sleep 1
  cd "$REPO" || exit 1
  if [ ! -s "$BANCO" ]; then
    ".venv/bin/python" scripts/seed_demo.py "$BANCO" >> "$LOG" 2>&1
  fi
  nohup ".venv/bin/python" -m tubaraodb.server "$BANCO" --porta "$PORT" >> "$LOG" 2>&1 &
  sleep 3
  if ! curl -fsS --max-time 5 "$API/health" >/dev/null 2>&1; then
    echo "TubaraoDB: servidor nao subiu na porta $PORT (veja $LOG)"
    exit 0
  fi
fi

# 2) tunel responde?
URL="$(cat "$URL_FILE" 2>/dev/null || true)"
if [ -z "$URL" ] || ! curl -fsS --max-time 8 "$URL/health" >/dev/null 2>&1; then
  pkill -f "cloudflared tunnel --url $API" >/dev/null 2>&1
  sleep 1
  nohup /opt/data/bin/cloudflared tunnel --url "$API" --no-autoupdate > "$CF_LOG" 2>&1 &
  for _ in $(seq 1 20); do
    sleep 2
    URL="$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$CF_LOG" 2>/dev/null | head -1)"
    [ -n "$URL" ] && break
  done
  printf '%s' "$URL" > "$URL_FILE"
fi

if [ -z "$URL" ]; then
  echo "TubaraoDB: tunel nao subiu (veja $CF_LOG)"
  exit 0
fi

# 3) a pagina estatica aponta para o tunel atual?
if ! grep -q "$URL" "$REPO/docs/config.js" 2>/dev/null; then
  cat > "$REPO/docs/config.js" <<EOF
// Gerado por scripts/keepalive.sh: motor do demo (o primeiro que responder vence).
window.TUBARAO_API_CANDIDATOS = [
  'http://localhost:8000',
  '$URL'
];
window.TUBARAO_API = '$URL';
EOF
  cd "$REPO" || exit 1
  git add docs/config.js >/dev/null 2>&1
  git commit -q -m "site: reaponta demo para o tunel atual" >/dev/null 2>&1
  git push -q origin main >/dev/null 2>&1
  echo "TubaraoDB: demo reapontado para $URL"
fi
