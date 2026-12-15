# LightningVM — Public Deployment & Security Operations Runbook

> Covers splitting the public **Control Plane** and private **Compute Plane** (Ubuntu 24.04 KVM host), TLS/Caddy ingress, Prometheus/Grafana observability, PostgreSQL backups, restricted demo quotas, and external acceptance verification.

---

## 1. Deployment Topology

1. **Public Control Plane Node** (`infra/deploy/docker-compose.prod.yml`):
   - Runs `caddy` (TLS reverse proxy on ports `80`/`443`), `frontend` (Nginx static SPA), `backend` (FastAPI Control Plane, `ENVIRONMENT=production`), `postgres` (PostgreSQL 16), `redis` (Redis 7), `prometheus`, and `grafana`.
   - Caddy routes `/api/*` and `/health/*` to `backend:8000`, routes `/*` to `frontend:80`, and explicitly returns `404` on `/internal/*` so Host Agent / internal routes are unreachable from the public internet.
2. **Private KVM Compute Node** (dedicated Ubuntu 24.04 host with hardware `/dev/kvm`):
   - Follows [`ubuntu-kvm-host-setup.md`](ubuntu-kvm-host-setup.md) to verify `/dev/kvm` and `/dev/vhost-vsock`, install pinned Firecracker `v1.18.0`, build immutable `python-slim-v1` kernel/rootfs artifacts, and run `systemd/lightningvm-host-agent.service`.
   - Connects to the Control Plane strictly over a private **WireGuard** tunnel (`wg0`, e.g., Control Plane `10.8.0.1/24` <-> Compute Node `10.8.0.2/24`). Both directions enforce **HTTPS + mTLS (`CERT_REQUIRED`)**, **per-host DB-backed credentials**, and **HMAC-SHA256 + Redis replay protection**.

---

## 2. WireGuard, mTLS Certificates & Per-Host Credential Provisioning

1. **Private WireGuard Overlay (`wg0`):**
   - Configure `wg0` (`ListenPort = 51820` UDP) between Control Plane (`10.8.0.1/24`) and Compute Plane (`10.8.0.2/24`, allowing `AllowedIPs = 10.8.0.1/32` on compute node and `10.8.0.2/32` on control plane).
   - Set `LIGHTNINGVM_AGENT_BIND_HOST=10.8.0.2` (never `0.0.0.0` on a public NIC) and bind UFW:
     - `ufw allow in on wg0 to 10.8.0.2 port 8090 proto tcp` (Compute Node: Host Agent mTLS API only reachable from WireGuard peer).
     - Deny public access to `8090`, `5432`, `6379`, `9090`, and `3000`. Firecracker API sockets remain restricted under `0700` per-VM workspace dirs (`0600`).
2. **Mutual TLS Certificate Issuance (`/etc/lightningvm/tls/`):**
   - Generate an offline/operator private CA (`ca.key` `0400`, `ca.crt` `0644`), then sign distinct short-lived leaf certificates with SANs (`IP:10.8.0.1`, `DNS:control-plane.internal` for Control Plane; `IP:10.8.0.2`, `DNS:kvm-node-01.internal` for Host Agent):
     - Control Plane (`infra/deploy/tls/`, mounted `:ro` to `/etc/lightningvm/tls`): `ca.crt`, `control-plane.crt` (`0644`), `control-plane.key` (`0600`).
     - Compute Node (`/etc/lightningvm/tls/`, owned `root:lightningvm-agent`): `ca.crt` (`0640`), `host-agent.crt` (`0640`), `host-agent.key` (`0440` or `0400` owned by `lightningvm-agent`).
   - Rotate leaf certs before expiry by distributing new leaf certs signed by the same CA (zero downtime), or distribute a concatenated dual-CA bundle during CA rotation before dropping the old CA.
3. **Per-Host Agent Credential Lifecycle (Bootstrap -> Agent Exchange):**
   - Operator runs on Control Plane:
     ```bash
     python backend/scripts/manage_host_credentials.py bootstrap \
       --agent-identity host-agent-kvm-node-01 --expires-in-minutes 60
     ```
   - Put the returned one-time `lvm_boot_...` token in Compute Node `/etc/lightningvm/host-agent.env` (`0600`, `lightningvm-agent:lightningvm-agent`) as `LIGHTNINGVM_AGENT_CONTROL_PLANE_TOKEN`.
   - On startup, Host Agent posts `/internal/hosts/register` with its bootstrap token and exchanges it once for a scoped `lvm_agent_...` credential bound to `host_id` + `agent_identity` (persisted `0600` to `credential_state_file`, and old bootstrap token marked consumed/revoked).
   - Rotate or immediately revoke a compromised host credential:
     ```bash
     python backend/scripts/manage_host_credentials.py rotate --host-id <uuid>
     python backend/scripts/manage_host_credentials.py revoke --host-id <uuid> --credential-id <cred_uuid>
     ```

---

## 3. Pre-Flight Checklist

1. **Generate high-entropy secrets** (never reuse `.env.example` dev placeholders; `ENVIRONMENT=production` enforces secret validation at startup):
   - `POSTGRES_PASSWORD` (32+ chars)
   - `JWT_SECRET_KEY` (64 hex chars: `openssl rand -hex 32`)
   - `API_KEY_PEPPER` (32+ chars: `openssl rand -hex 24`)
   - `HOST_ADMIN_TOKEN` (32+ chars: `openssl rand -hex 24`)
   - `HOST_AGENT_HMAC_SECRET` (64 hex chars: `openssl rand -hex 32`, separate from bearer credentials)
   - `HOST_AGENT_SHARED_TOKEN` (distinct fallback token if configured)
   - `GRAFANA_ADMIN_PASSWORD`
2. **Firewall & Network Segmentation:**
   - Control Plane public firewall allows ONLY `80/tcp`, `443/tcp`, `51820/udp` (WireGuard), and restricted SSH. Keep `5432` (PostgreSQL), `6379` (Redis), `9090` (Prometheus), `3000` (Grafana), `/metrics*`, and `/internal/*` closed to the public internet.
   - Compute Plane firewall allows `8090/tcp` ONLY on `wg0` from `10.8.0.1` (`10.8.0.2:8090`). Allow `6379/tcp` ONLY on `wg0` if Host Agent validates nonces against Control Plane Redis over the encrypted WireGuard tunnel (or run a private Redis instance bound to `wg0`).
3. **Strict Public Demo Quotas:**
   - Set low defaults in `.env` on production:
     - `DEFAULT_USER_MAX_CONCURRENT_VMS=2`
     - `MAX_VM_TTL_SECONDS=600`
     - `ENABLE_PREWARMED_POOL=true`, `PREWARMED_POOL_SIZE=2`
   - Bootstrap a bounded demo user via `python backend/scripts/bootstrap_demo_user.py --email demo@<domain> --password <strong-password>`.
4. **TLS, Backups & Monitoring:**
   - Set `LIGHTNINGVM_DOMAIN`, `ACME_EMAIL`, `HOST_AGENT_URL=https://10.8.0.2:8090`, and TLS cert mounts (`./tls:/etc/lightningvm/tls:ro`) before starting `infra/deploy/docker-compose.prod.yml`; Caddy provisions Let's Encrypt TLS certificates automatically.
   - Schedule `infra/deploy/backup-postgres.sh` via cron (e.g., hourly/daily `pg_dump | gzip` with 14-day retention).
   - Enable Prometheus alerts ([`alerts.yml`](../../infra/prometheus/alerts.yml)) for control-plane downtime, p95 provisioning latency, execution error bursts, and depleted prewarmed pool.

---

## 3. Deployment Commands (Public Control Plane)

```bash
cd infra/deploy
# Export or place validated production environment variables in .env
docker compose -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.prod.yml ps
```

Verify from an external client:
1. `https://<domain>/health/live` -> `200 {"status": "alive"}`
2. `https://<domain>/health/ready` -> `200 {"status": "ready", "checks": {"database": "ok", "redis": "ok"}}`
3. `https://<domain>/internal/hosts` -> `404` (blocked at Caddy edge)
4. Open `https://<domain>` in a clean browser -> register/login -> verify the simulated-runtime warning banner is NOT shown when `VM_RUNTIME=firecracker` -> launch microVM -> run command -> inspect output -> stop VM.

---

## 4. Production Recovery & Operations Procedures

### Control Plane (EC2) Reboot & Docker Compose Recovery
- Verify systemd brought WireGuard and Docker online:
  ```bash
  sudo systemctl status wg-quick@wg0 docker --no-pager
  cd /opt/lightningvm/infra/deploy && sudo docker compose -f docker-compose.prod.yml ps
  curl -fsS https://lightningvm.duckdns.org/health/ready
  ```
- Recreate or recover unhealthy containers without losing persistent Postgres/Redis/Caddy volumes:
  ```bash
  cd /opt/lightningvm/infra/deploy && sudo docker compose -f docker-compose.prod.yml up -d
  ```

### WireGuard Tunnel & Compute Node Recovery
- **On Control Plane (EC2):** `sudo wg show` (verify peer handshake and `10.80.0.2/32`) and `sudo systemctl restart wg-quick@wg0` if needed.
- **On Local Compute Node (WSL2 Ubuntu):**
  ```bash
  sudo systemctl restart wg-quick@wg0
  ping -c 3 10.80.0.1
  ```

### Host Agent Service Recovery
- Restart the systemd-managed compute agent cleanly (it adopts still-running Firecracker PIDs under `/var/lib/lightningvm/workspaces` via `reconcile_on_startup` and re-syncs with EC2 `/internal/hosts/{id}/reconcile`):
  ```bash
  sudo systemctl restart lightningvm-host-agent
  sudo systemctl status lightningvm-host-agent --no-pager
  ```

### PostgreSQL Backup & Restore Procedure
- Daily automated backup runs at `02:30 UTC` via `/etc/cron.d/lightningvm-backup` running `infra/deploy/backup-postgres.sh` (output written with `0600` permissions in `/var/backups/lightningvm`, 14-day retention).
- **Non-destructive restore verification (safe for live prod):**
  ```bash
  sudo /opt/lightningvm/infra/deploy/restore-postgres.sh /var/backups/lightningvm/<dump>.sql.gz --target-db lightningvm_restore_test
  ```
- **Disaster restore into production DB** (stop `backend` first so schema locks don't collide):
  ```bash
  cd /opt/lightningvm/infra/deploy
  sudo docker compose -f docker-compose.prod.yml stop backend
  sudo ./restore-postgres.sh /var/backups/lightningvm/<dump>.sql.gz --confirm-prod-restore
  sudo docker compose -f docker-compose.prod.yml start backend
  ```

### Stuck VM & Orphaned Workspace Cleanup
- Background reconciler + expiry workers automatically sweep expired `ready` VMs (`expires_at <= now`) and orphaned/timed-out VMs every `15s`/`30s`.
- If a VM remains stuck after an unplanned host crash:
  1. Ensure Host Agent restarted (`sudo systemctl restart lightningvm-host-agent`), which prunes dead PIDs on startup.
  2. Wait 30–60s for Control Plane `reconcile_cluster_once` to transition orphaned rows and repair `hosts.reserved_vcpu` / `reserved_memory_mb`.
  3. Inspect leftover Firecracker processes/workspaces on the compute host (`pgrep -a firecracker`, `sudo ls -la /var/lib/lightningvm/workspaces`).

### Log Rotation & Secret Hygiene
- EC2 Docker daemon rotates container logs (`max-size: 20m`, `max-file: 5` via `/etc/docker/daemon.json`), and `/etc/logrotate.d/lightningvm` rotates `/var/log/lightningvm*.log`.
- Structured JSON logging in `backend/app/core/logging.py` recursively masks `password`, `secret`, `token`, `api_key`, `pepper`, `authorization`, `credential`, and `private_key` fields as `[REDACTED]`.

---

## 5. Deployment Reference

The live hybrid production deployment runs the Control Plane on AWS EC2 `t4g.small` (`lightningvm.duckdns.org`, `16.179.219.20`) and the KVM/Firecracker Compute Plane on a privately connected local WSL2 Ubuntu 24.04 machine over WireGuard (`10.80.0.1` <-> `10.80.0.2`).

---

## 6. Troubleshooting Guide

1. **`503 NO_CAPACITY_AVAILABLE` when launching a VM (`Compute: Offline` banner shown):**
   - Expected fail-closed behavior whenever the private KVM machine is asleep, offline, or disconnected from WireGuard (mock fallback is never used silently in `VM_RUNTIME=firecracker`).
   - Verify `sudo systemctl status wg-quick@wg0 lightningvm-host-agent` on the WSL2 compute node and `ping -c 3 10.80.0.1`.
2. **Caddy returns `421` on internal mTLS `:8443` (`strict_sni_host`):**
   - Caddy requires a matching TLS SNI hostname (`control-plane.internal`), not a raw IP literal `10.80.0.1`. Ensure `/etc/hosts` on the compute node maps `10.80.0.1 control-plane.internal` and `LIGHTNINGVM_AGENT_CONTROL_PLANE_URL=https://control-plane.internal:8443`.
3. **Firewall rules appear ignored for Docker-published ports (`8443`):**
   - Docker DNAT routes published bridge ports through `FORWARD` / `DOCKER-USER` rather than host `INPUT`. Inspect or temporarily isolate WireGuard Docker traffic with `iptables -L DOCKER-USER -v`.
4. **`Guest agent unavailable (ValueError)` on large stdout (`>64 KiB`):**
   - Caused by `asyncio.open_unix_connection` defaulting `StreamReader.limit` to `65536`. Fixed in `59c7b5a` (`limit=1024 * 1024`); ensure `/opt/lightningvm/host-agent/app/firecracker.py` matches `main` and restart `lightningvm-host-agent`.
5. **Prometheus alerts firing or Grafana unreachable publicly:**
   - Grafana (`127.0.0.1:3000`) and Prometheus (`127.0.0.1:9090`) are intentionally bound to loopback on EC2. Tunnel securely via `ssh -L 3000:127.0.0.1:3000 -L 9090:127.0.0.1:9090 ubuntu@16.179.219.20`.
