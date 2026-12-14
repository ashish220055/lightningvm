# LightningVM — Project Status

- **Current completed milestone:** Milestone 1 — Local control-plane foundation
- **Current project state:** Control-plane foundation is running locally against Dockerized PostgreSQL 16 and Redis 7. FastAPI app, typed configuration, structured JSON logging with secret redaction, standard error envelope, all 10 SQLAlchemy 2.x async ORM models, initial Alembic migration (`0001_initial_schema`), root infrastructure endpoints (`/health/live`, `/health/ready`, `/metrics`), and Milestone 1 tests are implemented and passing.
- **Implemented features:**
  - `infra/docker-compose.yml` for PostgreSQL 16, Redis 7, and optional `full`-profile backend service.
  - `backend/app/core/` (`config.py`, `logging.py`, `exceptions.py`).
  - `backend/app/db/` (`base.py`, `session.py`, all 10 models in `models/`, async Alembic `env.py` + `0001_initial_schema.py`).
  - `backend/app/integrations/redis.py`.
  - Root unauthenticated endpoints: `GET /health/live`, `GET /health/ready`, `GET /metrics`.
  - `docs/api.md` and `implementation_plan.md` §3.5 updated for the approved root infrastructure vs `/api/v1/` business routing split.
  - `.github/workflows/ci.yml` updated with `backend-lint-and-test` job.
- **Important architectural decisions:**
  - Root-level infrastructure endpoints (`/health/live`, `/health/ready`, `/metrics`) are mounted unauthenticated outside `/api/v1/`, while all application and business endpoints stay under `/api/v1/` (approved implementation clarification).
  - `backend/app/db/models/` and `backend/app/db/migrations/` hold ORM models and Alembic migrations; `backend/tests/` holds tests.
- **Database migration status:** Applied `0001_initial_schema` cleanly (`alembic upgrade head`, `alembic downgrade base`, `alembic upgrade head`, and `alembic check` all pass against PostgreSQL 16).
- **Test status:** `ruff check app tests` and `ruff format --check app tests` passed; `pytest -v` passed all 11 tests against live Docker PostgreSQL and Redis.
- **Current Git branch and latest commit:** Branch `main` (merged from `feat/milestone-1-foundation`); see `git log -n 5`.
- **Known bugs and blockers:**
  - No auth, API key, VM lifecycle, or runtime endpoints yet (scheduled for Milestones 2–3).
  - No Linux/KVM compute host provisioned yet (expected; local Milestones 1–3 use `MockRuntime`).
- **Exact next milestone:** Milestone 2 — Authentication, API keys, and quotas (`/api/v1/auth/*`, `/api/v1/users/me`, `/api/v1/api-keys`, Argon2id password hashing, JWT tokens, peppered API key hashing, Redis rate limiting, audit logs, and Milestone 2 tests).
- **Instructions for resuming work:**
  1. Read `ANTIGRAVITY_INSTRUCTIONS.md`, `architecture.md`, `database_design.md`, `implementation_plan.md`, `PROJECT_STATUS.md`, and `docs/DEVELOPMENT_LOG.md`.
  2. Check `git status` and `git log -n 5`.
  3. Ensure Docker Desktop (`postgres` and `redis`) is running, inspect `implementation_plan.md` Milestone 2, and present the Milestone 2 implementation plan before coding.
