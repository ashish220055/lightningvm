# LightningVM — Threat Model & Security Runbook

> Scope: Control Plane (`backend/`, `frontend/`, PostgreSQL, Redis), Compute Plane (`host-agent/`, Firecracker/KVM, `guest-agent/`), and Deployment Boundary.

---

## 1. Trust Boundaries

| Boundary | Exposed To | Auth / Isolation Control |
| --- | --- | --- |
| Public Internet -> Reverse Proxy (`Caddy`) | External browsers & API clients | TLS 1.2/1.3 termination, security headers, strict routing (`/api/*`, `/health/*`, SPA assets; blocks `/internal/*` and private ports) |
| Browser / Client -> Control Plane API (`/api/v1/*`) | Authenticated users & CI keys | Bearer JWT (`PyJWT` HS256, 15m TTL + Redis `jti` blocklist) or `lvm_...` API key (HMAC-SHA256 with `API_KEY_PEPPER`), Redis fixed-window rate limits, server-side ownership checks |
| Control Plane -> Compute Plane (`/internal/hosts/*` and `HostAgent`) | Private VPC / WireGuard tunnel only | Shared bearer token (`HOST_AGENT_SHARED_TOKEN`), HMAC/token comparison separated from user JWT/API keys, non-public bind (`127.0.0.1` / private interface) |
| Host Agent -> Firecracker VMM | Compute host local OS | Per-VM isolated workspace, immutable kernel/rootfs paths from server allowlist, Firecracker API Unix socket `0600`, no guest outbound networking by default |
| Host Agent <-> Guest Agent (`AF_VSOCK` port `5050`) | Point-to-point virtio-vsock | Framed JSON lines, strict byte caps (`MAX_REQUEST_BYTES`, `MAX_OUTPUT_BYTES`), process-group isolation (`start_new_session=True`), sanitized `PATH`/`HOME`/`LANG` env, `SIGKILL` timeout |

---

## 2. STRIDE Threat Analysis & Mitigations

### 2.1 Spoofing & Credential Theft
- **Threat:** Brute-force login, stolen JWT replay after logout, or leaked API keys from DB/logs.
- **Mitigations:**
  - Passwords hashed with Argon2id (`argon2-cffi`); raw passwords never stored or logged.
  - Access JWTs are short-lived (default 15 minutes) and include unique `jti`; logout blacklists access `jti` in Redis until expiry and deletes the active refresh session.
  - Refresh tokens rotate atomically in Redis so replay invalidates stale sessions.
  - API keys (`lvm_...`) are shown once on creation, hashed with HMAC-SHA256 + `API_KEY_PEPPER`, and identified in logs/UI only by prefix (`lvm_xxxxxxxx`).
  - `Settings.validate_production_secrets` prevents starting `ENVIRONMENT=production` with placeholder or weak `JWT_SECRET_KEY`, `API_KEY_PEPPER`, or `HOST_AGENT_SHARED_TOKEN`.
  - Structured JSON logger (`app/core/logging.py`) redacts `Authorization`, tokens, API keys, and DSN credentials (`postgresql://...`, `redis://...`).

### 2.2 Tampering & Privilege Escalation
- **Threat:** User B modifies/deletes/executes inside User A's VM, or injects host filesystem paths via profile/image fields.
- **Mitigations:**
  - `assert_resource_owner` enforces `resource.user_id == current_user.id` across VM detail, events, deletion, execution submit/list/get/cancel, and API key revocation. Denied cross-user accesses emit append-only `audit_logs` records (`vm.access_denied`, `api_key.access_denied`).
  - Profiles (`small`, `medium`) and images (`python-slim-v1`) resolve strictly against enabled database allowlist records (`vm_profiles`, `vm_images`). Arbitrary paths (`../../etc/passwd`) return `400`/`404` before any scheduler or host call.
  - `/internal/hosts/*` endpoints reject user JWTs and `lvm_...` API keys (`HOST_AGENT_SHARED_TOKEN` required), and reverse proxy rules block external `/internal/*` access.

### 2.3 Denial of Service & Resource Exhaustion
- **Threat:** Exhausting host CPU/RAM/disk via unbounded VMs, infinite commands, fork bombs, or giant stdout floods.
- **Mitigations:**
  - Redis rate limits on auth and business endpoints (`429 RATE_LIMIT_EXCEEDED`).
  - Concurrent VM quota (`max_concurrent_vms`) and TTL bounds (`min_vm_ttl_seconds`..`max_vm_ttl_seconds`) checked inside quota service before queuing.
  - Atomic PostgreSQL `SELECT ... FOR UPDATE` capacity reservations (`hosts.reserved_vcpu`, `hosts.reserved_memory_mb`) + `FOR UPDATE SKIP LOCKED` prewarmed pool checkout prevent overcommit under concurrency.
  - Guest execution bounds: max command size (`MAX_EXECUTION_COMMAND_BYTES`, 413), per-profile max timeout (`max_execution_seconds`, 422), bounded stdout/stderr ring buffers (`MAX_EXECUTION_OUTPUT_BYTES`), new process group cleanup (`os.killpg` `SIGKILL` on timeout/cancel).
  - Periodic TTL expiry (`expire_due_vms_once`) and cluster reconciliation (`reconcile_cluster_once`) clean leaked VMs and capacity reservations.

### 2.4 Compute Plane Breakout / Side Channels
- **Threat:** Malicious workload escapes guest VM or abuses host network.
- **Mitigations:**
  - Dedicated Firecracker hardware virtualization boundary over `/dev/kvm`; guest rootfs contains minimal Alpine + Python runtime without Docker socket or host mounts.
  - Guest VMs launch without TAP/internet networking by default; guest-to-host communication occurs exclusively over bounded `AF_VSOCK`.
  - Host Agent should run on a dedicated KVM compute host unreachable directly from public internet users, behind WireGuard/private subnet + firewall rules.
  - Host Agent should run with Firecracker jailer / dedicated non-root UID + cgroups (`cpu`, `memory`, `pids`) in multi-tenant production beyond single-host demo testing.

---

## 3. Incident Response & Operational Security Checklist

1. **Suspected Token / API Key Compromise:**
   - Revoke affected API key via `DELETE /api/v1/api-keys/{id}` (or DB `revoked_at = now()`).
   - Rotate `JWT_SECRET_KEY` / `HOST_AGENT_SHARED_TOKEN` and restart Control Plane + Host Agent to invalidate all sessions.
2. **Stuck or Rogue MicroVM:**
   - Terminate via `DELETE /api/v1/vms/{id}`; if host is unreachable, mark host `draining` or `offline` via `POST /internal/hosts/{id}/status` and verify host process cleanup via `ps aux | grep firecracker` on the compute node.
3. **Production Deployment Verification:**
   - Confirm `/internal/*`, PostgreSQL `5432`, Redis `6379`, and Host Agent `8090` are NOT exposed on public network interfaces (`ss -tulpn` / external port scan).
   - Confirm `/health/ready` returns `200` without leaking DSNs and simulated `MockRuntimeAdapter` is disabled (`VM_RUNTIME=firecracker`).
