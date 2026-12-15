# LightningVM — Cloud Infrastructure, Networking & Provisioning Plan

> **Status:** Active Hybrid Portfolio Deployment (`https://lightningvm.duckdns.org`) + Dedicated Cloud Research Blueprint.
> **Deployed Hybrid Configuration (User-Approved Free/Minimal-Cost Override):**
> - **Role A (Public Control Plane):** AWS EC2 `t4g.small` (`aarch64` ARM64, 2 vCPU, `1.8 GiB` RAM + `2 GiB` swapfile, `29 GB` EBS, `ap-south-1`, IP `16.179.219.20`, free DuckDNS domain `lightningvm.duckdns.org` + free Let's Encrypt TLS via Caddy). Zero paid ALB, NAT Gateway, or managed RDS.
> - **Role B (Private Compute Node):** Local WSL2 Ubuntu 24.04 (`x86_64`, `AMD Ryzen 7 7840HS`, 16 vCPU, `/dev/kvm`, `Firecracker v1.18.0`, `systemd`-managed Host Agent) initiating an outbound **WireGuard** tunnel (`10.80.0.2/24` ↔ `10.80.0.1/24`) with **mTLS (`CERT_REQUIRED`)**, per-host revocable DB credentials, and HMAC-SHA256 replay protection ([ADR-0001](adr/0001-secure-control-plane-host-agent-channel.md)).
> - The Hetzner Cloud + Hetzner Server Auction specification below remains the recommended zero-mock 24/7 co-located datacenter architecture when bare-metal cloud compute is desired.

---

## 1. Workload Role Requirements

LightningVM strictly separates untrusted workload execution from public ingress and durable state (`architecture.md` §3, §9):

### Role A — Public Control Plane Server
Hosts the public web UI, API, durable state, coordination, ingress proxy, and observability stack ([`infra/deploy/docker-compose.prod.yml`](../infra/deploy/docker-compose.prod.yml)):
- **Components:** `caddy` (`80`/`443` auto-TLS + security headers), `frontend` (Nginx SPA), `backend` (FastAPI + Alembic), `postgres` (PostgreSQL 16), `redis` (Redis 7), `prometheus`, `grafana`.
- **Minimum Specs (Portfolio Demo):**
  - **Architecture:** `x86_64` (recommended) or `arm64` (all Control Plane Docker images build on either; no KVM needed).
  - **CPU / RAM:** `2–4 vCPU`, `4–8 GB RAM` (`4 vCPU / 8 GB` recommended when running Prometheus + Grafana alongside PostgreSQL 16 and Redis 7 on the same host).
  - **Disk:** `40–80 GB NVMe/SSD` (database + Prometheus WAL + 14-day compressed `pg_dump` backups + Docker layers).
  - **OS & Tooling:** Ubuntu Server `24.04 LTS`, Docker Engine + Docker Compose v2, WireGuard (`wireguard-tools`), `ufw`.

### Role B — Private Compute Server
Runs hardware-isolated Linux microVMs (`Firecracker v1.18.0`) managed by `host-agent` over `AF_VSOCK`:
- **Critical Hardware Constraints:**
  - **OS:** Ubuntu Server `24.04 LTS` (`6.x` kernel with `kvm_intel` / `kvm_amd` and `vhost_vsock`).
  - **CPU Architecture:** **`x86_64` required** to match LightningVM's pinned guest kernel (`vmlinux-6.1.155`) and `python-slim-v1.ext4` rootfs (`images/scripts/build_guest_image.sh`).
  - **Virtualization:** Functional hardware **`/dev/kvm`** (`Intel VT-x` / `AMD-V`) and `/dev/vhost-vsock`. **Standard multi-tenant cloud VPS plans must not be assumed to support `/dev/kvm`.**
- **Minimum Specs (Portfolio Demo + Prewarmed Pool):**
  - **CPU / RAM:** Dedicated **`>= 4 cores / 8 threads`**, **`>= 8–32 GB RAM`**, allowing comfortable headroom for OS + Host Agent + prewarmed pool (`PREWARMED_POOL_SIZE=2`) + concurrent demo microVMs (`small`: `1 vCPU / 256 MB`; `medium`: `2 vCPU / 512 MB`) without noisy-neighbor steal latency.
  - **Disk:** `>= 60 GB SSD/NVMe` (read-only base images + per-VM sparse rootfs copies/snapshots under `0700` `/var/lib/lightningvm/workspaces`).

---

## 2. Cloud Provider & `/dev/kvm` Policy Research

Policies and pricing below were checked against current provider documentation and instance catalogs (2025/2026 baseline; prices exclude applicable VAT/sales tax).

### 2.1 Compute Server Candidates (`x86_64` + `/dev/kvm`)

| Provider & Tier | Hardware / Nested `/dev/kvm` Support | Official Provider Policy | Example Specs | Est. Monthly Cost | Location & Egress | Verdict for Role B |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Hetzner Server Auction** (Dedicated Bare Metal) | **Native `/dev/kvm`** (`kvm_intel` / `kvm_amd`, 0 hypervisor tax) | **Officially supported** (dedicated single-tenant root hardware; full KVM/Proxmox access) | 4–8 cores x86_64 Xeon/Ryzen, **16–64 GB RAM**, dual SSD/NVMe | **€25–€35/mo** (**~$27–$38/mo**), €0 setup fee, hourly cap | `FSN1` (Falkenstein), `NBG1` (Nuremberg), `HEL1` (Helsinki); **1 Gbps unmetered** | **SELECTED (Primary)** |
| **OVHcloud Kimsufi** (`KS-4`/`KS-5` Budget Bare Metal) | **Native `/dev/kvm`** (dedicated x86_64 physical host) | Officially supported bare metal (subject to regional stock) | 4 cores x86_64, **16–32 GB RAM**, SSD/HDD | **~€16.99–€17.99/mo** (~$18–$20/mo), possible install fee | EU / Canada; unmetered/tiered 1 Gbps | Low-cost alternative (stock-constrained) |
| **GCP Compute Engine** (`n2-standard-2` Intel) | **Supported** via `--enable-nested-virtualization` (Intel Cascade/Ice Lake) | **Officially supported** on `N2`/`N1` (`N2D` AMD and `E2` are **NOT supported**) | `2 vCPU / 8 GB RAM` x86_64 (+ PD SSD + egress) | **~$70.90/mo** On-Demand (`$0.0971/hr`), ~$42.53/mo Spot | Global (e.g. `us-central1`, `europe-west3`); egress billed extra | **Selected Fallback** (or GCP Free Trial credits) |
| **AWS EC2** (`c7i.large` / `m7i.large`) | **Supported** on 7th/8th-gen Intel (`C7i`/`M7i`/`C8i`/`M8i`) via `NestedVirtualization` | **Officially supported** with $0 surcharge (`C5`/`M5` require `c5.metal` at **~$4.08/hr / ~$2,978/mo**) | `c7i.large` (`2 vCPU / 4 GB`) or `m7i.large` (`2 vCPU / 8 GB`) | **~$65–$88/mo** (`us-east-1` `$0.0892–$0.1008/hr`; EU Frankfurt `~$0.103–$0.1207/hr`) + EBS/egress | Global (`us-east-1`, `eu-central-1`, etc.); egress billed extra | Viable cloud fallback |
| **Azure** (`Standard_D2s_v3`) | **Supported** (Intel Xeon nested virtualization) | **Officially supported** on `Dv3`/`Ev3` series | `2 vCPU / 8 GiB RAM`, 16 GB temp SSD (+ OS disk/egress) | **~$70.08/mo** PAYG (`$0.096/hr`), ~$13.74/mo Spot | Global (e.g. `East US`); egress billed extra | Viable if using Azure credits |
| **Vultr Bare Metal** | **Native `/dev/kvm`** (physical CPU root access) | Officially supported (`Cloud Compute` shared VPS restricts reliable nested flags) | Entry dedicated bare metal (32 GB+ RAM, NVMe) | **$120+/mo** | 32+ global cities | Overkill cost for portfolio demo |
| **DigitalOcean Droplet** (`Basic 4c/8GB`) | Exposed on some Intel hosts (`nested=Y`) | **Unofficially exposed / explicitly UNSUPPORTED** ("use at your own risk"; subject to CPU throttling) | `4 vCPU / 8 GB / 160 GB SSD` | **$48.00/mo** (5 TB transfer) | NYC, SFO, AMS, FRA, SGP, BLR | **Rejected for Compute** (unsupported SLA/jitter) |
| **Hetzner Cloud VPS** (`CX`/`CPX`/`CCX`) | **No `/dev/kvm`** | **Officially disabled** (`VMX`/`SVM` flags not passed through) | `CX23`/`CX33`/`CCX13` | €5.49–€43.49/mo | EU / US / SGP | **Disqualified for Compute** (ideal for Control Plane) |
| **Linode / Akamai VPS** | **No `/dev/kvm`** | **Strictly disabled** (conflicts with live migrations; requires Bare Metal) | Regular Linodes | — | Global | **Disqualified for Compute** |

### 2.2 Why Pairing Hetzner Cloud + Hetzner Server Auction Wins
1. **Guaranteed Hardware Virtualization:** Bare metal exposes genuine Intel `VMX` / AMD `SVM` (`kvm_intel` / `kvm_amd`) directly on physical cores—avoiding L1→L2 nested hypervisor overhead and keeping Firecracker boot times matching or beating local WSL2 benchmarks (`p50 ≈ 1.47 s` cold, `~25 ms` snapshot/prewarmed checkout).
2. **Lowest Total Cost of Ownership:** A dedicated physical server (`16–32+ GB RAM`, `x86_64`) on Hetzner Server Auction costs **less than half** of a `2 vCPU / 8 GB` nested-KVM cloud VM on GCP/AWS/Azure, with **unmetered traffic** instead of surprise egress bills.
3. **Sub-2 ms Co-Location:** Deploying Role A (`Hetzner Cloud CX33`) in **Falkenstein (`fsn1`)** or **Nuremberg (`nbg1`)** alongside Role B (`Server Auction`) in the **same German datacenter** gives ~1–2 ms WireGuard RTT without paying cloud cross-region transfer fees.

---

## 3. Finalized Server Configurations

### Primary Recommendation (Production Portfolio Demo — Co-Located EU Pair)

| Field | Role A — Public Control Plane Server | Role B — Private Compute Server |
| :--- | :--- | :--- |
| **Provider & Plan** | **Hetzner Cloud `CX33`** (fallback budget: `CX23`) | **Hetzner Server Auction (Dedicated Root x86_64)** |
| **Datacenter / Region** | **Falkenstein (`fsn1`)** or **Nuremberg (`nbg1`)** (must match Role B) | **Falkenstein (`fsn1`)** or **Nuremberg (`nbg1`)** |
| **CPU** | **4 vCPU** (`x86_64`, shared) | **4–8 physical cores** (`x86_64` Intel Xeon / AMD Ryzen, hardware VT-x/AMD-V) |
| **Memory** | **8 GB RAM** | **16–32 GB ECC/DDR4 RAM** |
| **Storage** | **80 GB NVMe** | **2× 240–512 GB NVMe/SSD** (RAID-1 mirror) |
| **Bandwidth** | **20 TB/mo** EU outbound included (€1/TB overage) | **1 Gbps dedicated, unmetered** |
| **OS** | Ubuntu Server `24.04 LTS` | Ubuntu Server `24.04 LTS` |
| **Virtualization Role** | None (`Docker` + `Docker Compose v2` only) | Native **`/dev/kvm`** + **`/dev/vhost-vsock`** + **Firecracker `v1.18.0`** |
| **Services Hosted** | `caddy`, `frontend`, `backend`, `postgres`, `redis`, `prometheus`, `grafana`, `wg0` (`10.8.0.1/24`) | `lightningvm-host-agent` (systemd), `firecracker`, `redis-server` (or over `wg0`), `wg0` (`10.8.0.2/24`) |
| **Billing** | **€8.49/mo** (`CX33`) *(or €5.49/mo on `CX23`)* | **€25–€35/mo** (€0 setup, hourly cap) |

> **Capacity Note:** `PREWARMED_POOL_SIZE=2` consumes 2× `small` slots (`2 vCPU / 512 MB RAM`). With `>= 16 GB RAM` and `8+ threads` on Role B, the compute node supports the prewarmed pool plus multiple concurrent demo microVMs comfortably.

---

## 4. Estimated Monthly Cost

| Line Item | Primary Plan (Hetzner `fsn1`/`nbg1`) | Minimum Variant (`CX23` + Low Auction) | Cloud-Nested Alternative (GCP Trial / Paid) |
| :--- | :--- | :--- | :--- |
| **Control Plane Server (Role A)** | **€8.49 / mo** (`CX33`, ~$9.20) | €5.49 / mo (`CX23`, ~$6.00) | €5.49 / mo (`CX23`) |
| **Compute Server (Role B, KVM)** | **€29.00 – €35.00 / mo** (~$31.50 – $38.00) | ~€25.00 / mo (~$27.20) | ~$70.90 / mo (`GCP n2-standard-2`, ~$42.53 Spot, + disk/egress) |
| **Custom Domain (`.dev`/`.com`)** | ~$1.00 – $1.25 / mo (amortized ~$12–$15/yr) | ~$1.00 – $1.25 / mo | ~$1.00 – $1.25 / mo |
| **Automated Offsite Backups** | Optional Hetzner Storage Box (~€3.81/mo 1 TB) or local 14d `pg_dump` (€0) | €0.00 | GCP Snapshot / GCS (~$1–$3/mo) |
| **TLS Certificates (Let's Encrypt)** | **$0.00** (automated via Caddy) | **$0.00** | **$0.00** |
| **Total Estimated Monthly Cost** | **~€38.50 – €44.50 / mo (~$42 – $48/mo)** | **~€31.50 / mo (~$34/mo)** | **~$78 – $82/mo** (or **$0** compute during GCP free trial credits) |

*Note: Because Hetzner bills hourly up to the monthly cap, an intermittent portfolio showcase or post-interview teardown costs pennies per hour while active.*

---

## 5. Public / Private Network Topology

All Control Plane ↔ Compute Plane traffic travels strictly inside a **WireGuard (`wg0`) point-to-point overlay (`10.8.0.0/24`)**, wrapped in **HTTPS + Mutual TLS (`CERT_REQUIRED`)**, per-host DB-backed bearer tokens, and **HMAC-SHA256 + Redis nonce replay protection**.

```mermaid
flowchart LR
    Client["Public Browser / API Client"] -->|HTTPS 443 / WSS| Caddy["Caddy Edge (Public IP)<br/>blocks /internal/* & /metrics* -> 404"]

    subgraph CP["Role A: Public Control Plane Server (Docker + wg0: 10.8.0.1)"]
        Caddy -->|"/api/*, /health/*"| Backend["FastAPI Control Plane :8000"]
        Caddy -->|"/*"| Frontend["Nginx React SPA :80"]
        Backend --> PG["PostgreSQL 16 (private bridge)"]
        Backend --> Redis["Redis 7 (private bridge)"]
        Prom["Prometheus :9090"] -->|"scrape"| Backend
        Graf["Grafana :3000"] --> Prom
        WGC["WireGuard wg0: 10.8.0.1/24<br/>+ Internal mTLS Ingress :8443<br/>+ Optional Redis Bind :6379"]
    end

    WGC <==>|"WireGuard UDP 51820<br/>(ChaCha20-Poly1305)"| WGS

    subgraph CN["Role B: Private Compute Server (Ubuntu 24.04 KVM, wg0: 10.8.0.2)"]
        WGS["WireGuard wg0: 10.8.0.2/24"] -->|"mTLS + HMAC :8090"| HA["Host Agent (systemd lightningvm-agent)<br/>10.8.0.2:8090 + SQLite WAL"]
        HA <-->|"local Redis / wg0:6379"| NonceRedis["Replay Nonce Redis"]
        HA -->|"local config + 0700 ws"| FC["Firecracker v1.18.0 (/dev/kvm)"]
        FC <-->|"AF_VSOCK :5050"| Guest["MicroVM Guest Agent<br/>(No public NIC / no TAP egress)"]
    end

    Backend -->|"HTTPS+mTLS + HMAC-SHA256<br/>https://10.8.0.2:8090"| WGC
    HA -->|"HTTPS+mTLS /internal/hosts/*<br/>https://10.8.0.1:8443"| WGS
```

### Routing & Binding Rules
1. **Public Ingress (Role A):** Only Caddy binds public `:80` (HTTP→HTTPS redirect) and `:443`. `/internal/*` and `/metrics*` return **`404`** on public interfaces ([`infra/deploy/Caddyfile`](../infra/deploy/Caddyfile)).
2. **Private WireGuard Control Ingress (`10.8.0.1:8443`):** An internal-only TLS+mTLS virtual host bound strictly to `10.8.0.1:8443` terminates TLS for `Host Agent -> Control Plane` `/internal/hosts/{register,heartbeat,reconcile}` calls (`LIGHTNINGVM_AGENT_CONTROL_PLANE_URL=https://10.8.0.1:8443`) and proxies to `backend:8000`.
3. **Host Agent Binding (Role B):** `LIGHTNINGVM_AGENT_BIND_HOST=10.8.0.2`, `LIGHTNINGVM_AGENT_BIND_PORT=8090` (`python -m app.main` enforces Uvicorn `ssl.CERT_REQUIRED`). **Never bind `:8090` to `0.0.0.0`.**
4. **Redis Replay Store (Role B):** Either run a dedicated lightweight `redis-server` on Role B bound solely to `127.0.0.1:6379` (`LIGHTNINGVM_AGENT_REDIS_URL=redis://127.0.0.1:6379/0`) OR connect over `wg0` to `10.8.0.1:6379`. Local `127.0.0.1:6379` on Role B removes cross-node latency on every signed request check while keeping replay state fail-closed.
5. **Guest MicroVMs:** Spawned with vsock-only communication (`AF_VSOCK:5050`), **no TAP interface**, **no outbound internet**, and **`0700` per-VM workspace directories**.

---

## 6. Firewall Rules & Port Plan

Configure both host **`ufw`** and the **Hetzner Cloud Firewall** (for Role A) / **Hetzner Robot Firewall** (for Role B). Default policy on both nodes: **DENY ALL INBOUND**, allow outbound established traffic.

### Role A — Public Control Plane Server Firewall

| Port / Protocol | Interface / Source Restriction | Target | Action & Purpose |
| :--- | :--- | :--- | :--- |
| `22/tcp` | Operator static/VPN IP (`<ADMIN_IP>/32`) | OpenSSH (`PasswordAuthentication no`) | **ALLOW** (admin SSH only) |
| `80/tcp`, `443/tcp` | `0.0.0.0/0`, `::/0` | Caddy (`frontend`, `/api/*`, `/health/*`) | **ALLOW** (public HTTPS web + ACME) |
| `51820/udp` | Compute Server public IP (`<COMPUTE_PUBLIC_IP>/32`) | WireGuard `wg0` | **ALLOW** (encrypted control/compute tunnel) |
| `8443/tcp` | **`in on wg0` from `10.8.0.2/32`** | Internal Caddy mTLS ingress → `backend:8000` | **ALLOW** (`/internal/hosts/*` agent calls) |
| `5432/tcp` (PG), `6379/tcp` (Redis), `8000/tcp` (API), `9090/tcp` (Prom), `3000/tcp` (Grafana) | Public interfaces (`eth0`) | — | **DENY** (internal Docker network only; Grafana accessed via SSH tunnel `ssh -L 3000:127.0.0.1:3000`) |

### Role B — Private Compute Server Firewall

| Port / Protocol | Interface / Source Restriction | Target | Action & Purpose |
| :--- | :--- | :--- | :--- |
| `22/tcp` | Operator static/VPN IP (`<ADMIN_IP>/32`) | OpenSSH (`PasswordAuthentication no`) | **ALLOW** (admin SSH only) |
| `51820/udp` | Control Plane public IP (`<CP_PUBLIC_IP>/32`) | WireGuard `wg0` | **ALLOW** (encrypted tunnel peer) |
| `8090/tcp` | **`in on wg0` from `10.8.0.1/32` to `10.8.0.2`** | Host Agent mTLS HTTPS API | **ALLOW** (`Control Plane -> Host Agent` only) |
| `8090/tcp` on `eth0` / `0.0.0.0` | Public interface | — | **DENY / NOT LISTENING** |
| `6379/tcp` | `lo` (`127.0.0.1`) only | Host Agent nonce Redis | **DENY** from external/public interfaces |
| Firecracker API & vsock sockets | Host local Unix domain sockets (`0700` dirs) | `/var/lib/lightningvm/workspaces/fc-*` | **HOST LOCAL ONLY** (no TCP listener) |

---

## 7. Exact Provisioning Instructions

> **Reminder:** Execute these steps manually only after choosing and ordering both servers in your cloud console. Never commit generated `.key`, `.env`, or CA files to Git.

### Step 1 — Order & Baseline Harden Both Servers
1. Provision **Role A** (`Hetzner Cloud CX33`, Ubuntu `24.04 LTS`, region `fsn1` or `nbg1`, SSH key attached). Note `<CP_PUBLIC_IP>`.
2. Provision **Role B** (`Hetzner Server Auction`, `x86_64` `>= 16 GB RAM`, matching `fsn1`/`nbg1`, install **Ubuntu 24.04 LTS** via Robot/installimage). Note `<COMPUTE_PUBLIC_IP>`.
3. Verify KVM hardware support immediately on **Role B** before installing anything else:
   ```bash
   egrep -c '(vmx|svm)' /proc/cpuinfo   # Must be > 0
   ls -la /dev/kvm /dev/vhost-vsock
   sudo apt update && sudo apt install -y cpu-checker qemu-utils
   sudo kvm-ok                          # Must print: INFO: /dev/kvm exists / KVM acceleration can be used
   sudo modprobe vhost_vsock && echo vhost_vsock | sudo tee /etc/modules-load.d/vhost_vsock.conf
   ```

### Step 2 — Configure WireGuard Overlay (`wg0`) & Firewalls
On **both** nodes:
```bash
sudo apt install -y wireguard ufw
umask 077 && wg genkey | sudo tee /etc/wireguard/private.key | wg pubkey | sudo tee /etc/wireguard/public.key
```
Create `/etc/wireguard/wg0.conf` (`chmod 0600`):
- **Role A (`10.8.0.1/24`):**
  ```ini
  [Interface]
  Address = 10.8.0.1/24
  ListenPort = 51820
  PrivateKey = <ROLE_A_PRIVATE_KEY>

  [Peer]
  PublicKey = <ROLE_B_PUBLIC_KEY>
  Endpoint = <COMPUTE_PUBLIC_IP>:51820
  AllowedIPs = 10.8.0.2/32
  PersistentKeepalive = 25
  ```
- **Role B (`10.8.0.2/24`):**
  ```ini
  [Interface]
  Address = 10.8.0.2/24
  ListenPort = 51820
  PrivateKey = <ROLE_B_PRIVATE_KEY>

  [Peer]
  PublicKey = <ROLE_A_PUBLIC_KEY>
  Endpoint = <CP_PUBLIC_IP>:51820
  AllowedIPs = 10.8.0.1/32
  PersistentKeepalive = 25
  ```
Enable WireGuard & apply UFW rules:
```bash
sudo systemctl enable --now wg-quick@wg0
ping -c 3 10.8.0.2   # From Role A after both up

# Role A UFW:
sudo ufw default deny incoming && sudo ufw default allow outgoing
sudo ufw allow from <ADMIN_IP>/32 to any port 22 proto tcp
sudo ufw allow 80/tcp && sudo ufw allow 443/tcp
sudo ufw allow from <COMPUTE_PUBLIC_IP>/32 to any port 51820 proto udp
sudo ufw allow in on wg0 from 10.8.0.2 to 10.8.0.1 port 8443 proto tcp
sudo ufw enable

# Role B UFW:
sudo ufw default deny incoming && sudo ufw default allow outgoing
sudo ufw allow from <ADMIN_IP>/32 to any port 22 proto tcp
sudo ufw allow from <CP_PUBLIC_IP>/32 to any port 51820 proto udp
sudo ufw allow in on wg0 from 10.8.0.1 to 10.8.0.2 port 8090 proto tcp
sudo ufw enable
```

### Step 3 — Issue Mutual TLS Certificates (`ca.crt`, Leaf Certs & Keys)
Generate on a trusted admin workstation (or Role A `/root/lvm-pki`, keep `ca.key` offline/protected `0400`):
```bash
mkdir -p ~/lvm-pki && cd ~/lvm-pki && umask 077
openssl genrsa -out ca.key 4096
openssl req -x509 -new -nodes -key ca.key -sha256 -days 365 -subj "/CN=LightningVM-Internal-CA" -out ca.crt

# Control Plane leaf cert (SAN: 10.8.0.1)
openssl genrsa -out control-plane.key 2048
openssl req -new -key control-plane.key -subj "/CN=control-plane" -out control-plane.csr
printf "subjectAltName=IP:10.8.0.1,DNS:control-plane.internal\nextendedKeyUsage=clientAuth,serverAuth\n" > cp.ext
openssl x509 -req -in control-plane.csr -CA ca.crt -CAkey ca.key -CAcreateserial -out control-plane.crt -days 90 -sha256 -extfile cp.ext

# Host Agent leaf cert (SAN: 10.8.0.2)
openssl genrsa -out host-agent.key 2048
openssl req -new -key host-agent.key -subj "/CN=host-agent-kvm-01" -out host-agent.csr
printf "subjectAltName=IP:10.8.0.2,DNS:kvm-node-01.internal\nextendedKeyUsage=serverAuth,clientAuth\n" > ha.ext
openssl x509 -req -in host-agent.csr -CA ca.crt -CAkey ca.key -CAcreateserial -out host-agent.crt -days 90 -sha256 -extfile ha.ext
```
Install certificates:
- **Role A:** copy `ca.crt`, `control-plane.crt`, `control-plane.key` into `<repo>/infra/deploy/tls/` (`chmod 0644 ca.crt control-plane.crt && chmod 0600 control-plane.key`).
- **Role B:** copy `ca.crt`, `host-agent.crt`, `host-agent.key` into `/etc/lightningvm/tls/` (`sudo chown root:lightningvm-agent /etc/lightningvm/tls/* && sudo chmod 0640 /etc/lightningvm/tls/{ca.crt,host-agent.crt} host-agent.key`).

### Step 4 — Deploy Role A (Control Plane Stack)
1. Install Docker Engine + Compose v2 (`docker.io` / official Docker repo) and clone `lightningvm`.
2. Add an internal WireGuard mTLS site block listening strictly on `10.8.0.1:8443` in `Caddyfile` (or override Compose to bind `10.8.0.1:8443:8443` on Caddy proxying `/internal/hosts/*` with `tls /etc/lightningvm/tls/control-plane.crt /etc/lightningvm/tls/control-plane.key { client_auth { mode require_and_verify trusted_pool_file /etc/lightningvm/tls/ca.crt } }` → `backend:8000`) while keeping public `:443` blocking `/internal/* -> 404`.
3. Create `<repo>/infra/deploy/.env` (`0600`) with high-entropy non-placeholder values (`ENVIRONMENT=production`, `HOST_AGENT_URL=https://10.8.0.2:8090`, distinct `JWT_SECRET_KEY`, `API_KEY_PEPPER`, `HOST_ADMIN_TOKEN`, `HOST_AGENT_HMAC_SECRET`, `HOST_AGENT_SHARED_TOKEN`, `DEFAULT_USER_MAX_CONCURRENT_VMS=2`, `MAX_VM_TTL_SECONDS=600`, `ENABLE_PREWARMED_POOL=true`, `PREWARMED_POOL_SIZE=2`).
4. Boot stack & verify DB migrations + demo user:
   ```bash
   cd infra/deploy
   docker compose -f docker-compose.prod.yml up -d --build
   docker compose -f docker-compose.prod.yml exec backend python scripts/bootstrap_demo_user.py --email demo@<your-domain> --password '<strong-password>'
   docker compose -f docker-compose.prod.yml exec backend python scripts/manage_host_credentials.py bootstrap --agent-identity host-agent-kvm-01 --expires-in-minutes 60
   ```
5. Enable daily PostgreSQL backups via `crontab`:
   ```cron
   0 3 * * * /opt/lightningvm/infra/deploy/backup-postgres.sh >> /var/log/lightningvm-backup.log 2>&1
   ```

### Step 5 — Provision Role B (Firecracker Compute Host)
Follow [`ubuntu-kvm-host-setup.md`](runbooks/ubuntu-kvm-host-setup.md) + [`deployment-and-security.md`](runbooks/deployment-and-security.md):
1. Install Redis bound locally on Role B for fail-closed nonce storage (`sudo apt install -y redis-server`, verify `bind 127.0.0.1` in `/etc/redis/redis.conf`).
2. Create system user `lightningvm-agent` (`kvm` group), `sudo bash infra/scripts/install_firecracker.sh`, build guest kernel & rootfs (`sudo bash images/scripts/build_guest_image.sh /var/lib/lightningvm/images`), and sync `manifest.json` SHA-256 digests with `vm_images` in PostgreSQL if rebuilt.
3. Install Python venv in `/opt/lightningvm/host-agent/.venv`, populate `/etc/lightningvm/host-agent.env` (`0600`, `lightningvm-agent:lightningvm-agent`) using `LIGHTNINGVM_AGENT_ENVIRONMENT=production`, `LIGHTNINGVM_AGENT_BIND_HOST=10.8.0.2`, `LIGHTNINGVM_AGENT_BIND_PORT=8090`, `LIGHTNINGVM_AGENT_CONTROL_PLANE_URL=https://10.8.0.1:8443`, the minted `lvm_boot_...` token, matching `LIGHTNINGVM_AGENT_HMAC_SECRET`, `LIGHTNINGVM_AGENT_REQUIRE_MTLS=true`, `LIGHTNINGVM_AGENT_REQUIRE_REPLAY_PROTECTION=true`, and `LIGHTNINGVM_AGENT_REDIS_URL=redis://127.0.0.1:6379/0`.
4. Enable systemd unit [`lightningvm-host-agent.service`](../host-agent/systemd/lightningvm-host-agent.service):
   ```bash
   sudo cp host-agent/systemd/lightningvm-host-agent.service /etc/systemd/system/
   sudo systemctl daemon-reload && sudo systemctl enable --now lightningvm-host-agent
   ```

### Step 6 — External Acceptance Verification
Run from an outside network after DNS `A` record points `<your-domain>` to `<CP_PUBLIC_IP>`:
1. `curl -sf https://<your-domain>/health/live` → `200 {"status":"alive"}`
2. `curl -sf https://<your-domain>/health/ready` → `200 {"status":"ready","checks":{"database":"ok","redis":"ok"}}`
3. `curl -i https://<your-domain>/internal/hosts` → **`404`**
4. `nmap -Pn -p 5432,6379,8000,8090,8443,9090,3000 <CP_PUBLIC_IP> <COMPUTE_PUBLIC_IP>` → all closed/filtered externally
5. Open `https://<your-domain>` in Chrome → log in as demo user → verify simulated banner is **absent** → boot a Firecracker VM → execute `python3 -c "print(1+1)"` → inspect output → stop VM.

---

## 8. Approved Hybrid Plan — Oracle Cloud Role A (`VM.Standard.A1.Flex`) + Local Role B (`/dev/kvm`)

> Selected zero-cost hybrid architecture keeping Role A publicly hosted 24/7 on **Oracle Cloud Infrastructure (OCI) Always Free** and Role B running Firecracker `/dev/kvm` privately on the local Ubuntu 24.04 machine (initiating WireGuard outbound to OCI).

### 8.1 OCI Always Free Verification & Quotas (Checked 2026)

- **Compute (`VM.Standard.A1.Flex` ARM64):**
  - Always Free monthly pool covers **2 OCPUs and 12 GB RAM** (1,500 OCPU-hours + 9,000 GB-hours/mo across Always Free accounts; historically older tenancies had 4 OCPUs / 24 GB). **Do not configure > 2 OCPUs or > 12 GB RAM** unless your OCI tenancy specifically confirms the legacy quota.
  - **Home Region Rule:** Always Free compute instances **must** be created in your designated Home Region (`ap-mumbai-1`, `ap-hyderabad-1`, or `eu-frankfurt-1` / US regions). Non-home regions bill at regular rates.
  - **Capacity Risk (`Out of host capacity`):** `ap-mumbai-1` and `ap-hyderabad-1` often hit temporary ARM64 capacity exhaustion. Upgrading to **Pay As You Go (PAYG)** retains Always Free eligibility as long as resources stay within the free limits, while raising scheduling priority.
- **Idle Resource Reclamation Policy (Critical):**
  - OCI may reclaim an Always Free instance if for **7 consecutive days**, all three metrics stay **< 20%**: 95th-percentile CPU utilization (`< 20%`), network utilization (`< 20%`), and (for A1 shapes) memory utilization (`< 20%`). Running PostgreSQL + Redis + Prometheus + Grafana + FastAPI + Caddy keeps active RSS memory comfortably **> 20% on 8 GB RAM** (`~2.0–2.5 GB` / `8 GB` = `25–31%`), avoiding trivial memory-idle reclamation, though low-load CPU/network monitoring remains important.
- **Storage & Networking:**
  - **Boot/Block Volume:** **200 GB** Always Free limit (minimum boot volume `47–50 GB` — allocate `50–100 GB` so total stays well below `200 GB`).
  - **Public IPv4:** **1 ephemeral public IPv4** on the primary VNIC (or single reserved public IPv4 mapped to the active instance) is free; do not leave unattached reserved IPs or provision OCI Load Balancers (`$10+/mo` billable!).
  - **Outbound Data Transfer:** Up to **10 TB/month** Always Free egress.

### 8.2 Target OCI Role A Configuration

- **Recommended Region:** `ap-mumbai-1` or `ap-hyderabad-1` (lowest latency from India `+05:30` WireGuard peer; verify Always Free home region before registering!). *Alternative if A1 capacity in India is persistently full at signup:* `ap-singapore-1` or `eu-frankfurt-1`.
- **Shape & Image:** `VM.Standard.A1.Flex`, **Canonical Ubuntu 24.04 Minimal ARM64 (`aarch64`)**, **2 OCPUs**, **8 GB RAM** (safely within `2 OCPU / 12 GB` free allowance AND ensures >20% memory utilization), **80 GB Boot Volume** (`<= 200 GB` pool).

### 8.3 ARM64 Compatibility Verification

| Component | Base Image / Toolchain | ARM64 Verification Evidence | Fix Applied? |
| :--- | :--- | :--- | :--- |
| **FastAPI Backend** (`backend/Dockerfile`) | `python:3.12-slim` | `python:3.12-slim` publishes `linux/arm64` manifest; `uv pip install --dry-run --python-platform aarch64-manylinux_2_28 --python-version 3.12 --only-binary :all:` resolved **all 39 dependencies** (`argon2-cffi-bindings`, `asyncpg`, `pydantic-core`, `uvloop`, `httptools`, `websockets`, `cryptography` deps) with zero source compilation needed. | Added `backend/.dockerignore` (`12.2 KB` build context). |
| **React Frontend** (`frontend/Dockerfile`) | `node:22-alpine` → `nginx:1.27-alpine` | Both base images publish `linux/arm64`; `vite`/`rollup`/`esbuild` have native `linux-arm64-musl` optional packages installed by `npm ci` on ARM64 hardware. | Added `frontend/.dockerignore` (cut context from `162 MB` to `1.46 KB`). |
| **PostgreSQL 16** | `postgres:16-alpine` | Registry manifest verified: native `linux/arm64` present. | None needed. |
| **Redis 7** | `redis:7-alpine` | Registry manifest verified: native `linux/arm64` present. | None needed. |
| **Reverse Proxy** | `caddy:2.9-alpine` | Registry manifest verified: native `linux/arm64` present (use Caddy alone as public ingress; `frontend` Nginx stays Docker-internal only). | None needed. |
| **Prometheus & Grafana** | `prom/prometheus:v2.55.1`, `grafana/grafana:11.4.0` | Both registry manifests verified: native `linux/arm64` present. | None needed. |

*(Local Windows Docker Desktop lacked QEMU `binfmt` kernel registration for executing foreign ARM64 binaries inside `RUN`, so native ARM64 container execution will be directly verified on the provisioned OCI A1 instance in Stage 3.)*

### 8.4 Cost Protection Checklist

- Allocate **`<= 2 OCPUs`**, **`8–12 GB RAM`** (`8 GB` chosen), and **`80 GB` Boot Volume** (`<= 200 GB` tenancy total, no extra Block Volumes or Volume Backups via OCI paid snapshots — use local cron `backup-postgres.sh`).
- **Do NOT provision:** OCI Flexible Load Balancer (use Caddy inside VM), OCI Autonomous Database / Managed Redis (run PostgreSQL 16 & Redis 7 in Compose), paid OCI Object Storage beyond free 10–20 GB, extra unattached public IPv4s, or paid NAT Gateways.
- **Configure OCI Budget Alert (`$1.00 / mo`)** under *Billing & Cost Management → Budgets* right after account creation so any accidental non-free resource triggers immediate email notification.

