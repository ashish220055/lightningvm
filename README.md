# LightningVM

On-demand isolated Linux microVM provisioning and bounded code-execution platform built with **FastAPI**, **PostgreSQL**, **Redis**, **React**, and **Firecracker**.

> **Current Status:** **Milestone 4 (Real Firecracker Host & Host Agent)** implemented and unit-tested. Includes Ubuntu 24.04 KVM setup runbook, SHA-256 verified Firecracker `v1.18.0` installer, reproducible `vmlinux-6.1.155` + `python-slim-v1.ext4` image builder with `AF_VSOCK` guest readiness daemon, `host-agent/` service + systemd unit, Control Plane `/internal/hosts/*` APIs, and `FirecrackerRuntimeAdapter`. Live `/dev/kvm` boot tests are included (`host-agent/tests/test_firecracker_kvm.py`) and ready to run once the WSL/Linux user is added to the `kvm` group.

---

## Source-of-Truth Documents

These documents define the normative contract for the project. Any architectural change requires an approved Architecture Decision Record (ADR) in `docs/adr/`.

- [`architecture.md`](architecture.md) — System boundaries, frozen technology stack, VM state machine, security model, and 500 ms latency objective.
- [`database_design.md`](database_design.md) — PostgreSQL schema, constraints, indexes, transactions, and Alembic migration order.
- [`implementation_plan.md`](implementation_plan.md) — API contracts (`/api/v1`), module breakdown, milestones, testing strategy, and deployment checklist.
- [`ANTIGRAVITY_INSTRUCTIONS.md`](ANTIGRAVITY_INSTRUCTIONS.md) — Engineering workflow and milestone handoff rules.
- [`PROJECT_STATUS.md`](PROJECT_STATUS.md) — Current milestone state and resume instructions.

---

## Architecture Overview

LightningVM separates a modular **Control Plane** from a restricted **Compute Plane**:

- **Control Plane (`backend/`):** Python 3.12 + FastAPI modular monolith handling JWT/API-key auth, quotas, VM lifecycle state machine, least-loaded host scheduling, PostgreSQL persistence (SQLAlchemy 2.x async + Alembic), Redis coordination, WebSockets, and Prometheus metrics.
- **Compute Plane (`host-agent/`, `guest-agent/`):** A systemd-managed Python Host Agent on Ubuntu 24.04 LTS with KVM that drives Firecracker microVMs and executes bounded commands over `vsock` via a minimal guest agent.
- **Local Development Abstraction:** Local API and CI development use `MockRuntime` to simulate VM lifecycle transitions without KVM. `MockRuntime` is strictly for development/testing and is never represented as hardware-isolated microVM execution.
- **Dashboard (`frontend/`):** React + TypeScript + Vite + Tailwind CSS UI for VM creation, live lifecycle updates, bounded command execution, API key management, and latency metrics.

---

## Repository Structure

```text
lightningvm/
├── architecture.md          # Architecture source of truth
├── database_design.md       # Database source of truth
├── implementation_plan.md   # Implementation plan & API contract
├── PROJECT_STATUS.md        # Milestone continuity record
├── CHANGELOG.md             # Release & milestone changelog
├── .env.example             # Environment variable template (no secrets)
├── .gitignore               # Ignored build, env, and VM artifacts
├── backend/                 # FastAPI control plane (`app/db/models`, `app/db/migrations`, `tests/`)
├── frontend/                # React + TypeScript + Vite dashboard
├── host-agent/              # Linux/KVM Firecracker host agent
├── guest-agent/             # In-guest vsock command execution service
├── images/                  # Reproducible kernel/rootfs build scripts
├── infra/                   # Docker Compose, Prometheus, Grafana, deploy configs
├── benchmarks/              # Provisioning latency benchmark scripts and reports
├── docs/                    # ADRs, development log, runbooks, threat model
└── .github/workflows/       # GitHub Actions CI workflows
```

---

## Fresh Clone Setup

Prerequisites for upcoming local milestones:
- Git
- Python 3.12
- Node.js (LTS) & npm (for `frontend/` starting Milestone 7)
- Docker & Docker Compose (for PostgreSQL, Redis, Prometheus, Grafana starting Milestone 1)
- WSL Ubuntu 24.04 / Linux (recommended for local development); real Firecracker testing requires a Linux host with `/dev/kvm`.

Initial setup and local control-plane run (Milestone 1):

```bash
git clone <your-repo-url> lightningvm
cd lightningvm
cp .env.example .env

# 1. Start PostgreSQL 16 and Redis 7
docker compose -f infra/docker-compose.yml up -d postgres redis

# 2. Create Python 3.12 environment and install backend dependencies
python -m venv backend/.venv
# Windows PowerShell: backend\.venv\Scripts\Activate.ps1
# Linux/macOS/WSL:   source backend/.venv/bin/activate
pip install -e "./backend[dev]"

# 3. Apply database migrations and start the API
cd backend
alembic upgrade head
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

Verify endpoints:
- `GET http://localhost:8000/health/live` -> `{"status": "alive"}`
- `GET http://localhost:8000/health/ready` -> `{"status": "ready", "checks": {"database": "ok", "redis": "ok"}}`
- `GET http://localhost:8000/metrics` -> Prometheus text exposition
- `GET http://localhost:8000/api/v1/docs` -> OpenAPI Swagger UI

Update the placeholder secrets in `.env` before non-local use. Never commit `.env` or real credentials.

---

## Git Branch & Commit Conventions

- `main` — stable, deployable branch
- `feat/<short-name>` — focused feature work
- `fix/<short-name>` — focused bug fixes
- `docs/<short-name>` — documentation updates

Commit after coherent, verified units of work using clear prefixes (`docs:`, `chore:`, `feat:`, `fix:`, `test:`, `ci:`).

---

## Milestone Roadmap

| Milestone | Scope | Status |
| --- | --- | --- |
| 0 | Repository, source-of-truth baseline, scaffolding, CI skeleton | Completed |
| 1 | Local control-plane foundation (FastAPI, Compose, DB models, Alembic) | Completed |
| 2 | Authentication, API keys, rate limiting, and quotas | Completed |
| 3 | VM lifecycle state machine with `MockRuntime` | Completed |
| 4 | Real Firecracker host, images, Host Agent, guest readiness | Implemented (live KVM pending `kvm` group check) |
| 5 | Guest execution over vsock with bounded limits | Pending |
| 6 | Scheduler, atomic reservations, expiry & reconciliation | Pending |
| 7 | React frontend dashboard & WebSocket updates | Pending |
| 8 | Prewarmed pool, benchmarks, threat model, public deployment | Pending |
