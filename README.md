# LightningVM

On-demand isolated Linux microVM provisioning and bounded code-execution platform built with **FastAPI**, **PostgreSQL**, **Redis**, **React**, and **Firecracker**.

> **v1.0.0 Portfolio Demo:** Public Control Plane live at **`https://lightningvm.duckdns.org`** (AWS EC2 `t4g.small`, Caddy HTTPS) paired over a **WireGuard + mTLS + HMAC-SHA256** private tunnel with a real **Firecracker `v1.18.0` (`/dev/kvm`)** compute node running Ubuntu 24.04. When the local compute machine is offline, the website and API stay available and VM launches fail closed (`503 NO_CAPACITY_AVAILABLE`) without mock fallback.

![LightningVM Dashboard Overview](docs/screenshots/dashboard.png)

---

## 1. Project Overview

LightningVM provides temporary Linux execution environments through an authenticated REST/WebSocket API and a React TypeScript dashboard. Instead of sharing a host kernel across tenant containers, every VM runs inside its own hardware-virtualized **Firecracker microVM** via Linux **KVM**, and every command runs inside the guest over a bounded **`AF_VSOCK`** channel without SSH or guest outbound networking.

## 2. Features

- **Real Hardware Virtualization:** Provisions dedicated **Firecracker `v1.18.0`** microVMs over `/dev/kvm` from immutable, SHA-256-verified kernel and rootfs artifacts (`vmlinux-6.1.155`, `python-slim-v1`).
- **Asynchronous Lifecycle & Real-Time UI:** `POST /api/v1/vms` returns `202 Accepted` immediately while WebSockets (`WS /api/v1/ws/vms`, backed by Redis pub/sub with polling fallback) stream `queued → provisioning → starting → ready → stopping → stopped` updates and live compute host availability (`Compute: Online` / `Compute: Offline`).
- **Prewarmed VM Pool & Cold Fallback:** Atomic `SELECT ... FOR UPDATE SKIP LOCKED` checkout from `prewarmed_vms` delivers `<50 ms` warm provisioning when enabled, cleanly falling back to on-demand cold boot when the pool is disabled or empty.
- **Bounded Execution Console:** Runs non-interactive commands inside ready microVMs over `AF_VSOCK` with server-enforced command byte caps (`16 KiB`), profile execution timeouts, process-group `SIGKILL` cleanup, and UTF-8 output truncation (`64 KiB`).
- **Defense-in-Depth Security:** Argon2id passwords, short-lived JWTs with Redis `jti` revocation, HMAC-SHA256 peppered API keys (`lvm_...`), per-host revocable agent credentials, mutual TLS (`CERT_REQUIRED`), canonical HMAC-SHA256 request signing with fail-closed Redis nonce replay protection, and SQLite WAL execution deduplication.
- **Observability & Automated Backups:** Prometheus metrics & alert rules, Grafana overview dashboard, structured secret-redacting JSON logs, daily `02:30 UTC` `pg_dump` backups, and background TTL expiry + orphan reconciliation workers.

![LightningVM Execution Console](docs/screenshots/vm-execution-console.png)

---

## 3. Architecture Diagram

```mermaid
flowchart LR
    User["External Browser / API Client"] -->|"HTTPS 443 / WSS (Let's Encrypt)"| Caddy["Caddy Edge (16.179.219.20)<br/>blocks /internal/* & /metrics* -> 404"]

    subgraph CP["Public Control Plane (AWS EC2 t4g.small ARM64)"]
        Caddy -->|"/*"| FE["Nginx React SPA :80"]
        Caddy -->|"/api/*, /health/*"| API["FastAPI Control Plane :8000"]
        API --> PG["PostgreSQL 16 (private bridge)"]
        API --> Redis["Redis 7 (private bridge)"]
        Prom["Prometheus 127.0.0.1:9090"] -->|"scrape :8000/metrics"| API
        Graf["Grafana 127.0.0.1:3000"] --> Prom
        CaddyWG["Caddy mTLS :8443<br/>(control-plane.internal)"] --> API
    end

    CP <==>|"WireGuard wg0 (UDP 51820)<br/>10.80.0.1 <-> 10.80.0.2<br/>HTTPS + mTLS + HMAC-SHA256"| CN

    subgraph CN["Private Compute Plane (Ubuntu 24.04 x86_64 KVM)"]
        Agent["systemd lightningvm-host-agent<br/>https://10.80.0.2:8090 + SQLite WAL"]
        LRedis["Loopback Redis 127.0.0.1:6380<br/>(Replay Nonces)"]
        Agent --> LRedis
        Agent -->|"0700 workspace + 0600 socket"| FC["Firecracker v1.18.0 (/dev/kvm)"]
        FC <-->|"AF_VSOCK :5050"| Guest["python-slim-v1 Guest Agent<br/>(No guest/TAP NIC)"]
    end
```

Normative contracts live in:
- [`architecture.md`](architecture.md) — System boundaries, frozen stack, VM state machine, and the 500 ms objective
- [`database_design.md`](database_design.md) — PostgreSQL schema, indexes, transactions, and Alembic order
- [`implementation_plan.md`](implementation_plan.md) — `/api/v1` contract, module layout, milestones, and testing strategy
- [`docs/adr/`](docs/adr/) — Approved Architecture Decision Records ([ADR-0001](docs/adr/0001-secure-control-plane-host-agent-channel.md))

---

## 4. Technology Stack

| Layer | Technology |
| --- | --- |
| **Control Plane API** | Python 3.12, FastAPI, Pydantic v2, Uvicorn/uvloop, HTTPX |
| **Database & Migrations** | PostgreSQL 16, SQLAlchemy 2.x async (`asyncpg`), Alembic (`0001`–`0005`) |
| **Coordination & Pub/Sub** | Redis 7 (rate limits, JWT blocklist, scheduling locks, WebSocket pub/sub, nonces) |
| **Compute & MicroVM Runtime** | Ubuntu 24.04 LTS, `/dev/kvm`, `/dev/vhost-vsock`, Firecracker `v1.18.0`, Python Host Agent (`systemd`), SQLite WAL |
| **Guest Environment** | Alpine rootfs + Linux `vmlinux-6.1.155` + Python 3.12 + `guest-agent/src/guest_agent.py` |
| **Frontend Dashboard** | React 18, TypeScript, Vite, Tailwind CSS, Vitest |
| **Ingress, Security & Ops** | Caddy 2.9 (auto-TLS + internal `:8443` mTLS), WireGuard `wg0`, Prometheus, Grafana, Docker Compose |

---

## 5. How the Control Plane and Compute Plane Communicate

All management and telemetry traffic between the public Control Plane and private Compute Plane traverses a private **WireGuard** point-to-point overlay (`10.80.0.1/24` ↔ `10.80.0.2/24`, documented in [ADR-0001](docs/adr/0001-secure-control-plane-host-agent-channel.md) and [`docs/host_agent_protocol.md`](docs/host_agent_protocol.md)):

1. **Transport (HTTPS + mTLS):** Both `HostAgentClient` (`backend/app/integrations/host_agent_client.py`) and Host Agent Uvicorn (`10.80.0.2:8090`, plus Caddy internal listener `10.80.0.1:8443` with `strict_sni_host`) enforce TLS 1.2+ with `CERT_REQUIRED` client certificate chain verification against the internal CA.
2. **Per-Host Revocable Credentials (`0005_secure_agent_creds`):** An operator issues a short-lived single-use `lvm_boot_...` bootstrap token (`backend/scripts/manage_host_credentials.py`), which the Host Agent exchanges on `/internal/hosts/register` for a scoped `lvm_agent_...` credential stored as an HMAC-SHA256 hash in `host_agent_credentials` and bound strictly to `(host_id, agent_identity)`.
3. **HMAC-SHA256 Request Signing & Replay Protection:** Every request carries `X-Request-ID`, `X-Request-Timestamp`, `X-Request-Nonce`, and `X-Request-Signature` computed over `METHOD + PATH + TIMESTAMP + NONCE + SHA256(BODY)`. Both sides reject `>60s` clock drift and atomically consume nonces in Redis via `SET NX EX` (failing closed with `503` if Redis is unavailable).
4. **Heartbeats & Stale Reconciliation:** Host Agent heartbeats every `10s`; if a host misses heartbeats for `>30s`, `reconciler_worker` (`backend/app/modules/scheduler/workers.py`) marks it `offline`, refuses new placements (`503 NO_CAPACITY_AVAILABLE`), and reconciles inventory once the agent reconnects.

---

## 6. How Firecracker MicroVMs Are Created

1. Client calls `POST /api/v1/vms` with `Idempotency-Key`, `profile` (`small` or `medium`), and `image` (`python-slim-v1`).
2. `backend/app/modules/vms/service.py` enforces rate limits, concurrent VM quotas (`default_user_max_concurrent_vms=2`), TTL bounds (`30–600s`), and DB profile/image allowlists, persisting a `queued` row before returning `202 Accepted`.
3. **Warm path (optional pool):** If `ENABLE_PREWARMED_POOL=true`, `claim_ready_pool_slot` claims a ready slot in `prewarmed_vms` using `SELECT ... FOR UPDATE SKIP LOCKED`.
4. **Cold path / background provisioning:** The least-loaded scheduler (`backend/app/modules/scheduler/service.py`) locks an `online` host row (`SELECT ... FOR UPDATE`), verifies free `vcpu` and `memory_mb`, increments `reserved_vcpu` / `reserved_memory_mb`, transitions the VM to `provisioning`, and invokes Host Agent `POST /vms`.
5. On the compute node, `FirecrackerManager` (`host-agent/app/firecracker.py`) validates profile bounds and image SHA-256 digests against `manifest.json`, creates a `0700` per-VM workspace (`/var/lib/lightningvm/workspaces/fc-<uuid>`), copies the immutable `rootfs.ext4`, writes `vm_config.json` (kernel, rootfs, `virtio-vsock` CID/UDS, **no TAP/network NIC**), spawns `/usr/local/bin/firecracker`, and polls `vsock.sock` (`CONNECT 5050` + `{"type":"ping"}`) until the guest agent answers `ready`.

---

## 7. How Guest Code Execution Works

1. Client submits `POST /api/v1/vms/{vm_id}/executions` with an `Idempotency-Key` and bounded `command` (`<=16,384` bytes) + `timeout_seconds`.
2. Control Plane verifies VM ownership (`assert_resource_owner`), confirms `status == "ready"`, persists the `executions` row enforcing `UNIQUE (vm_id, idempotency_key)`, and dispatches signed `POST /vms/{host_vm_id}/executions` to Host Agent.
3. Host Agent deduplicates concurrently and across agent restarts using SQLite WAL (`host-agent/app/execution_store.py`) and forwards a JSON-line request over the VM's Unix domain vsock bridge (`CONNECT 5050\n`).
4. Inside the microVM, `guest-agent/src/guest_agent.py` runs the command in its own process group (`start_new_session=True`) with a sanitized environment (`PATH`, `HOME=/tmp`, `LANG`), drains stdout/stderr concurrently up to `max_output_bytes` (`65,536` bytes), kills the entire process group with `SIGKILL` on timeout/cancel, and returns `{status, exit_code, stdout, stderr, duration_ms, truncated}` (`1 MiB` host-agent `StreamReader` cap).

---

## 8. Database Overview

PostgreSQL 16 is the durable source of truth (managed via Alembic migrations `0001`–`0005` in `backend/app/db/migrations/versions/`):

| Table | Purpose |
| --- | --- |
| `users` | Account email (unique lowercase), Argon2id password hash, role, status |
| `api_keys` | Peppered HMAC-SHA256 key hash, display prefix (`lvm_...`), `expires_at`, `revoked_at` |
| `vm_profiles` | Server-approved presets (`small`: 1 vCPU/256 MiB/512 MiB disk; `medium`: 2/512/1024) |
| `vm_images` | Immutable kernel & rootfs SHA-256 digests (`python-slim-v1:1.0.0`) |
| `hosts` & `host_heartbeats` | Compute node status (`online`/`offline`), total & reserved vCPU/RAM, heartbeat history |
| `host_agent_credentials` | One-time `bootstrap` & scoped `agent` token hashes bound to `host_id` & `agent_identity` |
| `vms` & `vm_events` | Durable VM lifecycle, `capacity_reserved` flag, timestamps, append-only state audit trail |
| `prewarmed_vms` | Warm pool inventory claimed atomically via `FOR UPDATE SKIP LOCKED` |
| `executions` | Bounded command text, exit status, bounded stdout/stderr, `duration_ms`, `(vm_id, idempotency_key)` |
| `audit_logs` | Append-only security & lifecycle audit events (`vm.access_denied`, key/credential lifecycle, logins) |

Redis 7 handles only ephemeral state: rate-limit counters, access JWT `jti` blocklist, refresh session rotation, WebSocket pub/sub channels, and Host Agent replay-protection nonces.

---

## 9. Local Development Setup

Prerequisites: Python 3.12 (`uv` or `venv`), Node.js LTS + `npm`, Docker & Docker Compose. (Real Firecracker testing additionally requires Linux or WSL2 Ubuntu 24.04 with `/dev/kvm`.)

```bash
git clone https://github.com/ashish220055/lightningvm.git
cd lightningvm
cp .env.example .env

# 1. Start PostgreSQL 16 and Redis 7
docker compose -f infra/docker-compose.yml up -d postgres redis

# 2. Install backend dependencies, run migrations, and start the Control Plane API (MockRuntime by default)
cd backend
uv run --extra dev alembic upgrade head
uv run --extra dev uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

# 3. In another terminal, install and run the React dashboard
cd ../frontend
npm install
npm run dev
```

Verify locally:
- Dashboard UI: `http://localhost:5173` (note: dev defaults set `VM_RUNTIME=mock`, showing an explicit non-dismissible amber simulated banner)
- OpenAPI Swagger UI: `http://localhost:8000/api/v1/docs`
- Probes & metrics: `http://localhost:8000/health/live`, `http://localhost:8000/health/ready`, `http://localhost:8000/metrics`

---

## 10. Deployment Instructions

LightningVM splits public ingress/state from untrusted KVM execution across two roles:

1. **Role A — Public Control Plane (`infra/deploy/docker-compose.prod.yml`):** Ubuntu 24.04 cloud VM (`x86_64` or `arm64`, deployed on AWS EC2 `t4g.small` with 2 GiB swapfile) running `caddy`, `frontend`, `backend`, `postgres`, `redis`, `prometheus`, and `grafana`, plus `wg0` (`10.80.0.1/24`) and daily `cron` backups (`infra/deploy/backup-postgres.sh`).
2. **Role B — Private Compute Node (`docs/runbooks/ubuntu-kvm-host-setup.md`):** Ubuntu 24.04 `x86_64` host with `/dev/kvm`, `/dev/vhost-vsock`, Firecracker `v1.18.0` (`infra/scripts/install_firecracker.sh`), built guest image (`images/scripts/build_guest_image.sh`), dedicated `lightningvm-agent` user, loopback Redis for replay nonces, and `host-agent/systemd/lightningvm-host-agent.service` listening on `10.80.0.2:8090` over WireGuard.

Full step-by-step commands for CA/leaf mTLS cert issuance, one-time host bootstrap tokens, UFW/WireGuard configuration, and backup/restore tests are documented in [`docs/runbooks/deployment-and-security.md`](docs/runbooks/deployment-and-security.md) and [`docs/cloud_infrastructure_plan.md`](docs/cloud_infrastructure_plan.md).

---

## 11. API Documentation

- **Live Interactive Docs:** `https://lightningvm.duckdns.org/api/v1/docs`
- **Reference Specification:** [`docs/api.md`](docs/api.md)

Core endpoints (all business APIs live under `/api/v1`; infrastructure probes `/health/live`, `/health/ready`, `/metrics` live at root and `/internal/*` + `/metrics*` return `404` through Caddy):
- Auth & Keys: `POST /api/v1/auth/{register,login,refresh,logout}`, `GET /api/v1/users/me`, `GET|POST|DELETE /api/v1/api-keys`
- Catalog & Dashboard: `GET /api/v1/vm-profiles`, `GET /api/v1/vm-images`, `GET /api/v1/dashboard/summary`
- MicroVMs & Executions: `POST|GET /api/v1/vms`, `GET|DELETE /api/v1/vms/{id}`, `GET /api/v1/vms/{id}/events`, `POST|GET /api/v1/vms/{id}/executions`, `GET /api/v1/executions/{id}`, `POST /api/v1/executions/{id}/cancel`, `WS /api/v1/ws/vms`

---

## 12. Benchmark Results

Measured across **100 samples per mode** (`concurrency = 1`, `small` profile `1 vCPU / 256 MiB`, `python-slim-v1:1.0.0`, real `Firecracker v1.18.0` on `/dev/kvm`; full methodology and hardware details in [`benchmarks/reports/benchmark-report.md`](benchmarks/reports/benchmark-report.md)):

| Benchmark Mode | Samples (Fail Rate) | Avg (ms) | p50 (ms) | p95 (ms) | p99 (ms) | Max (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Control Plane Prewarmed Pool Checkout (`POST /vms` -> `ready`)** | `100` (`0.0%`) | 36.53 | **35.60** | **54.71** | 73.63 | 92.12 |
| **Local `/dev/kvm` Cold Boot to `AF_VSOCK` Ready** | `100` (`0.0%`) | 1445.95 | **1387.33** | **1828.30** | 2330.89 | 2655.55 |
| **Firecracker Snapshot Restore (`/snapshot/load`)** | `100` (`0.0%`) | 25.08 | **24.46** | **30.68** | 32.64 | 33.74 |
| **Local Guest Python Exec over `AF_VSOCK`** | `100` (`0.0%`) | 19.93 | **19.39** | **27.69** | 37.32 | 37.46 |
| **Live Hybrid WAN API `202` Acceptance (`https://lightningvm.duckdns.org`)** | `100` (`0.0%`) | 318.34 | **309.35** | **344.91** | 462.30 | 694.99 |
| **Live Hybrid WAN Server Provisioning (`ready_at - requested_at`)** | `100` (`0.0%`) | 2542.38 | **2456.20** | **3023.56** | 3170.33 | 3207.70 |
| **Live Hybrid WAN Pure Guest Exec (`duration_ms`)** | `100` (`0.0%`) | 23.42 | **15.00** | **51.70** | 145.04 | 248.00 |

- **500 ms target honesty:** HTTP `202 Accepted` measures queueing only and does **not** count toward readiness. Cold Firecracker boots do not meet 500 ms (`1.39 s` local p50, `2.46 s` hybrid WAN p50); **prewarmed pooling** meets `<500 ms` (`35.60 ms` p50, `54.71 ms` p95 inside the control plane).

---

## 13. Security Overview

- **Private Control ↔ Compute Boundary:** WireGuard `wg0`, mutual TLS (`CERT_REQUIRED` on both ends), one-time bootstrap → host-bound `agent` tokens, HMAC-SHA256 request signing, `±60s` timestamp drift, and fail-closed Redis nonce replay checks.
- **Public Edge & Store Isolation:** Ports `3000`, `5432`, `6379`, `8000`, `8090`, `8443`, `9090` are closed externally; Caddy drops `/internal/*` and `/metrics*` (`404`) and enforces HTTPS + security headers + `2 MB` body cap.
- **Guest & Tenant Isolation:** Non-interactive command validation (`<=16 KiB`), `64 KiB` stdout/stderr truncation, `SIGKILL` process-group timeout, zero host secrets or host directories inside guests, no guest TAP/network egress (`AF_VSOCK` only), `0700` per-VM workspaces, and cross-user `403` enforcement with PostgreSQL `audit_logs`.
- Full STRIDE threat model, verified controls, and open risks: [`docs/threat_model.md`](docs/threat_model.md).

---

## 14. Known Limitations

1. **No Independent Security Audit:** Self-verified via automated suites and live probes; not audited by an external third party.
2. **WSL2 KVM Compute Node:** The live demo compute node runs on WSL2 Ubuntu 24.04 (`6.18.33.2-microsoft-standard-WSL2`) rather than bare-metal Ubuntu 24.04; VM provisioning returns `503 NO_CAPACITY_AVAILABLE` whenever the local machine is offline.
3. **No Firecracker `jailer` / Per-VM Cgroup Slices:** Firecracker runs under restricted user `lightningvm-agent` with `0700` per-VM directories, without Firecracker's `jailer` chroot/seccomp isolation yet.
4. **Cold-Boot Public Mode:** `ENABLE_PREWARMED_POOL=false` on the free hybrid demo to minimize idle laptop load, so live public boots take ~2.5–2.8 s over WAN instead of `<500 ms`.
5. **Single-Host State & Experimental Snapshots:** Backups live on EC2's EBS volume (`/var/backups/lightningvm`), and Firecracker snapshot restore (`24.46 ms` p50) is benchmarked sequentially only (no CoW multi-VM snapshot cloning).

---

## 15. Troubleshooting Instructions

- **UI shows `Compute: Offline` / `503 NO_CAPACITY_AVAILABLE`:** Expected fail-closed state when the WSL2 compute node is offline or WireGuard is down. On WSL2, run `sudo systemctl status wg-quick@wg0 lightningvm-host-agent` and `ping -c 3 10.80.0.1`.
- **Internal mTLS `:8443` returns HTTP `421`:** Caddy `strict_sni_host` requires matching SNI (`control-plane.internal`), not IP literal `10.80.0.1`. Verify `/etc/hosts` maps `10.80.0.1 control-plane.internal` on the compute node.
- **Database recovery / disaster restore:** Verify or restore daily dumps cleanly with `infra/deploy/restore-postgres.sh`.
- Full runbook & troubleshooting guide: [`docs/runbooks/deployment-and-security.md`](docs/runbooks/deployment-and-security.md).

---

## Roadmap

| Phase / Milestone | Scope | Status |
| --- | --- | --- |
| Milestones 0–3 | Baseline contracts, auth, API keys, quotas, VM state machine (`MockRuntime`) | Completed |
| Milestones 4–6 | Real Firecracker KVM Host Agent, `AF_VSOCK` guest execution, scheduler, reconciler | Completed |
| Milestones 7–8 | React dashboard, WebSockets, prewarmed pool, 100-sample KVM benchmarks, deploy stack | Completed |
| Security Hardening | WireGuard + mTLS, per-host revocable DB creds, HMAC replay protection ([ADR-0001](docs/adr/0001-secure-control-plane-host-agent-channel.md)) | Completed |
| **v1.0.0 Release** | Live hybrid deployment (`https://lightningvm.duckdns.org`), E2E/failure/security verification, `100`-sample hybrid benchmarks, docs & demo prep | Completed |
