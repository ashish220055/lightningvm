# LightningVM — Project Status

- **Current completed milestone:** Milestone 8 — Performance, security, observability, and deployment readiness
- **Current project state:** Complete LightningVM Control Plane, Compute Plane (`host-agent/`, `guest-agent/`), React + TypeScript Dashboard (`frontend/`), Prewarmed VM Pool, Security Hardening (`docs/threat_model.md`), Prometheus/Grafana observability, real Firecracker `/dev/kvm` + prewarmed pool benchmarks, and production Docker/Caddy deployment stack (`infra/deploy/`) implemented and verified.
- **Implemented features:**
  - Milestones 1–7 + Milestone 8:
  - `0004_add_prewarmed_pool` Alembic migration + `PrewarmedVm` model (`backend/app/db/models/pool.py`) and `backend/app/modules/pool/service.py` (atomic `FOR UPDATE SKIP LOCKED` checkout, cold-boot fallback, background replenisher, capacity reconciliation).
  - `Settings.validate_production_secrets`, [`docs/threat_model.md`](docs/threat_model.md), and `backend/tests/test_security_hardening.py` + `backend/tests/test_prewarmed_pool.py`.
  - Benchmark tools (`benchmarks/scripts/`) and measured 100-sample report ([`benchmarks/reports/benchmark-report.md`](benchmarks/reports/benchmark-report.md)): real Firecracker `/dev/kvm` cold boot (`p50 = 1471.10 ms`, `p95 = 1802.80 ms`), Firecracker snapshot restore (`p50 = 25.35 ms`, `25/25` succeeded after fixing `fc-src.vsock` cleanup bug), vsock guest exec (`p50 = 18.78 ms`), and Control Plane prewarmed pool checkout (`p50 = 33.78 ms`, `p95 = 55.89 ms`).
  - Prometheus (`infra/prometheus/`), Grafana (`infra/grafana/`), `frontend/Dockerfile`, Caddy TLS + `infra/deploy/docker-compose.prod.yml`, `backup-postgres.sh`, `bootstrap_demo_user.py`, [`docs/runbooks/deployment-and-security.md`](docs/runbooks/deployment-and-security.md), and CI `container-builds`.
- **Database migration status:** `0004_add_prewarmed_pool` applied at `head`; `alembic check` passes.
- **Test status:**
  - `backend`: `ruff format --check`, `ruff check`, `alembic check`, and `pytest -v` → **110 passed** (against PostgreSQL 16 + Redis 7 + `MockRuntimeAdapter` / HTTP transport mocks).
  - `frontend`: `tsc --noEmit`, `vitest run` (**4 passed** with mocked `fetch`/`WebSocket`), `vite build` passed.
  - `host-agent` (WSL2 Ubuntu 24.04 `/dev/kvm`): `ruff check`, `pytest -v -rs` → **5 passed** (real `/dev/kvm` Firecracker boot, vsock execution, cleanup, plus fake-process reconciliation/crash tests).
- **Current Git branch:** `main` (synced with `origin/main`).
- **Known blockers / external infrastructure note:**
  - Public internet URL is not yet live solely because external VPS/KVM hardware, domain DNS, and hosting credentials are outside the local Windows/WSL2 workstation environment; deployment stack and runbook are complete in `infra/deploy/` and `docs/runbooks/deployment-and-security.md`.
- **Instructions for resuming work:**
  1. Provision external Public Control Plane VPS + Private Ubuntu 24.04 KVM Compute Node + domain DNS and follow `docs/runbooks/deployment-and-security.md` to publish the live URL.
