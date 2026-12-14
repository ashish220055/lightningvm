# LightningVM — Project Status

- **Current completed milestone:** Milestone 3 — VM lifecycle using a mock runtime
- **Current project state:** Full local Control Plane lifecycle works end-to-end against PostgreSQL 16, Redis 7, and the simulated `MockRuntimeAdapter` (`VM_RUNTIME=mock`). Real Firecracker/KVM Host Agent and vsock guest execution are not yet implemented (scheduled for Milestones 4–5).
- **Implemented features:**
  - Milestone 1 foundation (`infra/docker-compose.yml`, FastAPI core, SQLAlchemy 2.x async models, Alembic `0001_initial_schema`, `/health/live`, `/health/ready`, `/metrics`).
  - Milestone 2 auth, API keys, quotas, rate limiting, and audit logs.
  - Milestone 3 seeded catalog (`0002_seed_profiles_and_images`: `small`, `medium`, `python-slim-v1`).
  - `GET /api/v1/vm-profiles` and `GET /api/v1/vm-images`.
  - `VMRuntimeAdapter` abstraction + `MockRuntimeAdapter` (explicitly marked `runtime_mode: "mock"`, `is_simulated: true`).
  - Strict VM state machine (`queued → provisioning → starting → ready → stopping → stopped`, plus `expired`/`failed`), transactional `vm_events`, `Idempotency-Key` replay and `409 IDEMPOTENCY_CONFLICT`, cursor pagination on `GET /api/v1/vms`, ownership enforcement, and failure/cleanup handling.
- **Important architectural decisions:**
  - `MockRuntimeAdapter` runs behind `VMRuntimeAdapter` so Milestone 4's `FirecrackerRuntime` / Host Agent client plugs into the exact same lifecycle interfaces without coupling business logic to Firecracker.
  - `Idempotency-Key` payload matching compares `profile_id`, `image_id`, and `ttl_seconds` (`expires_at - requested_at`) using existing `vms` columns without adding redundant schema columns.
- **Database migration status:** `0002_seed_profiles_and_images` applied at `head`; `alembic check` reports zero drift.
- **Test status:** `ruff check app tests`, `ruff format --check app tests`, and `pytest -v` (95 passed, 0 warnings) all pass against live Docker PostgreSQL and Redis.
- **Current Git branch and latest commit:** Branch `main` (merged from `feat/milestone-3-vm-lifecycle-mock`); see `git log -n 6`.
- **Known bugs and blockers:**
  - Real Firecracker/KVM host not provisioned yet (Milestones 1–3 use `MockRuntimeAdapter`; Milestone 4 targets Ubuntu 24.04 + `/dev/kvm` or Host Agent development/runbooks).
- **Exact next milestone:** Milestone 4 — Real Firecracker host (Ubuntu/KVM host setup runbook, pinned Firecracker installation, reproducible guest kernel/rootfs image build scripts, systemd-managed Python Host Agent service, host registration/heartbeat, real Firecracker create/start/stop lifecycle, guest readiness handshake, and reconciliation tests).
- **Instructions for resuming work:**
  1. Read `ANTIGRAVITY_INSTRUCTIONS.md`, `architecture.md`, `database_design.md`, `implementation_plan.md`, `PROJECT_STATUS.md`, and `docs/DEVELOPMENT_LOG.md`.
  2. Check `git status` and `git log -n 5`.
  3. Inspect `implementation_plan.md` Milestone 4 and confirm whether a Linux/KVM host is available or if Milestone 4 should prepare the real `host-agent/` + `images/` + runbook + tests for local/WSL verification vs live KVM testing, and present the Milestone 4 plan before coding.
