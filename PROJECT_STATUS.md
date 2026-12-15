# LightningVM — Project Status

- **Current completed milestone:** Milestone 6 — Scheduler and multi-VM capacity
- **Current project state:** Complete Control Plane API + Compute Plane Host Agent/Guest Agent stack is implemented and tested (auth, API keys, quotas, profiles/images, VM lifecycle, bounded `AF_VSOCK` guest execution, least-loaded scheduler, atomic reservations, expiry & reconciliation workers, and `/api/v1/dashboard/summary`).
- **Implemented features:**
  - Milestones 1–5 + Milestone 6:
  - `0003_add_vm_capacity_reserved` migration + `Vm.capacity_reserved`.
  - `backend/app/modules/scheduler/` (`service.py` least-loaded `SELECT ... FOR UPDATE` reservation & exact-once `release_vm_capacity`, `workers.py` TTL expiry & cluster reconciliation loops).
  - `GET /internal/hosts` & `POST /internal/hosts/{host_id}/status` (`online`, `offline`, `draining`, `maintenance`).
  - `GET /api/v1/dashboard/summary` (`app/modules/usage/`).
- **Important architectural decisions:**
  - Host capacity reservation uses PostgreSQL `SELECT ... FOR UPDATE` inside a dedicated short transaction before runtime creation, and exact-once release uses atomic `UPDATE vms SET capacity_reserved = false WHERE id = :id AND capacity_reserved = true RETURNING ...`.
  - In `MockRuntimeAdapter` mode (`is_simulated=True`), `mock-host-local` is auto-bootstrapped only when zero rows exist in `hosts`; once any host row exists or in `firecracker` mode, placement strictly honors registered host status, heartbeats, and capacity.
- **Database migration status:** `0003_add_vm_capacity_reserved` applied at `head`; `alembic check` passes.
- **Test status:**
  - `backend`: `ruff check`, `ruff format --check`, and `pytest -v` → **106 passed** (including `test_scheduler_and_workers.py`).
  - `host-agent` (WSL2 Ubuntu 24.04): `ruff check`, `ruff format --check`, and `pytest -v -rs` → **5 passed** (including live `/dev/kvm` Firecracker boot & execution).
- **Current Git branch and latest commit:** Branch `main` (merged from `feat/milestone-6-scheduler-workers`); see `git log -n 6`.
- **Known bugs and blockers:**
  - None blocking; React frontend dashboard and WebSocket live updates arrive in Milestone 7.
- **Exact next milestone:** **Milestone 7 — Frontend and live demo experience** (React + TypeScript + Vite + Tailwind CSS dashboard in `frontend/`, WebSocket lifecycle updates in `backend/app/websocket/` + Redis pub/sub with polling fallback, login/register, VM create/list/detail/events, execution console, API key management, latency charts, clear mock-runtime banner when `is_simulated=true`, and end-to-end tests).
- **Instructions for resuming work:**
  1. Read `ANTIGRAVITY_INSTRUCTIONS.md`, `architecture.md`, `database_design.md`, `implementation_plan.md`, `PROJECT_STATUS.md`, and `docs/DEVELOPMENT_LOG.md`.
  2. Check `git status` and `git log -n 5`.
  3. Inspect `implementation_plan.md` Milestone 7 and `ANTIGRAVITY_INSTRUCTIONS.md` §15, and present the Milestone 7 implementation plan before coding.
