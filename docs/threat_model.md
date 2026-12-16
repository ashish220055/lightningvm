# LightningVM — Threat Model & Security Runbook

> Scope: Control Plane (`backend/`, `frontend/`, PostgreSQL, Redis), Compute Plane (`host-agent/`, Firecracker/KVM, `guest-agent/`), and Deployment Boundary.

---

## 1. Trust Boundaries

| Boundary | Exposed To | Auth / Isolation Control |
| --- | --- | --- |
| Public Internet -> Reverse Proxy (`Caddy`) | External browsers & API clients | TLS 1.2/1.3 termination, security headers, strict routing (`/api/*`, `/health/*`, SPA assets; blocks `/internal/*`, `/metrics*`, and private ports) |
| Browser / Client -> Control Plane API (`/api/v1/*`) | Authenticated users & CI keys | Bearer JWT (`PyJWT` HS256, 15m TTL + Redis `jti` blocklist) or `lvm_...` API key (HMAC-SHA256 with `API_KEY_PEPPER`), Redis fixed-window rate limits, server-side ownership checks |
| Control Plane <-> Compute Plane (`/internal/hosts/*` and `HostAgent`) | Private WireGuard tunnel (`wg0`) only | HTTPS + mTLS (`CERT_REQUIRED`, CA + client/server leaf certs), scoped `bootstrap` -> per-host revocable `agent` credentials (`host_agent_credentials`, bound to `host_id` & `agent_identity`), HMAC-SHA256 request signing (`METHOD + PATH + TIMESTAMP + NONCE + SHA256(BODY)`) with `±60s` clock-skew check & atomic Redis `SET NX` replay protection (fail-closed `503`), `X-Request-ID`, SQLite WAL execution deduplication |
| Host Agent -> Firecracker VMM | Compute host local OS | Per-VM isolated workspace, immutable kernel/rootfs paths from server allowlist, Firecracker API Unix socket inside `0700` dir / `0600` socket, no guest outbound networking by default |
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
  - `Settings.validate_production_secrets` prevents starting `ENVIRONMENT=production` with placeholder/weak `JWT_SECRET_KEY`, `API_KEY_PEPPER`, `HOST_ADMIN_TOKEN`, `HOST_AGENT_HMAC_SECRET`, non-HTTPS `HOST_AGENT_URL`, or missing mTLS certificate files (`HOST_AGENT_TLS_CA_FILE`, `HOST_AGENT_TLS_CERT_FILE`, `HOST_AGENT_TLS_KEY_FILE`). Likewise `HostAgentSettings` enforces HTTPS, `require_mtls=True`, distinct bearer vs HMAC keys, and Redis replay protection in production.
  - Per-host credentials (`host_agent_credentials`) are stored only as HMAC-SHA256 hashes with salt (`API_KEY_PEPPER`), separate one-time bootstrap tokens (`lvm_boot_...`) from runtime `agent` credentials (`lvm_agent_...`), and bind strictly to `host_id` and `agent_identity` so a compromised host cannot impersonate another host.
  - Structured JSON logger (`app/core/logging.py`) redacts `Authorization`, tokens, API keys, and DSN credentials (`postgresql://...`, `redis://...`).

### 2.2 Tampering & Privilege Escalation
- **Threat:** User B modifies/deletes/executes inside User A's VM, injects host filesystem paths via profile/image fields, or replays/tampers with Control Plane -> Host Agent management requests.
- **Mitigations:**
  - `assert_resource_owner` enforces `resource.user_id == current_user.id` across VM detail, events, deletion, execution submit/list/get/cancel, and API key revocation. Denied cross-user accesses emit append-only `audit_logs` records (`vm.access_denied`, `api_key.access_denied`).
  - Profiles (`small`, `medium`) and images (`python-slim-v1`) resolve strictly against enabled database allowlist records (`vm_profiles`, `vm_images`). Arbitrary paths (`../../etc/passwd`) return `400`/`404` before any scheduler or host call.
  - `/internal/hosts/credentials/*` requires operator `HOST_ADMIN_TOKEN`; `/internal/hosts/*` agent endpoints require per-host `lvm_agent_...` credentials (or explicit bootstrap exchange on `/register`), rejecting user JWTs and `lvm_...` user API keys. Reverse proxy rules (`Caddyfile`) return `404` for `/internal/*` and `/metrics*`.
  - Control Plane -> Host Agent calls carry `X-Request-Timestamp`, `X-Request-Nonce`, `X-Request-Signature` (`HMAC-SHA256` over `METHOD + PATH + TIMESTAMP + NONCE + SHA256(BODY)`), and `X-Request-ID`. Host Agent enforces `±60s` clock skew and atomic Redis `SET NX` nonce consumption, failing closed with `503 REPLAY_PROTECTION_UNAVAILABLE` if Redis cannot be reached.
  - Both Control Plane (`executions.(vm_id, idempotency_key)`) and Host Agent (`DurableExecutionStore` SQLite WAL) guarantee duplicate or retried execution calls never execute a command twice and survive crashes cleanly.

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

1. **Suspected Token, API Key, or Host Credential Compromise:**
   - User API key: revoke via `DELETE /api/v1/api-keys/{id}` (or DB `revoked_at = now()`).
   - Compromised Host Agent credential: revoke immediately via `python scripts/manage_host_credentials.py revoke --host-id <uuid> --credential-id <cred_uuid>` (or `DELETE /internal/hosts/{host_id}/credentials/{credential_id}`), remove the host from active scheduling (`POST /internal/hosts/{id}/status` with `status=offline`), issue a fresh one-time bootstrap token (`python scripts/manage_host_credentials.py bootstrap --agent-identity <agent_identity>`), rotate the leaf mTLS cert + re-sign from CA (or rotate CA if leaf/CA compromised), and drain/audit running VMs on that host.
   - HMAC / JWT compromise: rotate `HOST_AGENT_HMAC_SECRET` / `JWT_SECRET_KEY` and restart Control Plane + Host Agents in lockstep.
2. **Stuck or Rogue MicroVM:**
   - Terminate via `DELETE /api/v1/vms/{id}`; if host is unreachable, mark host `draining` or `offline` via `POST /internal/hosts/{id}/status` and verify host process cleanup via `ps aux | grep firecracker` on the compute node.
3. **Production Deployment Verification:**
   - Confirm `/internal/*`, PostgreSQL `5432`, Redis `6379`, and Host Agent `8090` are NOT exposed on public network interfaces (`ss -tulpn` / external port scan).
   - Confirm `/health/ready` returns `200` without leaking DSNs and simulated `MockRuntimeAdapter` is disabled (`VM_RUNTIME=firecracker`).

---

## 4. Verified Controls & Outstanding Limitations (v1.0 Security Audit Summary)

### Verified Controls (Tested on Deployed Infrastructure & Automated Suites)
- **Edge & Port Isolation:** Verified externally that ports `3000`, `5432`, `6379`, `8000`, `8090`, `8443`, and `9090` are closed on `16.179.219.20`; Caddy returns `404` on `/internal/*` and `/metrics*`.
- **WireGuard + Mutual TLS (`CERT_REQUIRED`):** Verified over `wg0` (`10.80.0.1` ↔ `10.80.0.2:8090`) that requests without a client certificate fail TLS handshake (`000`), while valid mTLS without valid auth or HMAC signature returns `401`. Live `:8443` listener uses `strict_sni_host` (`control-plane.internal`) + client cert verification.
- **Per-Host Credentials & Replay Protection:** `host_agent_credentials` enforces one-time bootstrap exchange, HMAC-hashed storage, `host_id` / `agent_identity` binding (`host.impersonation_denied`), HMAC-SHA256 signing, `±60s` timestamp drift, and fail-closed Redis `SET NX` nonce tracking (`NONCE_REPLAYED`).
- **Idempotency & Authorization:** Verified duplicate `Idempotency-Key` deduplication and `409 IDEMPOTENCY_CONFLICT`, `401` on invalid/revoked API keys, and cross-user `403` denial with persisted `vm.access_denied` / `execution.access_denied` audit records.
- **Guest Isolation & Socket Hygiene:** Live Firecracker `v1.18.0` guest execution verified `0` host secret env vars (`ENV_SECRETS []`), no `/etc/lightningvm` mount (`False`), `1` vCPU, `~236 MiB` visible RAM, blocked outbound & host networking (`OSError` on `1.1.1.1:80` and `10.80.0.1:8443`), timeout enforcement (`timed_out`), bounded command (`413`) and stdout truncation (`65536` bytes). Host directories `/var/lib/lightningvm/workspaces` and `/etc/wireguard` verified `0700`; per-VM workspaces enforce `0o700`.
- **Logs & Auditing:** `0` leaked secret values found across EC2 `docker compose logs` and WSL2 `journalctl -u lightningvm-host-agent`; append-only `audit_logs` active in PostgreSQL.

### Unverified Controls, Limitations & Outstanding Risks
1. **No Firecracker `jailer` / Per-VM Cgroup Slices:** Host Agent launches `/usr/local/bin/firecracker` under restricted service user `lightningvm-agent` with `0700` per-VM workspaces, **not** inside Firecracker's `jailer` chroot + seccomp + per-VM cgroup hierarchy. A hypervisor escape would gain access as `lightningvm-agent` across co-resident VMs on the same compute host.
2. **No Dedicated Per-VM Network Namespaces / TAP Egress Firewalling:** Guest VMs simply have **no** TAP network interface configured (`AF_VSOCK`-only), which provides strong default network isolation without firewall drift, but future outbound-enabled profiles would require explicit TAP/netns/iptables isolation.
3. **WSL2 KVM Compute Node:** The live demo compute node runs on WSL2 Ubuntu 24.04 (`6.18.33.2-microsoft-standard-WSL2`) rather than bare-metal Ubuntu Server 24.04; nested/WSL virtualization behavior differs from dedicated hardware servers.
4. **No Independent Penetration Test:** LightningVM has been verified by self-authored automated tests and live probes, not an independent third-party security audit.
5. **Single-Region / Single-EBS Backups:** PostgreSQL backups live on the EC2 control-plane disk (`/var/backups/lightningvm`), so EBS volume loss would destroy backup copies without off-host replication.
