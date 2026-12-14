# LightningVM — Project Status

- **Current completed milestone:** Milestone 2 — Authentication, keys, and quotas
- **Current project state:** Control plane supports user registration/login/refresh/logout, Argon2id password hashing, JWT + peppered API key (`lvm_...`) authentication, user ownership checks, Redis rate limiting, VM/TTL quota enforcement, and PostgreSQL audit logging. All Milestone 1 and 2 tests pass against live Docker PostgreSQL 16 and Redis 7.
- **Implemented features:**
  - Milestone 1 foundation (`infra/docker-compose.yml`, FastAPI core, SQLAlchemy 2.x async models, Alembic `0001_initial_schema`, `/health/live`, `/health/ready`, `/metrics`).
  - `backend/app/core/security.py` & `backend/app/core/dependencies.py` (Argon2id, JWT access/refresh tokens, HMAC-SHA256 peppered API keys, dual JWT/API-key principal dependency, `assert_resource_owner`, Redis rate limiter).
  - `backend/app/modules/auth/` (`/api/v1/auth/register`, `/login`, `/refresh`, `/logout`).
  - `backend/app/modules/users/` (`/api/v1/users/me` with quota summary).
  - `backend/app/modules/api_keys/` (`/api/v1/api-keys` list, create with one-time display, ownership-checked revoke).
  - `backend/app/modules/usage/` (concurrent VM quota and TTL bounds enforcement) and `backend/app/modules/audit/` (sanitized `audit_logs` writer).
- **Important architectural decisions:**
  - Refresh sessions and revoked access token JTIs are stored ephemerally in Redis with TTLs (`database_design.md` §7), while users, hashed API keys, and audit events live durably in PostgreSQL.
  - Protected `/api/v1` endpoints accept either JWT access tokens or `lvm_...` Bearer API keys (with `/api/v1/auth/logout` restricted to JWT sessions).
- **Database migration status:** `0001_initial_schema` applied at `head`; `alembic check` reports zero drift.
- **Test status:** `ruff check app tests`, `ruff format --check app tests`, and `pytest -v` (23 passed, 0 warnings) all pass against live Docker PostgreSQL and Redis.
- **Current Git branch and latest commit:** Branch `main` (merged from `feat/milestone-2-auth-keys-quotas`); see `git log -n 6`.
- **Known bugs and blockers:**
  - No VM profile/image registry, VM lifecycle endpoints, or `MockRuntime` yet (scheduled for Milestone 3).
  - No Linux/KVM compute host provisioned yet (expected; Milestones 1–3 run locally).
- **Exact next milestone:** Milestone 3 — VM lifecycle using a mock runtime (`GET /api/v1/vm-profiles`, `GET /api/v1/vm-images`, `POST/GET/DELETE /api/v1/vms`, `GET /api/v1/vms/{id}/events`, VM state machine, `Idempotency-Key` + `409 IDEMPOTENCY_CONFLICT`, and `MockRuntime` adapter).
- **Instructions for resuming work:**
  1. Read `ANTIGRAVITY_INSTRUCTIONS.md`, `architecture.md`, `database_design.md`, `implementation_plan.md`, `PROJECT_STATUS.md`, and `docs/DEVELOPMENT_LOG.md`.
  2. Check `git status` and `git log -n 5`.
  3. Ensure Docker Desktop (`postgres` and `redis`) is running, inspect `implementation_plan.md` Milestone 3, and present the Milestone 3 implementation plan before coding.
