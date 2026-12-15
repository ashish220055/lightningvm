# LightningVM — Project Status

- **Current completed milestone:** Milestone 7 — Frontend and live demo experience
- **Current project state:** Full-stack LightningVM platform implemented and verified: FastAPI Control Plane + PostgreSQL + Redis + WebSocket live event stream, Firecracker Host Agent & `AF_VSOCK` Guest Agent on Ubuntu 24.04 KVM, and React + TypeScript + Tailwind CSS dashboard (`frontend/`).
- **Implemented features:**
  - Milestones 1–6 + Milestone 7:
  - Redis pub/sub + authenticated `WS /api/v1/ws/vms` (`backend/app/websocket/`) streaming user-scoped VM lifecycle transitions (`vm.status_changed`) from API handlers and background expiry/reconciliation workers.
  - `GET /api/v1/vms/{vm_id}/executions` endpoint for VM execution history.
  - Complete `frontend/` SPA: `/login`, `/register`, `/dashboard`, `/vms`, `/vms/:vmId`, `/api-keys`, typed `apiClient` with token refresh and error-envelope handling, `useVmUpdates` WebSocket-with-polling-fallback hook, provisioning latency chart, and prominent non-dismissible simulated-runtime banner whenever `is_simulated=true`.
  - GitHub Actions CI job `frontend-lint-and-build`.
- **Important architectural decisions:**
  - WebSocket authentication uses a short-lived user access JWT validated against `JWT_SECRET_KEY`, Redis revocation blocklist, and active user status, scoped strictly to Redis channel `lightningvm:vm_events:{user_id}`.
  - When a WebSocket disconnects or fails, `useVmUpdates` automatically switches to periodic HTTP polling (`Polling fallback`) and restores WebSocket streaming on reconnect.
  - Simulated mode (`MockRuntimeAdapter`, `is_simulated=true`) is explicitly surfaced in the global top banner and per-VM metadata; real `firecracker` mode hides the simulated warning.
- **Database migration status:** `0003_add_vm_capacity_reserved` applied at `head`; `alembic check` passes.
- **Test status:**
  - `backend`: `ruff check`, `ruff format --check`, `pytest -v` → **107 passed** (including `test_websocket.py`).
  - `frontend`: `tsc --noEmit`, `vitest run` (`4 passed`), `vite build` → **all passed**.
  - `host-agent` (WSL2 Ubuntu 24.04, unchanged since Milestone 5/6): `ruff check`, `ruff format --check`, `pytest -v -rs` → **5 passed**.
- **Current Git branch and latest commit:** Branch `feat/milestone-7-frontend-dashboard` ready to merge fast-forward into `main`.
- **Known bugs and blockers:**
  - None blocking; prewarmed pool, real KVM benchmarks, security threat model, and public deployment compose/runbooks arrive in Milestone 8.
- **Exact next milestone:** **Milestone 8 — Prewarmed pool, benchmarking, security hardening, and public deployment** (`backend/app/modules/pool/`, benchmark harness measuring cold vs warm `ready_at - requested_at` latency, `docs/threat_model.md`, Prometheus/Grafana configs, Docker/Caddy deploy artifacts, and final portfolio verification).
- **Instructions for resuming work:**
  1. Read `ANTIGRAVITY_INSTRUCTIONS.md`, `architecture.md`, `database_design.md`, `implementation_plan.md`, `PROJECT_STATUS.md`, and `docs/DEVELOPMENT_LOG.md`.
  2. Check `git status` and `git log -n 5`.
  3. Inspect `implementation_plan.md` Milestone 8 and present the Milestone 8 implementation plan before coding.
