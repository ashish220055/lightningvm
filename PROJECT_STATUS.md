# LightningVM — Project Status

- **Current completed milestone:** Milestone 5 — Guest execution (verified on Control Plane and live `/dev/kvm` Firecracker microVMs in WSL2)
- **Current project state:**
  - Control Plane (`backend/`) implements auth, API keys, quotas, profiles/images, VM lifecycle, private `/internal/hosts/*`, and bounded guest executions (`/api/v1/vms/{vm_id}/executions`, `/api/v1/executions/{execution_id}`, `/api/v1/executions/{execution_id}/cancel`).
  - Host Agent (`host-agent/`) and Guest Agent (`guest-agent/src/guest_agent.py`) execute bounded commands over `AF_VSOCK` inside real Firecracker `v1.18.0` microVMs with timeout, cancellation, and output truncation.
- **Implemented features:**
  - Milestones 1–4 baseline + Milestone 5:
  - `guest-agent/src/guest_agent.py` v0.2.0 (`ping`, `exec`, `cancel` over `AF_VSOCK` port `5050`).
  - `host-agent/app/firecracker.py` & `main.py` (`/vms/{id}/executions`, `/cancel`, shared `_vsock_request` protocol helper).
  - `backend/app/modules/executions/` (`schemas.py`, `service.py`, `router.py`), extended `VMRuntimeAdapter`, `MockRuntimeAdapter`, `HostAgentClient`, `FirecrackerRuntimeAdapter`, and execution Prometheus metrics.
- **Important architectural decisions:**
  - `MockRuntimeAdapter` simulates command results purely in memory (never executes host shell commands) and labels responses `is_simulated: true`; `FirecrackerRuntimeAdapter` routes executions to the Host Agent → `vsock.sock` → guest process group.
- **Database migration status:** `0002_seed_profiles_and_images` applied at `head`; `alembic check` passes.
- **Test status:**
  - `backend`: `ruff check`, `ruff format --check`, and `pytest -v` → **102 passed** (including `test_executions.py`).
  - `host-agent` (WSL2 Ubuntu 24.04): `ruff check`, `ruff format --check`, and `pytest -v -rs` → **5 passed** (including live `/dev/kvm` Firecracker execution of `python3 -c "print(1 + 1)"`, non-zero exit + stderr, timeout, and output truncation).
- **Current Git branch and latest commit:** Branch `main` (merged from `feat/milestone-5-guest-execution`); see `git log -n 6`.
- **Known bugs and blockers:**
  - None blocking; multi-host capacity scheduler, atomic reservations (`SELECT ... FOR UPDATE SKIP LOCKED`), and expiry/reconciliation background workers arrive in Milestone 6.
- **Exact next milestone:** **Milestone 6 — Scheduler and multi-VM capacity** (host capacity accounting, least-loaded scheduler with transactional reservations, concurrent provisioning tests, host draining/offline handling, expiry worker, reconciliation worker, and `/api/v1/dashboard/summary` if applicable).
- **Instructions for resuming work:**
  1. Read `ANTIGRAVITY_INSTRUCTIONS.md`, `architecture.md`, `database_design.md`, `implementation_plan.md`, `PROJECT_STATUS.md`, and `docs/DEVELOPMENT_LOG.md`.
  2. Check `git status` and `git log -n 5`.
  3. Inspect `implementation_plan.md` Milestone 6 and present the Milestone 6 implementation plan before coding.
