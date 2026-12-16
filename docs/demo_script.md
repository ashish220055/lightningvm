# LightningVM — 3-Minute Live Demonstration Script

> **Target Runtime:** 2.5–3.5 minutes
> **Live URL:** `https://lightningvm.duckdns.org`
> **API Docs:** `https://lightningvm.duckdns.org/api/v1/docs`

---

## Pre-Demo Verification (15 seconds before recording)

1. Confirm local WSL2 Ubuntu compute node is running and WireGuard is connected:
   ```bash
   sudo systemctl status wg-quick@wg0 lightningvm-host-agent --no-pager
   ping -c 2 10.80.0.1
   ```
2. Check public readiness cleanly:
   ```bash
   curl -sS https://lightningvm.duckdns.org/health/ready
   # Expected: {"status":"ready","checks":{"database":"ok","redis":"ok"}}
   ```
3. Retrieve the pre-seeded demo account password from EC2 (`0600`, not stored in Git):
   ```bash
   ssh -i ~/.ssh/lightningvm-aws.pem ubuntu@10.80.0.1 "cat /opt/lightningvm/infra/deploy/.demo_account"
   ```
4. Prepare a clean incognito Chrome window + a side-by-side WSL2 terminal for step 8.

---

## Step-by-Step Live Walkthrough

### 1. Open Public Site & Log In (0:00 – 0:30)
- **Action:** Navigate to `https://lightningvm.duckdns.org` (redirects to `/login`). Sign in as `demo@lightningvm.dev` (or click **Create an account** on `/register`).
- **Expected UI:** Redirects to `/dashboard` showing:
  - Green `Live (WebSocket)` badge
  - Green `Compute: Online (1/1)` badge
  - `Quota: 0/2 active VMs`
  - Zero simulated-runtime or offline warning banners.
- **Narration:** *"Control Plane runs continuously on AWS EC2 `t4g.small`; it is paired over WireGuard + mTLS with my local Firecracker KVM machine."*

### 2. Create a Real Firecracker MicroVM (0:30 – 1:00)
- **Action:** Click **Launch MicroVM** (`/vms`), select profile `small (1 vCPU, 256 MB RAM)`, image `python-slim-v1:1.0.0`, keep TTL `600`, and click **Launch**.
- **Expected UI:** Immediately routes to `/vms/<uuid>` (`202 Accepted` queued state), then streams WebSocket transitions (`vm.queued` → `vm.provisioning` → `vm.starting` → `vm.ready`) in `~2.5–3.5s`, showing `Status: READY` and `Runtime: firecracker`.
- **Narration:** *"No containers are used here — the Host Agent copied the immutable Alpine rootfs into a `0700` workspace and booted Firecracker v1.18.0 over `/dev/kvm`."*

### 3. Execute Python Code & Inspect Output (1:00 – 1:40)
- **Action:** Paste into the **Bounded Execution Console** and click **Run Command**:
  ```python
  python3 -c "import os, platform, sys; print('ARCH:', platform.machine(), 'CPUS:', os.cpu_count()); print('STDERR_DEMO', file=sys.stderr)"
  ```
- **Expected UI:** Status updates to `SUCCEEDED`, displaying:
  - `Exit code: 0`
  - `Duration: ~12–40 ms`
  - `stdout`: `ARCH: x86_64 CPUS: 1`
  - `stderr`: `STDERR_DEMO`
- *(Optional isolation highlight)* Show guest egress blocked (`socket` to `1.1.1.1` raises `OSError`) and zero host env secrets (`AF_VSOCK`-only guest).

### 4. View Lifecycle Events, Stop VM & Dashboard Metrics (1:40 – 2:15)
- **Action:** Point to the right-hand **Lifecycle Event Timeline**, then click **Stop VM**. Click **Dashboard** in the top bar without refreshing.
- **Expected UI:**
  - Timeline adds `vm.stopping` → `vm.stopped`; status becomes `STOPPED`.
  - Top bar quota updates automatically back to `Quota: 0/2 active VMs`.
  - `/dashboard` displays updated execution counters, `Recent MicroVMs`, and `VM Provisioning Latency` (`p50` / `p95`, `Runtime: firecracker`).

### 5. Demonstrate Compute Offline & Recovery (2:15 – 3:10)
- **Action (Side WSL2 Terminal):** Disconnect the compute agent cleanly:
  ```bash
  sudo systemctl stop lightningvm-host-agent
  ```
- **Wait ~35–40 seconds** for EC2 `reconciler_worker` to mark `local-kvm-node-01` stale/offline (`>30s` heartbeat timeout), then refresh `/dashboard` and attempt to launch a VM on `/vms`.
- **Expected UI:**
  - Public website and dashboard history stay live (`200 OK`).
  - Header badge switches to red **`Compute: Offline`** and banner reads: *"Compute Host Offline — ... new microVM launches require an online compute node (no silent mock fallback)."*
  - Trying to launch a VM displays crisp error: `No healthy compute host has sufficient available capacity (NO_CAPACITY_AVAILABLE)`.
- **Action (Recovery):** Start the agent back up:
  ```bash
  sudo systemctl start lightningvm-host-agent
  ```
- Refresh after ~10 seconds -> **`Compute: Online (1/1)`** returns cleanly and VM launches work again.

---

## Recording & Screenshot Checklist

### Screenshots Captured in Repository
- [`docs/screenshots/dashboard.png`](screenshots/dashboard.png) — Live Control Plane Overview (`Live (WebSocket)`, `Compute: Online (1/1)`, latency bars, VM history)
- [`docs/screenshots/vm-execution-console.png`](screenshots/vm-execution-console.png) — Live `READY` Firecracker VM (`Runtime: firecracker`), `stdout` / `stderr` / exit code `0` / duration `75 ms`, and Lifecycle Event Timeline

### How to Re-Record Locally (OBS / Windows Game Bar / Chrome)
1. Set display scaling to 100% (`1920×1080` or `1280×720`), open Chrome incognito on `https://lightningvm.duckdns.org` (`75%` screen width) and WSL2 terminal (`25%` width or quick alt-tab).
2. Capture screenshots to add if expanding further:
   - `login.png` (`/login`)
   - `api-keys.png` (`/api-keys` one-time key reveal)
   - `compute-offline.png` (`/dashboard` showing `Compute: Offline` banner + `503 NO_CAPACITY_AVAILABLE` alert)
   - `grafana-overview.png` (via `ssh -L 3000:127.0.0.1:3000 ubuntu@10.80.0.1`)
