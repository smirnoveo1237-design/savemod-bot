#!/usr/bin/env bash
# Deploys the bot to Railway from this folder (no GitHub needed).
# Needs RAILWAY_TOKEN (account token from https://railway.com/account/tokens).
set -euo pipefail
cd "$(dirname "$0")"

if [ -z "${RAILWAY_TOKEN:-}" ]; then
  echo "ERROR: RAILWAY_TOKEN is not set" >&2
  exit 1
fi

BIN="$PWD/.bin"
mkdir -p "$BIN"
if [ ! -x "$BIN/railway" ]; then
  echo "== download Railway CLI"
  URL=$(curl -fsSL https://api.github.com/repos/railwayapp/cli/releases/latest \
    | grep -oE 'https://[^"]*x86_64-unknown-linux-musl\.tar\.gz' | head -1)
  [ -n "$URL" ] || { echo "ERROR: no CLI download link" >&2; exit 1; }
  curl -fsSL -o /tmp/railway.tgz "$URL"
  tar -xzf /tmp/railway.tgz -C "$BIN"
  chmod +x "$BIN/railway"
fi
export PATH="$BIN:$PATH"
railway --version

cd "$PWD"

echo "== project"
if ! railway status >/dev/null 2>&1; then
  railway init --name savemod-bot || true
fi
railway status || true

echo "== variables"
# Push every KEY=VALUE from .env (skips comments and empty lines).
while IFS= read -r line; do
  case "$line" in ''|'#'*) continue ;; esac
  key="${line%%=*}"
  [ -n "$key" ] || continue
  railway variables --set "$line" >/dev/null
  echo "  set $key"
done < .env

echo "== deploy"
railway up --detach

echo "== done"
railway status || true
