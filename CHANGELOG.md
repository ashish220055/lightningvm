# Changelog

All notable changes to **LightningVM** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added
- **Milestone 1:** Local control-plane foundation:
  - `infra/docker-compose.yml` with PostgreSQL 16 and Redis 7 (plus optional `full` profile backend container).
  - `backend/` FastAPI application (`app/main.py`), typed `Settings` (`app/core/config.py`), structured JSON logging with secret redaction (`app/core/logging.py`), and standard error envelope (`app/core/exceptions.py`).
  - Root unauthenticated infrastructure endpoints: `GET /health/live`, `GET /health/ready`, and `GET /metrics` (Prometheus).
  - SQLAlchemy 2.x async engine/models (`users`, `api_keys`, `vm_profiles`, `vm_images`, `hosts`, `vms`, `executions`, `host_heartbeats`, `vm_events`, `audit_logs`) and reversible Alembic migration `0001_initial_schema`.
  - Milestone 1 `pytest` suite and updated GitHub Actions CI workflow (`backend-lint-and-test`).
  - `docs/api.md` and updated `implementation_plan.md` §3.5 routing clarification.

### Milestone 0
- **Milestone 0:** Initialized isolated `lightningvm` Git repository on `main`.
- Added `.gitignore`, `.env.example`, `README.md`, `PROJECT_STATUS.md`, `docs/DEVELOPMENT_LOG.md`, `docs/adr/0000-template.md`, initial directory scaffolding, and `.github/workflows/ci.yml`.
- Established baseline source-of-truth documentation (`architecture.md`, `database_design.md`, `implementation_plan.md`).
