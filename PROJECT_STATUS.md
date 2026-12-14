# LightningVM — Project Status

- **Current completed milestone:** Milestone 4 — Real Firecracker host (implemented & unit-tested; live KVM boot test ready pending `kvm` group permission on WSL2)
- **Current project state:**
  - Control Plane (`backend/`) supports Milestone 1–3 APIs plus Milestone 4 internal Host Agent APIs (`/internal/hosts/register`, `/heartbeat`, `/reconcile`), `HostAgentClient`, and `FirecrackerRuntimeAdapter` (`VM_RUNTIME=firecracker`).
  - Host Agent (`host-agent/`), guest vsock readiness daemon (`guest-agent/src/guest_agent.py`), pinned Firecracker `v1.18.0` installer (`infra/scripts/install_firecracker.sh`), and reproducible guest image builder (`images/scripts/build_guest_image.sh`) are implemented.
  - Inside WSL2 Ubuntu 24.04, `firecracker v1.18.0` is installed in `~/.local/bin/` and `vmlinux-6.1.155` + `python-slim-v1.ext4` + `manifest.json` are built in `~/.local/share/lightningvm/images/`.
- **Implemented features:**
  - `docs/runbooks/ubuntu-kvm-host-setup.md`, `docs/host_agent_protocol.md`, `images/README.md`.
  - `infra/scripts/install_firecracker.sh`, `images/scripts/build_guest_image.sh`, `guest-agent/src/guest_agent.py`.
  - `backend/app/modules/hosts/`, `backend/app/integrations/host_agent_client.py`, `backend/app/integrations/firecracker_runtime.py`.
  - `host-agent/app/` (`config.py`, `kvm.py`, `metrics.py`, `firecracker.py`, `control_plane_client.py`, `main.py`) and `host-agent/systemd/lightningvm-host-agent.service`.
- **Important architectural decisions:**
  - Private Control Plane ↔ Host Agent routes live under `/internal/hosts/*` (separate from `/api/v1/` public APIs) and require `HOST_AGENT_SHARED_TOKEN` via constant-time Bearer check.
  - Firecracker microVMs in v1 boot with zero host directory mounts and zero guest-to-host/guest-to-guest network interfaces, communicating solely via `AF_VSOCK` (`uds_path` inside `0700` per-VM workspace).
- **Database migration status:** `0002_seed_profiles_and_images` applied at `head`; `alembic check` passes.
- **Test status:**
  - `backend`: `ruff check`, `ruff format --check`, and `pytest -v` → **98 passed**.
  - `host-agent` (WSL2 Ubuntu 24.04): `ruff check`, `ruff format --check`, and `pytest -v -rs` → **4 passed** (fake Firecracker subprocess + Unix socket vsock handshake + crash cleanup + startup reconciliation), **1 skipped** (`test_real_firecracker_boot_readiness_and_repeated_cleanup` skipped because user `ashis` is not yet in the `kvm` group for `/dev/kvm` and `/dev/vhost-vsock`).
- **Current Git branch and latest commit:** Branch `main` (merged from `feat/milestone-4-firecracker-host`); see `git log -n 6`.
- **Known bugs and blockers:**
  - Live `/dev/kvm` Firecracker test (`host-agent/tests/test_firecracker_kvm.py`) has not been executed yet because `/dev/kvm` and `/dev/vhost-vsock` are `crw-rw---- root:kvm` and WSL user `ashis` needs `sudo usermod -aG kvm $USER` + `wsl --shutdown`.
- **Exact next milestone:** Verify live `/dev/kvm` Firecracker boot in WSL2 (after `kvm` group access), then **Milestone 5 — Guest execution** (`POST /api/v1/vms/{vm_id}/executions`, `GET /api/v1/executions/{id}`, `POST /api/v1/executions/{id}/cancel`, extending `guest_agent.py` vsock protocol with bounded command execution, timeouts, cancellation, and output truncation).
- **Instructions for resuming work:**
  1. Read `ANTIGRAVITY_INSTRUCTIONS.md`, `architecture.md`, `database_design.md`, `implementation_plan.md`, `PROJECT_STATUS.md`, and `docs/DEVELOPMENT_LOG.md`.
  2. Verify `/dev/kvm` live test status (`pytest -m kvm -v` in WSL2 `host-agent/`).
  3. Inspect `implementation_plan.md` Milestone 5 and present the Milestone 5 implementation plan before coding.
