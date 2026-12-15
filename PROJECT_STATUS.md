# LightningVM — Project Status

- **Current completed milestone:** Milestone 8 + Control Plane <-> Host Agent Communication Hardening ([ADR-0001](docs/adr/0001-secure-control-plane-host-agent-channel.md))
- **Current project state:** Complete LightningVM Control Plane, Compute Plane (`host-agent/`, `guest-agent/`), React + TypeScript Dashboard (`frontend/`), Prewarmed VM Pool, Security Hardening (`docs/threat_model.md`, mTLS, per-host revocable DB credentials, HMAC-SHA256 + Redis replay protection, durable execution idempotency), Prometheus/Grafana observability, real Firecracker `/dev/kvm` + prewarmed pool benchmarks, and production Docker/Caddy deployment stack (`infra/deploy/`) implemented and verified.
- **Implemented features:**
  - Milestones 1–8 + Control Plane <-> Host Agent Security Hardening:
  - `0004_add_prewarmed_pool` and `0005_secure_agent_creds` Alembic migrations (`PrewarmedVm`, `HostAgentCredential`, and `executions.(vm_id, idempotency_key)`).
  - Mutual TLS (`HOST_AGENT_TLS_*` / `LIGHTNINGVM_AGENT_TLS_*`, `CERT_REQUIRED`), scoped `bootstrap` -> per-host `agent` token exchange (`backend/scripts/manage_host_credentials.py`), `HMAC-SHA256` request signing with Redis `SET NX` replay protection, and SQLite WAL execution deduplication (`host-agent/app/execution_store.py`).
  - `Settings.validate_production_secrets`, `HostAgentSettings.validate_tls_and_production_settings`, [`docs/threat_model.md`](docs/threat_model.md), `backend/tests/test_security_hardening.py`, `backend/tests/test_secure_agent_channel.py`, `backend/tests/test_prewarmed_pool.py`, and `host-agent/tests/test_security_and_idempotency.py`.
  - Benchmark tools (`benchmarks/scripts/`) and measured 100-sample report ([`benchmarks/reports/benchmark-report.md`](benchmarks/reports/benchmark-report.md)): real Firecracker `/dev/kvm` cold boot (`p50 = 1471.10 ms`, `p95 = 1802.80 ms`), Firecracker snapshot restore (`p50 = 25.35 ms`, `25/25` succeeded after fixing `fc-src.vsock` cleanup bug), vsock guest exec (`p50 = 18.78 ms`), and Control Plane prewarmed pool checkout (`p50 = 33.78 ms`, `p95 = 55.89 ms`).
  - Prometheus (`infra/prometheus/`), Grafana (`infra/grafana/`), `frontend/Dockerfile`, Caddy TLS + `infra/deploy/docker-compose.prod.yml`, `backup-postgres.sh`, `bootstrap_demo_user.py`, [`docs/runbooks/deployment-and-security.md`](docs/runbooks/deployment-and-security.md), and CI `container-builds`.
- **Database migration status:** `0005_secure_agent_creds` applied at `head`; `alembic check` passes.
- **Test status:**
  - `backend`: `ruff format --check app tests scripts`, `ruff check app tests scripts`, `alembic check`, and `pytest -v` -> **113 passed** (against PostgreSQL 16 + Redis 7 + real X.509 TLS/mTLS socket server tests + `MockRuntimeAdapter`).
  - `frontend`: `tsc --noEmit`, `vitest run` (**4 passed** with mocked `fetch`/`WebSocket`), `vite build` passed.
  - `host-agent` (WSL2 Ubuntu 24.04 `/dev/kvm` + Docker Redis 7): `ruff check`, `ruff format --check`, `pytest -v -rs` -> **10 passed** (real `/dev/kvm` Firecracker boot/vsock exec/cleanup, real Uvicorn `CERT_REQUIRED` mTLS cert tests, real Redis concurrent replay check, SQLite crash recovery, and fake-process tests).
- **Current Git branch:** `main` (synced with `origin/main`).
- **Known blockers / external infrastructure note:**
  - Public internet URL is not yet live solely because external VPS/KVM hardware, domain DNS, and hosting credentials are outside the local Windows/WSL2 workstation environment; deployment stack and runbook are complete in `infra/deploy/` and `docs/runbooks/deployment-and-security.md`.
- **Instructions for resuming work:**
  1. Provision external Public Control Plane VPS + Private Ubuntu 24.04 KVM Compute Node + domain DNS and follow `docs/runbooks/deployment-and-security.md` to publish the live URL.
