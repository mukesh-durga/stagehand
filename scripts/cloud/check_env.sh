#!/usr/bin/env bash
# Validate a cloud .env before `docker compose up` (docs/deployment/cloud.md).
# Prints variable NAMES only, never values. Exit 1 on any problem.
set -euo pipefail
ENV_FILE="${1:-.env}"
[ -f "$ENV_FILE" ] || { echo "no such file: $ENV_FILE"; exit 1; }
fail=0
val() { grep -E "^$1=" "$ENV_FILE" | tail -1 | cut -d= -f2- | sed -e 's/[[:space:]]*#.*$//' -e 's/^"//' -e 's/"$//'; }
bad() { echo "  ✗ $1"; fail=1; }

if grep -nE '=<[^>]*>' "$ENV_FILE" | cut -d= -f1 | grep -q .; then
  bad "placeholders left: $(grep -E '=<[^>]*>' "$ENV_FILE" | cut -d= -f1 | tr '\n' ' ')"
fi
for k in POSTGRES_PASSWORD REDIS_PASSWORD CLICKHOUSE_PASSWORD; do
  v="$(val "$k")"; [ "${#v}" -ge 24 ] || bad "$k must be at least 24 characters"
done
v="$(val JWT_SECRET_KEY)"; [ "${#v}" -ge 48 ] || bad "JWT_SECRET_KEY must be at least 48 characters"
for k in CREDENTIAL_PUBLIC_KEY CREDENTIAL_PRIVATE_KEY STAGEHAND_DOMAIN ACME_EMAIL FRONTEND_URL BACKEND_CORS_ORIGINS; do
  [ -n "$(val "$k")" ] || bad "$k is empty"
done
[ "$(val APP_ENV)" = "production" ] || bad "APP_ENV must be production"
[ "$(val QUOTA_ENABLED)" = "true" ] || bad "QUOTA_ENABLED must be true on a shared deployment"
case "$(val SIGNUP_MODE)" in
  invite|closed) ;;
  *) bad "SIGNUP_MODE should be invite or closed on a public free tier (set it explicitly)";;
esac
[ "$(val MODEL_PROVIDER)" = "ollama" ] || bad "MODEL_PROVIDER must be ollama (free hosted models only)"
[ -z "$(val OPENAI_API_KEY)" ] || bad "OPENAI_API_KEY must be empty: free usage must never reach a paid platform key"
[ -z "$(val ANTHROPIC_API_KEY)" ] || bad "ANTHROPIC_API_KEY must be empty"
[ "$(val BYOK_ALLOW_LOOPBACK_ENDPOINTS)" != "true" ] || bad "BYOK_ALLOW_LOOPBACK_ENDPOINTS must stay false on a shared host"
case "$(val FRONTEND_URL)" in https://*) ;; *) bad "FRONTEND_URL must be https://";; esac
[ "$fail" = 0 ] && echo "✓ $ENV_FILE looks ready (values not printed)" || { echo "fix the items above"; exit 1; }
