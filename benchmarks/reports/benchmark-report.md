# LightningVM Performance Benchmark Report

> Recorded honestly against real `/dev/kvm` + Firecracker `v1.18.0` (in WSL2 Ubuntu 24.04) and the FastAPI Control Plane + PostgreSQL 16 + Redis 7 prewarmed pool. Cold boot, prewarmed checkout, and snapshot restore are measured and reported separately.

---

## 1. Test Environment

- **Compute Host (Real KVM):** `Linux-6.18.33.2-microsoft-standard-WSL2-x86_64-with-glibc2.39`, 16 vCPUs (`HP-Omen`)
- **Hypervisor:** `Firecracker v1.18.0` over `/dev/kvm` and `/dev/vhost-vsock`
- **Guest Image:** `python-slim-v1:1.0.0` (Linux `vmlinux-6.1.155`, Alpine Linux + Python 3.12 + `guest_agent.py` over `AF_VSOCK` port `5050`)
- **Profile:** `small` (`1 vCPU`, `256 MiB RAM`)
- **Benchmark Scripts:**
  - [`benchmarks/scripts/benchmark_kvm_firecracker.py`](../scripts/benchmark_kvm_firecracker.py)
  - [`benchmarks/scripts/benchmark_control_plane_pool.py`](../scripts/benchmark_control_plane_pool.py)
- **Raw JSON Outputs:**
  - [`benchmarks/reports/kvm-firecracker-results.json`](kvm-firecracker-results.json)
  - [`benchmarks/reports/control-plane-pool-results.json`](control-plane-pool-results.json)

---

## 2. Measured Latency Summary

| Mode / Operation | Samples | Failures | Min (ms) | p50 (ms) | p95 (ms) | p99 (ms) | Max (ms) | Meets <500ms Ready Target? |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **Firecracker `/dev/kvm` Cold Boot to Vsock Ready** | 100 | 0 | 1396.62 | **1471.10** | **1802.80** | 2212.58 | 2509.97 | **No** (WSL2 KVM + Alpine boot) |
| **Control Plane Prewarmed Pool Checkout (`POST /api/v1/vms` -> `ready`)** | 100 | 0 | 21.60 | **33.78** | **55.89** | 73.50 | 76.85 | **Yes** (PostgreSQL `SKIP LOCKED` + Redis) |
| **Firecracker `/snapshot/load` + Resume (Experimental)** | 25* | 0 | 22.70 | **25.35** | **33.22** | 35.69 | 36.33 | Experimental VMM resume only |
| **Guest Command Exec over `AF_VSOCK` (`python3 -c "print('bench')"`)** | 100 | 0 | 14.35 | **18.78** | **27.37** | 35.65 | 407.94 | N/A (execution latency) |
| **Firecracker VM Stop & Cleanup (`DELETE`)** | 100 | 0 | 43.28 | **76.99** | **82.57** | 100.70 | 126.44 | N/A (teardown latency) |
| **Control Plane Cold API Acceptance Only (`POST /api/v1/vms` -> `queued`)** | 100 | 0 | 20.22 | 26.19 | 34.08 | 57.42 | 89.58 | API accept only (excludes boot) |

\*Snapshot experiment notes:
- `snapshot_create_ms` took `376.42 ms` (`1` full `256 MiB` memory + vmstate snapshot).
- On the initial Milestone 8 run (`80cff91`), snapshot sample `0/25` failed (`24/25`) with `400 {"fault_message":"...VsockUnixBackend: Error binding to the host-side Unix socket: Address in use (os error 98)"}` because `benchmark_kvm_firecracker.py` did not unlink the source VM's `fc-src.vsock` socket before loading the first snapshot (whereas the per-iteration `finally:` cleanup unlinked it afterward so samples `1–24` succeeded). Fixing `vsock1.unlink(missing_ok=True)` in the source VM `finally:` block resulted in **25/25** successful sequential restores (`0` failures).
- **Production limitation:** Serial sequential snapshot restores reuse the same snapshot `vsock` socket and backing disk safely one at a time, whereas **concurrent** multi-VM snapshot cloning in production is NOT yet implemented and would require per-VM CoW/overlay drives and unique `vsock` UDS/CID rewiring. Prewarmed pooling (`prewarmed_vms`) remains the production `<500 ms` path.

---

## 3. Analysis & Conclusions

1. **Cold Boot Does Not Meet 500 ms Under Current Conditions:** Full cold boot on nested WSL2 `/dev/kvm` (`1471.10 ms` p50, `1802.80 ms` p95) is dominated by per-VM rootfs copy, kernel initialization, and Alpine user-space init before `guest_agent.py` binds `AF_VSOCK` port `5050`.
2. **Prewarmed Pool Meets the <500 ms Objective Reliably:** Claiming an already-booted microVM from `prewarmed_vms` via `SELECT ... FOR UPDATE SKIP LOCKED` reduces end-to-end API provisioning latency to `33.78 ms` p50 (`55.89 ms` p95) over 100 real PostgreSQL/Redis requests, while background replenisher workers absorb cold-boot latency asynchronously.
3. **Guest Execution Speed:** Once ready, running Python workloads over `AF_VSOCK` completes in `18.78 ms` p50 (`27.37 ms` p95) with bounded process-group isolation and clean `~77 ms` teardown.

---

## 4. Live Hybrid Public Benchmark (`https://lightningvm.duckdns.org` → AWS EC2 + WireGuard + Local KVM)

Measured during Stage 7 end-to-end verification across the live split hybrid topology (`ENABLE_PREWARMED_POOL=false`, cold-boot path, real Firecracker `v1.18.0`, zero mock fallback):

- **Public Control Plane:** AWS EC2 `t4g.small` (`Linux 7.0.0-1021-aws aarch64`, 2 vCPU, `1.8 GiB` RAM + `2 GiB` swap, Caddy HTTPS at `https://lightningvm.duckdns.org`)
- **Private Compute Node:** Local WSL2 Ubuntu 24.04 (`Linux 6.18.33.2-microsoft-standard-WSL2 x86_64`, `AMD Ryzen 7 7840HS`, 16 vCPU, `/dev/kvm`, `Firecracker v1.18.0`) connected over WireGuard (`10.80.0.1` ↔ `10.80.0.2`, ~280–290 ms WAN RTT) + mTLS + HMAC-SHA256
- **Guest Image / Profile:** `python-slim-v1:1.0.0` / `small` (`1` vCPU, `256` MiB RAM)

| Metric / Operation | Samples | Failures | Min (ms) | p50 (ms) | p95 (ms) | p99 (ms) | Max (ms) | Notes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **Client End-to-End Boot (`POST /api/v1/vms` → `ready`)** | 15 | 0 (`0.0%`) | 2874.67 | **2888.46** | **4331.64** | 6308.91 | 6803.23 | External HTTPS + WG polling RTT |
| **Server Provisioning (`ready_at - requested_at`)** | 15 | 0 (`0.0%`) | 2415.60 | **2498.57** | **3767.02** | 5682.50 | 6161.37 | Includes mTLS/WG round-trips + Firecracker boot |
| **Client End-to-End Execution (`POST .../executions` → `succeeded`)** | 15 | 0 (`0.0%`) | — | **1567.75** | **1586.98** | 1591.62 | — | Over HTTPS + WG + vsock |
| **Pure Guest Execution (`duration_ms`)** | 15 | 0 (`0.0%`) | — | **15.0** | **18.3** | 18.86 | — | Inside Firecracker guest over `AF_VSOCK` |

*Honesty note:* Cold-boot provisioning over the hybrid home-NAT ↔ AWS `ap-south-1` WireGuard link (`~2.50 s` server p50) adds ~1 second of WAN/TLS control-plane round-trips on top of raw local KVM cold boot (`~1.47 s` p50). Co-locating Role A and Role B on the same LAN/datacenter or enabling `PREWARMED_POOL_SIZE>=2` eliminates WAN cold-boot overhead.
