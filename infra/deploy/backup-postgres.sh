#!/usr/bin/env bash
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/var/backups/lightningvm}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
CONTAINER_NAME="${POSTGRES_CONTAINER:-postgres}"
POSTGRES_DB="${POSTGRES_DB:-lightningvm}"
POSTGRES_USER="${POSTGRES_USER:-lightningvm}"

mkdir -p "${BACKUP_DIR}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="${BACKUP_DIR}/lightningvm-${TIMESTAMP}.sql.gz"

docker compose -f "$(dirname "$0")/docker-compose.prod.yml" exec -T "${CONTAINER_NAME}" \
  pg_dump -U "${POSTGRES_USER}" "${POSTGRES_DB}" | gzip -9 > "${OUT_FILE}"

find "${BACKUP_DIR}" -type f -name 'lightningvm-*.sql.gz' -mtime +"${RETENTION_DAYS}" -delete
echo "Backup written to ${OUT_FILE}"
