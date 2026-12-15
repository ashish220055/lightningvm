# LightningVM — API Documentation

> **Status:** Milestone 8 (Complete stack: FastAPI Control Plane + Prewarmed Pool, React Dashboard, WebSockets, Firecracker KVM Host Agent + `AF_VSOCK` Guest Agent, Security Hardening, Prometheus/Grafana Observability, Real KVM & Pool Benchmarks, and Production Deployment Stack).
> Normative API contract: [`implementation_plan.md` §3](../implementation_plan.md#3-api-contract) and [`docs/host_agent_protocol.md`](host_agent_protocol.md).

---

## Routing Convention

- **Root-level infrastructure endpoints (unauthenticated):**
  - `GET /health/live`
  - `GET /health/ready`
  - `GET /metrics`
  These routes are intentionally outside `/api/v1/` and do not require JWT or API key authentication so orchestration probes and Prometheus can scrape them. They never expose credentials, connection strings, internal infrastructure details, or secrets.
- **Versioned business API (`/api/v1/`):**
  - All application and business endpoints (authentication, users, API keys, VM profiles, VM images, VM lifecycle, executions, and `/api/v1/dashboard/summary`) are served under `/api/v1/`.

---

## Standard Error Envelope

All error responses from the Control Plane use a consistent JSON envelope:

```json
{
  "error": {
    "code": "ERROR_CODE",
    "message": "Human-readable error description",
    "request_id": "uuid"
  }
}
```

Every HTTP response also includes an `X-Request-ID` header for log and error correlation.

---

## Milestone 1 Endpoints

### `GET /health/live`

Verifies that the FastAPI process is alive without calling PostgreSQL, Redis, or any external dependency.

- **Auth:** None
- **Responses:**
  - `200 OK`
    ```json
    {
      "status": "alive"
    }
    ```

### `GET /health/ready`

Verifies connectivity to required Control Plane dependencies (**PostgreSQL** and **Redis**).

- **Auth:** None
- **Responses:**
  - `200 OK` when both PostgreSQL and Redis respond within the readiness check timeout:
    ```json
    {
      "status": "ready",
      "checks": {
        "database": "ok",
        "redis": "ok"
      }
    }
    ```
  - `503 Service Unavailable` when one or both dependencies are unavailable (returning high-level status only, never credentials or exception tracebacks):
    ```json
    {
      "status": "not_ready",
      "checks": {
        "database": "ok",
        "redis": "unavailable"
      }
    }
    ```

### `GET /metrics`

Exposes Prometheus-compatible metrics in OpenMetrics / Prometheus text exposition format (`text/plain; version=0.0.4; charset=utf-8`).

- **Auth:** None
- **Security:** No user emails, API keys, JWTs, or database credentials appear in metric names or labels.

---

## Milestone 2 Endpoints (`/api/v1/`)

### Authentication
- `POST /api/v1/auth/register` (`201 Created`): Create user account (lowercase email, Argon2id password hash). Rate-limited.
- `POST /api/v1/auth/login` (`200 OK`): Authenticate email/password and return short-lived JWT `access_token` + `refresh_token`. Rate-limited.
- `POST /api/v1/auth/refresh` (`200 OK`): Atomically rotate a refresh token session in Redis and return a fresh token pair. Rate-limited.
- `POST /api/v1/auth/logout` (`204 No Content`): Requires JWT access token (`Authorization: Bearer <JWT>`). Revokes the active access token `jti` (and optional `refresh_token` in body).

### Users & Quotas
- `GET /api/v1/users/me` (`200 OK`): Accepts Bearer JWT or Bearer API key (`lvm_...`). Returns user profile and active VM/TTL/execution `quotas`.

### API Keys
- `GET /api/v1/api-keys` (`200 OK`): Lists metadata (`id`, `name`, `key_prefix`, `last_used_at`, `expires_at`, `revoked_at`, `created_at`) for the caller's keys only.
- `POST /api/v1/api-keys` (`201 Created`): Creates a hashed API key (HMAC-SHA256 with server pepper) and returns the raw `api_key` **once**.
- `DELETE /api/v1/api-keys/{key_id}` (`204 No Content`): Enforces ownership and revokes the key.

---

---

## Milestone 3 Endpoints (`/api/v1/`)

All endpoints below accept `Authorization: Bearer <JWT_or_API_KEY>` and clearly mark simulated runtime responses (`runtime_mode: "mock"`, `is_simulated: true`) when `VM_RUNTIME=mock`.

### Profiles & Images
- `GET /api/v1/vm-profiles` (`200 OK`): Lists enabled server-managed profiles (`small`, `medium`).
- `GET /api/v1/vm-images` (`200 OK`): Lists enabled immutable guest images (`python-slim-v1`).

### VM Lifecycle
- `POST /api/v1/vms` (`202 Accepted`): Requires `Idempotency-Key` header. Validates profile/image allowlists, enforces concurrent VM & TTL quotas, replays matching idempotent requests, rejects mismatched payloads with `409 IDEMPOTENCY_CONFLICT`, claims a ready prewarmed VM atomically (`SELECT ... FOR UPDATE SKIP LOCKED`) when `ENABLE_PREWARMED_POOL=true` (returning `ready` immediately), or falls back to persisting `queued` state + `vm_events` and starting async cold provisioning (`status_url: "/api/v1/vms/{id}"`).
- `GET /api/v1/vms` (`200 OK`): Lists caller's VMs using cursor pagination (`limit`, `cursor` → `items`, `next_cursor`).
- `GET /api/v1/vms/{vm_id}` (`200 OK`): Enforces ownership (`403 FORBIDDEN` across users) and returns current VM status, timestamps, and runtime mode.
- `DELETE /api/v1/vms/{vm_id}` (`202 Accepted`): Enforces ownership, transitions `ready → stopping → stopped` asynchronously (idempotent when `stopping`/`stopped`; cleans up `failed`/`expired → stopped`).
- `GET /api/v1/vms/{vm_id}/events` (`200 OK`): Enforces ownership and returns chronological lifecycle events.

---

## Milestone 4 & 6 Private Internal Endpoints (`/internal/hosts/*`)

Private endpoints protected by `Authorization: Bearer <HOST_AGENT_SHARED_TOKEN>` (public user JWTs and `lvm_...` API keys are rejected). See [`docs/host_agent_protocol.md`](host_agent_protocol.md) for schemas:
- `POST /internal/hosts/register`
- `POST /internal/hosts/{host_id}/heartbeat`
- `POST /internal/hosts/{host_id}/reconcile`
- `GET /internal/hosts`
- `POST /internal/hosts/{host_id}/status`

---

## Milestone 5 Endpoints (`/api/v1/`)

### Bounded Guest Executions
- `POST /api/v1/vms/{vm_id}/executions` (`202 Accepted`): Enforces VM ownership, requires `vm.status == "ready"` (`409 VM_NOT_READY`), validates command byte size (`413 COMMAND_TOO_LARGE`) and profile max execution timeout (`422 INVALID_EXECUTION_TIMEOUT`), queues execution, and runs asynchronously via the active runtime adapter.
- `GET /api/v1/vms/{vm_id}/executions` (`200 OK`): Enforces VM ownership and returns recent executions on that VM ordered newest-first.
- `GET /api/v1/executions/{execution_id}` (`200 OK`): Enforces ownership (`403 FORBIDDEN` across users) and returns `status` (`queued | running | succeeded | failed | timed_out | cancelled`), `exit_code`, bounded `stdout`/`stderr`, `duration_ms`, timestamps, and `runtime_mode` / `is_simulated`.
- `POST /api/v1/executions/{execution_id}/cancel` (`202 Accepted`): Enforces ownership and requests process-group cancellation on queued/running executions.

---

## Milestone 6 & 7 Endpoints (`/api/v1/`)

### Dashboard Summary
- `GET /api/v1/dashboard/summary` (`200 OK`): Returns the caller's aggregate VM counts (`active_vm_count`, `total_vm_count`), execution counts, provisioning latency `p50` / `p95` (ms) + sample count, `runtime_mode` / `is_simulated`, and compute host availability (`compute_hosts_online`, `compute_hosts_total`).

### Live VM Lifecycle WebSocket
- `WS /api/v1/ws/vms?token=<access_token>`: Authenticates a non-revoked user access JWT (`4001`/`1008` policy close when missing/invalid/revoked), subscribes to Redis pub/sub channel `lightningvm:vm_events:{user_id}`, emits `{"type": "connected", "user_id": "..."}` and sanitized `{"type": "vm.status_changed", "vm_id": "...", "status": "...", "from_status": "...", "event_type": "...", "runtime_mode": "...", "is_simulated": bool, "timestamp": "..."}` frames, and responds to `"ping"` with `{"type": "pong"}`. Clients fall back to HTTP polling when disconnected.
