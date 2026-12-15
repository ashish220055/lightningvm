# LightningVM — Public Deployment & Security Operations Runbook

> Covers splitting the public **Control Plane** and private **Compute Plane** (Ubuntu 24.04 KVM host), TLS/Caddy ingress, Prometheus/Grafana observability, PostgreSQL backups, restricted demo quotas, and external acceptance verification.

---

## 1. Deployment Topology

1. **Public Control Plane Node** (`infra/deploy/docker-compose.prod.yml`):
   - Runs `caddy` (TLS reverse proxy on ports `80`/`443`), `frontend` (Nginx static SPA), `backend` (FastAPI Control Plane, `ENVIRONMENT=production`), `postgres` (PostgreSQL 16), `redis` (Redis 7), `prometheus`, and `grafana`.
   - Caddy routes `/api/*` and `/health/*` to `backend:8000`, routes `/*` to `frontend:80`, and explicitly returns `404` on `/internal/*` so Host Agent / internal routes are unreachable from the public internet.
2. **Private KVM Compute Node** (dedicated Ubuntu 24.04 host with hardware `/dev/kvm`):
   - Follows [`ubuntu-kvm-host-setup.md`](ubuntu-kvm-host-setup.md) to verify `/dev/kvm` and `/dev/vhost-vsock`, install pinned Firecracker `v1.18.0`, build immutable `python-slim-v1` kernel/rootfs artifacts, and run `systemd/lightningvm-host-agent.service`.
   - Connects to the Control Plane strictly over a private interface (WireGuard / private VPC subnet).

---

## 2. Pre-Flight Checklist

1. **Generate high-entropy secrets** (never reuse `.env.example` dev placeholders; `ENVIRONMENT=production` enforces secret validation at startup):
   - `POSTGRES_PASSWORD` (32+ chars)
   - `JWT_SECRET_KEY` (64 hex chars: `openssl rand -hex 32`)
   - `API_KEY_PEPPER` (32+ chars: `openssl rand -hex 24`)
   - `HOST_AGENT_SHARED_TOKEN` (32+ chars: `openssl rand -hex 24`)
   - `GRAFANA_ADMIN_PASSWORD`
2. **Firewall & Network Segmentation:**
   - Control Plane public firewall allows ONLY `80/tcp`, `443/tcp`, and restricted SSH. Keep `5432` (PostgreSQL), `6379` (Redis), `9090` (Prometheus), `3000` (Grafana), and `/internal/*` closed to the public internet.
   - Compute Plane firewall allows `8090/tcp` ONLY from the Control Plane private/WireGuard IP. Firecracker API sockets and `vsock` UDS remain host-local `0600`.
3. **Strict Public Demo Quotas:**
   - Set low defaults in `.env` on production:
     - `DEFAULT_USER_MAX_CONCURRENT_VMS=2`
     - `MAX_VM_TTL_SECONDS=600`
     - `ENABLE_PREWARMED_POOL=true`, `PREWARMED_POOL_SIZE=2`
   - Bootstrap a bounded demo user via `python backend/scripts/bootstrap_demo_user.py --email demo@<domain> --password <strong-password>`.
4. **TLS, Backups & Monitoring:**
   - Set `LIGHTNINGVM_DOMAIN` and `ACME_EMAIL` before starting `infra/deploy/docker-compose.prod.yml`; Caddy provisions Let's Encrypt TLS certificates automatically.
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

## 4. Environment Honesty Note

In the current local workstation setup (Windows + local Docker Desktop + WSL2 Ubuntu 24.04 `/dev/kvm`), no external VPS/domain/DNS is provisioned, so this runbook & Compose/Caddy stack has been prepared and container-verified without claiming an active external public URL.
