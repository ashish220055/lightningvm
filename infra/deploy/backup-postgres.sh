#!/usr/bin/env bash
set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
COMPOSE_FILE="${COMPOSE_FILE:-${SCRIPT_DIR}/docker-compose.prod.yml}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/lightningvm}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
CONTAINER_NAME="${POSTGRES_CONTAINER:-postgres}"
POSTGRES_DB="${POSTGRES_DB:-lightningvm}"
POSTGRES_USER="${POSTGRES_USER:-lightningvm}"

mkdir -p "${BACKUP_DIR}"
chmod 700 "${BACKUP_DIR}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="${BACKUP_DIR}/lightningvm-${TIMESTAMP}.sql.gz"

docker compose -f "${COMPOSE_FILE}" exec -T "${CONTAINER_NAME}" \
  pg_dump --clean --if-exists --no-owner -U "${POSTGRES_USER}" "${POSTGRES_DB}" | gzip -9 > "${OUT_FILE}"

chmod 600 "${OUT_FILE}"
gzip -t "${OUT_FILE}"

find "${BACKUP_DIR}" -type f -name 'lightningvm-*.sql.gz' -mtime +"${RETENTION_DAYS}" -delete
echo "Backup written and verified: ${OUT_FILE}"
