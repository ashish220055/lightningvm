# LightningVM — Development Log

A chronological record of meaningful milestone work. Does not replace the three source-of-truth documents.

---

## 2026-12-14 — Milestone 0: Repository & Contracts Baseline

- Inspected workspace and verified presence and consistency of `architecture.md`, `database_design.md`, `implementation_plan.md`, and `ANTIGRAVITY_INSTRUCTIONS.md`.
- Resolved minor layout discrepancies without altering the agreed architecture:
  - Placed database models and Alembic migrations at `backend/app/db/models/` and `backend/app/db/migrations/` (per `architecture.md` §4.1).
  - Placed backend test suites at `backend/tests/` (per `implementation_plan.md` §2).
  - Confirmed `/api/v1` as the canonical API prefix and `database_design.md` §3 as the authoritative column specification.
- Initialized isolated Git repository inside `lightningvm` on branch `main`.
- Added `.gitignore`, `.env.example`, `README.md`, `CHANGELOG.md`, `PROJECT_STATUS.md`, `docs/adr/0000-template.md`, initial directory scaffolding, and `.github/workflows/ci.yml`.

---

## 2026-12-14 — Milestone 1: Local Control-Plane Foundation

- Clarified infrastructure vs business API routing in `implementation_plan.md` §3.5 and documented it in `docs/api.md` (`/health/live`, `/health/ready`, `/metrics` unauthenticated at root; business APIs under `/api/v1/`).
- Created `infra/docker-compose.yml` (PostgreSQL 16 + Redis 7 + optional `full`-profile backend) and backend packaging (`backend/pyproject.toml`, `backend/Dockerfile`, `backend/alembic.ini`).
- Implemented FastAPI control-plane core (`config.py`, `logging.py` with secret redaction, `exceptions.py` standard error envelope, `main.py` lifespan), Redis client (`integrations/redis.py`), Prometheus `/metrics`, and `/health/live` + `/health/ready`.
- Implemented all 10 SQLAlchemy 2.x async models in `backend/app/db/models/` and reversible Alembic migration `0001_initial_schema.py` matching `database_design.md` §3–§5 and §9.
- Added 11 Milestone 1 tests covering app startup, live PostgreSQL/Redis connectivity, Alembic downgrade/upgrade/check cycle, `/health/live`, `/health/ready` (`200` and `503` without secret leakage), `/metrics`, error envelope, and log redaction; updated CI workflow in `.github/workflows/ci.yml`.

---

## 2026-12-14 — Milestone 2: Authentication, Keys & Quotas

- Added `argon2-cffi`, `pyjwt`, and `email-validator` to `backend/pyproject.toml`.
- Implemented Argon2id password hashing, JWT access/refresh tokens, and peppered HMAC-SHA256 API key generation/hashing in `backend/app/core/security.py`.
- Implemented auth/principal dependencies, `assert_resource_owner`, and Redis fixed-window rate limiting in `backend/app/core/dependencies.py`.
- Implemented `auth`, `users`, `api_keys`, `usage` (quotas), and `audit` modules under `/api/v1/` and mounted them in `backend/app/main.py`.
- Added 12 Milestone 2 tests across `test_auth.py`, `test_api_keys.py`, and `test_rate_limit_and_quotas.py` (23 total tests passing with 0 warnings) and updated `docs/api.md`, `README.md`, `CHANGELOG.md`, and `PROJECT_STATUS.md`.

---

## 2026-12-15 — Milestone 3: VM Lifecycle Using MockRuntime

- Added idempotent Alembic seed migration `0002_seed_profiles_and_images` for `small` / `medium` profiles and `python-slim-v1` image.
- Implemented `vm_profiles` (`GET /api/v1/vm-profiles`) and `vm_images` (`GET /api/v1/vm-images`) modules.
- Implemented `VMRuntimeAdapter` protocol (`app/integrations/vm_runtime.py`) and clearly marked simulated `MockRuntimeAdapter` (`app/integrations/mock_runtime.py`).
- Implemented strict VM state machine (`app/modules/vms/state_machine.py`), transactional `vm_events`, idempotent `POST /api/v1/vms` (`202` + `409 IDEMPOTENCY_CONFLICT`), cursor pagination on `GET /api/v1/vms`, `GET /api/v1/vms/{id}`, `DELETE /api/v1/vms/{id}`, `GET /api/v1/vms/{id}/events`, and VM Prometheus metrics.
- Added 72 Milestone 3 tests across `test_vm_state_machine.py`, `test_vm_profiles_and_images.py`, and `test_vms_lifecycle.py` (95 total tests passing with 0 warnings).

---

## 2026-12-15 — Milestone 4: Real Firecracker Host & Host Agent

- Created `docs/runbooks/ubuntu-kvm-host-setup.md` and `docs/host_agent_protocol.md`.
- Created pinned Firecracker `v1.18.0` installer (`infra/scripts/install_firecracker.sh`), minimal `AF_VSOCK` guest readiness daemon (`guest-agent/src/guest_agent.py`), and reproducible guest image builder (`images/scripts/build_guest_image.sh`).
- Verified Firecracker `v1.18.0` installation and built `vmlinux-6.1.155` + `python-slim-v1.ext4` + `manifest.json` in WSL2 Ubuntu 24.04.
- Implemented Control Plane `/internal/hosts/{register,heartbeat,reconcile}` (`app/modules/hosts/`), `HostAgentClient`, and `FirecrackerRuntimeAdapter`.
- Implemented `host-agent/` service (`kvm.py`, `firecracker.py`, `control_plane_client.py`, `metrics.py`, `main.py`, systemd unit) and added Control Plane tests (98 total passed) + Host Agent tests (4 passed, 1 KVM test skipped pending `kvm` group membership in WSL2).
- Verified live `/dev/kvm` Firecracker test (`test_real_firecracker_boot_readiness_and_repeated_cleanup`) passing in WSL2 Ubuntu 24.04 (`5 passed in 4.76s`) after adding user `ashis` to the `kvm` group.

---

## 2026-12-15 — Milestone 5: Bounded Guest Execution over vsock

- Extended `guest-agent/src/guest_agent.py` to support concurrent `ping`, `exec`, and `cancel` over `AF_VSOCK` with process-group isolation, bounded stdout/stderr, and wall-clock timeouts; rebuilt `python-slim-v1.ext4` in WSL2.
- Added Host Agent endpoints `POST /vms/{host_vm_id}/executions` and `POST /vms/{host_vm_id}/executions/{execution_id}/cancel`.
- Extended `VMRuntimeAdapter`, `MockRuntimeAdapter`, `HostAgentClient`, and `FirecrackerRuntimeAdapter` with execution and cancellation methods.
- Implemented Control Plane `executions` module (`POST /api/v1/vms/{vm_id}/executions`, `GET /api/v1/executions/{execution_id}`, `POST /api/v1/executions/{execution_id}/cancel`) and execution metrics.
- Verified Control Plane (`102 passed`) and Host Agent + live `/dev/kvm` Firecracker execution (`5 passed`).

---

## 2026-12-15 — Milestone 6: Scheduler, Capacity Accounting & Workers

- Added `Vm.capacity_reserved` and Alembic migration `0003_add_vm_capacity_reserved` for atomic exact-once host capacity release.
- Implemented least-loaded host scheduler (`app/modules/scheduler/service.py`) with `SELECT ... FOR UPDATE` reservations, fresh heartbeat filtering, and `draining`/`offline` enforcement.
- Implemented TTL expiry (`expire_due_vms_once`) and cluster reconciliation (`reconcile_cluster_once`) workers (`app/modules/scheduler/workers.py`), wired into `app/main.py` lifespan.
- Added `GET /internal/hosts`, `POST /internal/hosts/{host_id}/status`, and `GET /api/v1/dashboard/summary`.
- Added concurrency, multi-host, draining, and worker tests in `backend/tests/test_scheduler_and_workers.py` (`106 passed`).

## 2026-12-15 — Milestone 7: Frontend & Live Demo Experience
- Implemented user-scoped Redis pub/sub + authenticated `WS /api/v1/ws/vms` (`backend/app/websocket/`) wired to VM lifecycle service handlers and scheduler expiry/reconciliation background workers.
- Added `GET /api/v1/vms/{vm_id}/executions` and `backend/tests/test_websocket.py`.
- Built complete `frontend/` SPA in React + TypeScript + Vite + Tailwind CSS: AuthContext with JWT refresh rotation, `useVmUpdates` WebSocket-to-polling fallback hook, Dashboard with p50/p95 `LatencyChart`, VMs launch/list/pagination view, VM Detail view with event timeline & bounded Execution Console, API Keys view with one-time reveal, and prominent simulated-runtime banner whenever `is_simulated=true`.
- Added Vitest + React Testing Library flow tests (`frontend/src/test/App.test.tsx`) and `frontend-lint-and-build` CI job.

## 2026-12-15 — Milestone 8: Prewarmed Pool, Benchmarks, Security & Deployment Stack
- Added `prewarmed_vms` table (`0004_add_prewarmed_pool`), `PrewarmedVm` model, pool replenisher, and atomic `FOR UPDATE SKIP LOCKED` checkout on `POST /api/v1/vms` (`backend/app/modules/pool/service.py`, `backend/tests/test_prewarmed_pool.py`).
- Added `Settings.validate_production_secrets`, [`docs/threat_model.md`](docs/threat_model.md), and `backend/tests/test_security_hardening.py`.
- Executed 100-sample benchmarks against real `/dev/kvm` Firecracker `v1.18.0` and the Control Plane prewarmed pool (`benchmarks/scripts/`, [`benchmarks/reports/benchmark-report.md`](benchmarks/reports/benchmark-report.md)).
- Added Prometheus/Grafana configs (`infra/prometheus/`, `infra/grafana/`), `frontend/Dockerfile`, Caddy + production Compose stack (`infra/deploy/`), PostgreSQL backup script, demo user bootstrap (`backend/scripts/bootstrap_demo_user.py`), deployment runbook (`docs/runbooks/deployment-and-security.md`), and CI container build checks.

## 2026-12-15 — Post-Milestone-8 Audit & Snapshot Benchmark Cleanup Fix
- Diagnosed the 24/25 snapshot restore failure: `_run_snapshot_experiment` in `benchmarks/scripts/benchmark_kvm_firecracker.py` did not unlink the source VM's `fc-src.vsock` before sample `0`, triggering Firecracker `VsockUnixBackend: Address in use (os error 98)` (`400 Bad Request`). Fixed `vsock1.unlink(missing_ok=True)` in the source VM `finally:` block and re-ran the 100-sample cold boot + 25-sample snapshot/restore benchmark on WSL2 `/dev/kvm` (`25/25` snapshot restores passed, `p50 = 25.35 ms`).
- Re-verified `backend` (`110 passed`), `frontend` (`4 passed`, typecheck & build), and `host-agent` (`5 passed` in WSL2 KVM) cleanly.

---

## 2026-12-16 — Control Plane <-> Host Agent Communication Security Hardening
- Authored [ADR-0001](adr/0001-secure-control-plane-host-agent-channel.md) defining private WireGuard overlay, HTTPS + mutual TLS (`CERT_REQUIRED`), scoped bootstrap -> per-host revocable credentials, canonical HMAC-SHA256 request signing with fail-closed Redis nonce replay protection, and durable execution idempotency.
- Added Alembic migration `0005_secure_agent_creds` (`host_agent_credentials` table + `executions.idempotency_key`, `request_payload_hash`, unique `(vm_id, idempotency_key)`), operator CLI `backend/scripts/manage_host_credentials.py`, `/internal/hosts/credentials/*` routes, strict `host_id` & `agent_identity` binding, HMAC signing + client mTLS `SSLContext` in `HostAgentClient`, and `Idempotency-Key` enforcement on `POST /api/v1/vms/{vm_id}/executions`.
- Hardened `host-agent/` (`config.py`, `security.py`, `execution_store.py`, `control_plane_client.py`, `main.py`, `systemd/lightningvm-host-agent.service`) with Uvicorn `CERT_REQUIRED` mTLS, `HMAC-SHA256` + `±60s` clock drift + atomic Redis `SET NX` checks (failing closed `503`), SQLite WAL `DurableExecutionStore`, and `X-Request-ID` propagation.
- Updated `infra/deploy/{docker-compose.prod.yml,Caddyfile}`, `backend/Dockerfile`, `.github/workflows/ci.yml`, `.env.example`, `architecture.md`, `database_design.md`, `implementation_plan.md`, `docs/threat_model.md`, `docs/host_agent_protocol.md`, and `docs/runbooks/`.
- Verified: `backend` (`113 passed` + `alembic check` + `ruff`), `host-agent` in WSL2 `/dev/kvm` (`10 passed` incl. real Firecracker KVM, real Uvicorn `CERT_REQUIRED` mTLS, real Redis concurrent replay, SQLite crash recovery + `ruff`), `frontend` (`4 passed` + typecheck + build), and `docker compose -f infra/deploy/docker-compose.prod.yml config -q` (exit `0`).
