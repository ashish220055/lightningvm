#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <backup-file.sql.gz> [--target-db <db_name>] [--confirm-prod-restore]" >&2
  exit 1
fi

BACKUP_FILE="$1"
shift

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
COMPOSE_FILE="${COMPOSE_FILE:-${SCRIPT_DIR}/docker-compose.prod.yml}"
CONTAINER_NAME="${POSTGRES_CONTAINER:-postgres}"
POSTGRES_USER="${POSTGRES_USER:-lightningvm}"
TARGET_DB="${POSTGRES_DB:-lightningvm}"
CONFIRM_PROD=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --target-db)
      TARGET_DB="$2"
      shift 2
      ;;
    --confirm-prod-restore)
      CONFIRM_PROD=1
      shift
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

if [[ ! -f "${BACKUP_FILE}" ]]; then
  echo "Backup file not found: ${BACKUP_FILE}" >&2
  exit 1
fi

gzip -t "${BACKUP_FILE}"

if [[ "${TARGET_DB}" == "lightningvm" && "${CONFIRM_PROD}" -ne 1 ]]; then
  echo "Refusing to overwrite production DB 'lightningvm' without --confirm-prod-restore" >&2
  exit 1
fi

if [[ "${TARGET_DB}" != "lightningvm" ]]; then
  docker compose -f "${COMPOSE_FILE}" exec -T "${CONTAINER_NAME}" \
    psql -U "${POSTGRES_USER}" -d postgres -v ON_ERROR_STOP=1 \
    -c "DROP DATABASE IF EXISTS \"${TARGET_DB}\";" \
    -c "CREATE DATABASE \"${TARGET_DB}\";"
fi

gunzip -c "${BACKUP_FILE}" | docker compose -f "${COMPOSE_FILE}" exec -T "${CONTAINER_NAME}" \
  psql -U "${POSTGRES_USER}" -d "${TARGET_DB}" -v ON_ERROR_STOP=1 >/dev/null

echo "Restore verified into database '${TARGET_DB}' from ${BACKUP_FILE}"
