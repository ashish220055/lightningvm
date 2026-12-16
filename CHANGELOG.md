# Changelog

All notable changes to **LightningVM** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [1.0.0] - 2026-12-16

### Added
- **v1.0.0 Release Verification, Benchmarks & Documentation:**
  - Verified live external E2E user journey (Chrome + REST + API key + `wss://lightningvm.duckdns.org/api/v1/ws/vms` + Swagger UI), failure/failover recovery (`503 NO_CAPACITY_AVAILABLE` when offline, TTL expiry cleanup, orphan reconciliation, service restart recovery), and security boundary enforcement.
  - Completed 100-sample benchmarks across local `/dev/kvm` (`1387.33 ms` p50 cold boot, `24.46 ms` p50 snapshot restore across 100/100 samples, `19.39 ms` p50 vsock exec), Control Plane pool (`35.60 ms` p50 checkout, `15.73 ms` p50 scheduling), and live hybrid WAN (`2456.20 ms` p50 server guest-ready, `0.0%` failure rate across 100 samples), plus [`benchmarks/scripts/benchmark_hybrid_deployment.py`](benchmarks/scripts/benchmark_hybrid_deployment.py).
  - Updated [`docs/threat_model.md`](docs/threat_model.md) with verified v1.0 security controls & honest limitations, expanded [`README.md`](README.md) with live dashboard screenshots (`docs/screenshots/`) and architecture/ops/troubleshooting guides, and added [`docs/demo_script.md`](docs/demo_script.md).
- **Hybrid Public Demo Release (Stages 1–9):**
  - Deployed Public Control Plane on AWS EC2 `t4g.small` (`aarch64` ARM64, `https://lightningvm.duckdns.org`) via Caddy + Docker Compose, paired over WireGuard (`wg0`) with mTLS + HMAC-SHA256 to a local WSL2 Ubuntu 24.04 `/dev/kvm` Firecracker `v1.18.0` node.
  - Added WireGuard-only `:8443` mTLS listener, bounded request body (`2MB`) + backend proxy timeouts, and explicit `404` edge blocking on `/internal/*` and `/metrics*` in `infra/deploy/Caddyfile`.
  - Fixed `host-agent/app/firecracker.py` `_vsock_request` `StreamReader` limit (`1 MiB`) so `65536`-byte truncated guest stdout JSON lines do not trigger `ValueError`.
  - Added backend Prometheus host/capacity/dependency gauges (`lightningvm_hosts_count`, `lightningvm_host_vcpu_*`, `lightningvm_host_memory_mb_*`, `lightningvm_dependency_healthy`), updated `infra/prometheus/alerts.yml`, expanded Grafana dashboard to 8 panels, hardened `infra/deploy/backup-postgres.sh`, and added `infra/deploy/restore-postgres.sh` + live restore verification.
  - Added live `compute_hosts_online` / `compute_hosts_total` telemetry to `/api/v1/dashboard/summary`, frontend `Compute: Online/Offline` indicator + fail-closed offline banner (`Layout.tsx`), live header quota synchronization, and expanded runbook/troubleshooting/benchmark docs.

- **Control Plane <-> Host Agent Security Hardening ([ADR-0001](docs/adr/0001-secure-control-plane-host-agent-channel.md)):**
  - Added mutually authenticated TLS (`HOST_AGENT_TLS_*` / `LIGHTNINGVM_AGENT_TLS_*`, `CERT_REQUIRED`) and fail-closed production validators rejecting plaintext HTTP, missing mTLS certificates, weak secrets, or identical bearer/HMAC keys.
  - Added Alembic migration `0005_secure_agent_creds` introducing `host_agent_credentials` (HMAC-hashed one-time `lvm_boot_...` -> per-host `lvm_agent_...` exchange, strict `host_id` & `agent_identity` binding, rotation, immediate revocation, and `backend/scripts/manage_host_credentials.py`) plus `executions.(vm_id, idempotency_key)` & `request_payload_hash`.
  - Added canonical `HMAC-SHA256` request signing (`METHOD + PATH + TIMESTAMP + NONCE + SHA256(BODY)`), `X-Request-ID`, `±60s` clock drift checks, and atomic Redis `SET NX EX` nonce replay protection failing closed (`503`) if Redis is unavailable.
  - Added SQLite WAL `DurableExecutionStore` (`host-agent/app/execution_store.py`) preventing duplicate guest execution across retries, concurrent bursts, and Host Agent restarts.
  - Updated `host-agent/systemd/lightningvm-host-agent.service`, `infra/deploy/{docker-compose.prod.yml,Caddyfile}`, `backend/Dockerfile`, `.github/workflows/ci.yml`, `.env.example`, `architecture.md`, `database_design.md`, `implementation_plan.md`, `docs/threat_model.md`, `docs/host_agent_protocol.md`, and `docs/runbooks/`.

- **Milestone 8:** Prewarmed VM pool, real Firecracker/pool benchmarks, security hardening, observability, and deployment stack:
  - Added `prewarmed_vms` ORM model (`backend/app/db/models/pool.py`), Alembic migration `0004_add_prewarmed_pool`, pool manager & replenisher (`backend/app/modules/pool/service.py`), atomic `FOR UPDATE SKIP LOCKED` checkout on `POST /api/v1/vms` with cold fallback, and reconciliation support.
  - Added production secret validation (`Settings.validate_production_secrets`), threat model ([`docs/threat_model.md`](docs/threat_model.md)), and security hardening test suite (`backend/tests/test_security_hardening.py`) + prewarmed pool tests (`backend/tests/test_prewarmed_pool.py`).
  - Added benchmark scripts (`benchmarks/scripts/benchmark_kvm_firecracker.py`, `benchmarks/scripts/benchmark_control_plane_pool.py`), executed 100-sample benchmarks against real `/dev/kvm` Firecracker `v1.18.0` and the PostgreSQL/Redis prewarmed pool, and published [`benchmarks/reports/benchmark-report.md`](benchmarks/reports/benchmark-report.md).
  - Configured Prometheus scrape & alerts (`infra/prometheus/`), Grafana provisioning & overview dashboard (`infra/grafana/`), `infra/docker-compose.yml` `monitoring` profile, `frontend/Dockerfile`, `infra/deploy/` (Caddy TLS reverse proxy, Nginx SPA config, `docker-compose.prod.yml`, PostgreSQL backup script), `backend/scripts/bootstrap_demo_user.py`, [`docs/runbooks/deployment-and-security.md`](docs/runbooks/deployment-and-security.md), and CI `container-builds` job.

### Milestone 7
  - Added Redis pub/sub publisher (`backend/app/websocket/pubsub.py`) and authenticated WebSocket endpoint `WS /api/v1/ws/vms` (`backend/app/websocket/router.py`), wired into VM lifecycle transitions and expiry/reconciliation background workers.
  - Added `GET /api/v1/vms/{vm_id}/executions` (`backend/app/modules/executions/`) for VM execution history listing and added `backend/tests/test_websocket.py`.
  - Built `frontend/` with React, TypeScript, Vite, Tailwind CSS, and React Router (`AuthContext`, `apiClient` with Bearer JWT refresh rotation & error envelope parsing, `useVmUpdates` WebSocket hook with exponential reconnect and automatic HTTP polling fallback).
  - Implemented `LoginPage`, `RegisterPage`, `DashboardPage` (with `LatencyChart` for p50/p95 provisioning latency), `VmsPage` (launch form + cursor-paginated fleet), `VmDetailPage` (event timeline + bounded execution console + stop/cancel), `ApiKeysPage` (one-time reveal & revocation), and a non-dismissible simulated-runtime banner whenever `is_simulated=true`.
  - Added Vitest + React Testing Library test suite (`frontend/src/test/App.test.tsx`) and CI job `frontend-lint-and-build` in `.github/workflows/ci.yml`.

### Milestone 6
  - Alembic migration `0003_add_vm_capacity_reserved` adding `vms.capacity_reserved` for exact-once idempotent capacity release.
  - Least-loaded host scheduler (`app/modules/scheduler/service.py`) using `SELECT ... FOR UPDATE`, filtering `online` hosts with fresh heartbeats, and integrating cleanly with VM creation, provisioning failure cleanup, and deletion.
  - Periodic TTL expiry worker (`expire_due_vms_once`) and cluster reconciliation worker (`reconcile_cluster_once`) handling stale hosts, orphaned/stuck VMs, and host reservation drift (`app/modules/scheduler/workers.py`).
  - Operator/internal host listing and status transition endpoints (`GET /internal/hosts`, `POST /internal/hosts/{host_id}/status`).
  - `GET /api/v1/dashboard/summary` endpoint (`app/modules/usage/router.py`).
  - Milestone 6 concurrency, multi-host, draining/offline, and worker tests (`test_scheduler_and_workers.py`).

### Milestone 5
  - Extended `guest-agent/src/guest_agent.py` with concurrent `exec` and `cancel` over `AF_VSOCK` (process-group isolation, sanitized environment, bounded stdout/stderr, wall-clock timeout `SIGKILL`, and request size caps) and rebuilt `python-slim-v1.ext4`.
  - Added Host Agent endpoints `POST /vms/{host_vm_id}/executions` and `POST /vms/{host_vm_id}/executions/{execution_id}/cancel`.
  - Extended `VMRuntimeAdapter`, `MockRuntimeAdapter` (in-memory simulation), `HostAgentClient`, and `FirecrackerRuntimeAdapter`.
  - Added Control Plane `executions` module (`POST /api/v1/vms/{vm_id}/executions`, `GET /api/v1/executions/{execution_id}`, `POST /api/v1/executions/{execution_id}/cancel`) and Prometheus execution metrics.
  - Added Control Plane execution tests (`test_executions.py`), Host Agent vsock execution tests, and live `/dev/kvm` Firecracker execution tests (`test_firecracker_kvm.py`).

### Milestone 4
  - `docs/runbooks/ubuntu-kvm-host-setup.md` and `docs/host_agent_protocol.md`.
  - `infra/scripts/install_firecracker.sh` (pinned Firecracker `v1.18.0` with SHA-256 verification).
  - `guest-agent/src/guest_agent.py` (`AF_VSOCK` port `5050` readiness server) and `images/scripts/build_guest_image.sh` (pinned `vmlinux-6.1.155` + reproducible `python-slim-v1.ext4` + `manifest.json`).
  - Control Plane internal host routes `/internal/hosts/{register,heartbeat,reconcile}` (`app/modules/hosts/`), `HostAgentClient` (`app/integrations/host_agent_client.py`), and `FirecrackerRuntimeAdapter` (`app/integrations/firecracker_runtime.py`).
  - `host-agent/` FastAPI service (`kvm.py`, `firecracker.py`, `control_plane_client.py`, `metrics.py`, `systemd/lightningvm-host-agent.service`).
  - Control Plane tests (`test_hosts_and_firecracker_runtime.py`), Host Agent unit/fake-process tests (`test_host_agent.py`), live KVM test (`test_firecracker_kvm.py`), and CI job `host-agent-lint-and-test`.

### Milestone 3
  - Alembic migration `0002_seed_profiles_and_images` idempotently seeding `small` / `medium` profiles and `python-slim-v1` image.
  - `GET /api/v1/vm-profiles` and `GET /api/v1/vm-images` (`app/modules/vm_profiles/`, `app/modules/vm_images/`).
  - `VMRuntimeAdapter` protocol (`app/integrations/vm_runtime.py`) and clearly labeled simulated `MockRuntimeAdapter` (`app/integrations/mock_runtime.py`).
  - Strict VM state machine (`app/modules/vms/state_machine.py`), transactional `vm_events`, idempotent `POST /api/v1/vms` (`202` + `409 IDEMPOTENCY_CONFLICT`), cursor-paginated `GET /api/v1/vms`, `GET /api/v1/vms/{id}`, `DELETE /api/v1/vms/{id}`, `GET /api/v1/vms/{id}/events`, and VM Prometheus metrics.
  - Milestone 3 tests (`test_vm_state_machine.py`, `test_vm_profiles_and_images.py`, `test_vms_lifecycle.py`).

### Milestone 2
  - Argon2id password hashing, short-lived JWT access/refresh tokens (`PyJWT`), and Redis session/revocation tracking (`app/core/security.py`, `app/core/dependencies.py`).
  - `POST /api/v1/auth/{register,login,refresh,logout}` (`app/modules/auth/`).
  - `GET /api/v1/users/me` with active quota summary (`app/modules/users/`).
  - `GET / POST / DELETE /api/v1/api-keys` with one-time raw key display (`lvm_...`) and HMAC-SHA256 peppered hashing (`app/modules/api_keys/`).
  - Redis fixed-window rate limiter, `assert_resource_owner`, concurrent VM & TTL `QuotaService` (`app/modules/usage/`), and append-only `AuditLog` persistence (`app/modules/audit/`).
  - Milestone 2 test suites (`test_auth.py`, `test_api_keys.py`, `test_rate_limit_and_quotas.py`).

### Milestone 1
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
