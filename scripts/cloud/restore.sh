#!/usr/bin/env bash
# Restore a backup made by backup.sh into a FRESH cloud stack (destructive for
# the target database). Usage: scripts/cloud/restore.sh backups/<timestamp>
set -euo pipefail
DIR="${1:?usage: restore.sh backups/<timestamp>}"
# The profiles are required: api/worker/caddy are in "app", ollama in "ollama", and
# the worker depends on ollama (without them: "no such service: ollama").
COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.cloud.yml --profile app --profile ollama)
read -r -p "This REPLACES the database and uploads on this host with $DIR. Type 'restore' to continue: " ok
[ "$ok" = "restore" ] || { echo "aborted"; exit 1; }
"${COMPOSE[@]}" stop api worker
"${COMPOSE[@]}" exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' < "$DIR/postgres.dump"
"${COMPOSE[@]}" run --rm --no-deps -T api sh -c 'rm -rf /data/artifacts/* && tar -C /data -xzf -' < "$DIR/artifacts.tgz"
"${COMPOSE[@]}" start api worker
echo "Restored. Check: curl https://\$STAGEHAND_DOMAIN/health/db"
