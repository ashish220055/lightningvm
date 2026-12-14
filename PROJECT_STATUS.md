# LightningVM — Project Status

- **Current completed milestone:** Milestone 0 — Repository and contracts
- **Current project state:** Baseline documentation, isolated Git repository, environment template, directory scaffolding, ADR template, and initial CI hygiene workflow are in place. No backend, frontend, or host-agent code has been written yet.
- **Implemented features:**
  - Source-of-truth baseline (`architecture.md`, `database_design.md`, `implementation_plan.md`) preserved untouched.
  - Repository scaffolding matching the agreed architecture (`backend/app/db/models/`, `backend/app/db/migrations/`, `backend/tests/`, `frontend/`, `host-agent/`, `guest-agent/`, `images/`, `infra/`, `benchmarks/`, `docs/`).
  - `.gitignore`, `.env.example` (no real secrets), `README.md`, `CHANGELOG.md`, `docs/adr/0000-template.md`, `docs/DEVELOPMENT_LOG.md`, and `.github/workflows/ci.yml`.
- **Important architectural decisions:**
  - `backend/app/db/models/` and `backend/app/db/migrations/` adopted for ORM models and Alembic migrations (`architecture.md` §4.1), with `backend/tests/` for test suites (`implementation_plan.md` §2).
  - Canonical API prefix is `/api/v1`; protected resource endpoints will accept both JWT access tokens and hashed API keys.
  - Isolated Git repository initialized in `lightningvm` on `main` (separate from parent home directory).
- **Database migration status:** Not initialized yet (scheduled for Milestone 1).
- **Test status:** No application code or pytest suite yet; Milestone 0 CI hygiene workflow added.
- **Current Git branch and latest commit:** See `git branch` and `git log -n 2` (updated immediately after Milestone 0 commits).
- **Known bugs and blockers:**
  - No Linux/KVM compute host provisioned yet (expected; local milestones 1–3 use `MockRuntime`).
  - Minor clarification pending before Milestone 1: whether `/health/live`, `/health/ready`, and `/metrics` are exposed only under `/api/v1/...` or also at root paths.
- **Exact next milestone:** Milestone 1 — Local control-plane foundation (Docker Compose with PostgreSQL and Redis, FastAPI app skeleton, configuration, structured logging, SQLAlchemy async setup, initial Alembic migrations, health endpoints, and Milestone 1 tests).
- **Instructions for resuming work:**
  1. Read `ANTIGRAVITY_INSTRUCTIONS.md`, `architecture.md`, `database_design.md`, `implementation_plan.md`, `PROJECT_STATUS.md`, and `docs/DEVELOPMENT_LOG.md`.
  2. Check `git status` and `git log -n 5`.
  3. Inspect `implementation_plan.md` Milestone 1 and present an implementation plan before writing Milestone 1 code.
