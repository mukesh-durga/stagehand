#!/usr/bin/env bash
# Consistent backups of the cloud profile's durable state into ./backups/<UTC timestamp>/:
#   postgres.dump  (pg_dump -Fc; users, workflows, runs, credentials (sealed), quotas)
#   artifacts.tgz  (uploaded files)
#   redis.aof.tgz  (queue; optional - runs are recoverable from Postgres)
# ClickHouse traces are analytics with a retention TTL; back them up only if
# needed (see docs/deployment/cloud.md). The CREDENTIAL_PRIVATE_KEY is NOT in
# any of these files: keep it in a password manager.
set -euo pipefail
# The profiles are required: api/worker/caddy are in "app", ollama in "ollama", and
# the worker depends on ollama (without them: "no such service: ollama").
COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.cloud.yml --profile app --profile ollama)
OUT="backups/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$OUT"
"${COMPOSE[@]}" exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$OUT/postgres.dump"
"${COMPOSE[@]}" exec -T api tar -C /data -czf - artifacts > "$OUT/artifacts.tgz"
"${COMPOSE[@]}" exec -T redis sh -c 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli BGREWRITEAOF >/dev/null; sleep 2; tar -C /data -czf - .' > "$OUT/redis.aof.tgz"
ls -la "$OUT"
echo "Copy $OUT off the VM (e.g. to your machine with scp); Always Free block storage is not a backup."
