# Ubuntu 24.04 LTS / KVM Compute Host Setup Runbook

This runbook documents how to prepare an **Ubuntu 24.04 LTS (`x86_64`)** machine to act as a LightningVM Firecracker compute host.

> **Security Principle:** Do not run Firecracker as `root` merely to simplify permissions. The Host Agent runs under a dedicated unprivileged service account (`lightningvm-agent`) granted only the minimum required access to `/dev/kvm`, `/dev/vhost-vsock`, approved read-only images, and restricted per-VM workspaces.

---

## 1. Verify Hardware Virtualization and Kernel Support

On the compute host (or WSL2 Ubuntu 24.04 for local Firecracker testing):

```bash
uname -m                              # Must be x86_64
grep -E 'vmx|svm' /proc/cpuinfo | head -n 1
ls -la /dev/kvm                       # Must exist (crw-rw---- root kvm)
ls -la /dev/vhost-vsock               # Must exist for vsock guest readiness & execution
```

If `/dev/kvm` is missing on a cloud VPS, the provider does not expose nested virtualization/KVM; choose a bare-metal or KVM-enabled instance before proceeding.

---

## 2. Install System Prerequisites

```bash
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
  ca-certificates curl e2fsprogs iproute2 iptables jq python3.12 python3.12-venv tar
```

---

## 3. Install Pinned Firecracker Release

Use the repository installer script, which downloads Firecracker `v1.18.0` (`x86_64`) and verifies its SHA-256 digest before installing into `/usr/local/bin`:

```bash
sudo bash infra/scripts/install_firecracker.sh
firecracker --version
```

---

## 4. Create Dedicated Service Account & Restricted Directories

Create a non-login system user `lightningvm-agent` and add it to the `kvm` group so it can open `/dev/kvm` and `/dev/vhost-vsock` without running as `root`:

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin lightningvm-agent
sudo usermod -aG kvm lightningvm-agent

sudo mkdir -p /var/lib/lightningvm/images /var/lib/lightningvm/workspaces /etc/lightningvm /etc/lightningvm/tls
sudo chown root:lightningvm-agent /var/lib/lightningvm/images /etc/lightningvm/tls
sudo chmod 0750 /var/lib/lightningvm/images /etc/lightningvm/tls
sudo chown lightningvm-agent:lightningvm-agent /var/lib/lightningvm/workspaces
sudo chmod 0700 /var/lib/lightningvm/workspaces
```

Each VM workspace created under `/var/lib/lightningvm/workspaces/<vm_id>` uses `0700` permissions owned by `lightningvm-agent`.

---

## 5. Build and Install Approved Guest Images

Build the reproducible kernel and `python-slim-v1` ext4 rootfs image:

```bash
bash images/scripts/build_guest_image.sh /var/lib/lightningvm/images
```

Verify the generated `/var/lib/lightningvm/images/manifest.json` digests match the approved `vm_images` records in PostgreSQL.

---

## 6. Network & Socket Isolation Rules

1. **Private Host Agent Port (`8090`):** Bind the Host Agent strictly to a private management IP (`127.0.0.1` for local dev or WireGuard/VPC IP in deployment) and block port `8090` from the public internet via UFW/firewalld/security groups.
2. **Firecracker API & vsock Sockets:** Stored inside `/var/lib/lightningvm/workspaces/<vm_id>/` (`0700`), never exposed over TCP or public networks.
3. **Guest Networking Isolation (v1):** Guest VMs boot with **no host directory mounts**, **no cloud metadata/credentials**, and **no guest-to-host or guest-to-guest network interfaces** (vsock-only guest communication in v1).

---

## 7. Configure and Start the Systemd Service

Install `host-agent/` into `/opt/lightningvm/host-agent/.venv`, configure `/etc/lightningvm/host-agent.env` (`0600` owned by `lightningvm-agent`), and enable the service:

```bash
sudo cp host-agent/systemd/lightningvm-host-agent.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now lightningvm-host-agent
sudo systemctl status lightningvm-host-agent
```

Check Host Agent health locally:

```bash
curl -s http://127.0.0.1:8090/health | jq .
```

---

## 8. WSL2 Local Testing Notes

On Windows 11 with WSL2 Ubuntu 24.04 (`6.x` kernel) where `/dev/kvm` and `/dev/vhost-vsock` are exposed:
- Add your WSL user to the `kvm` group (`sudo usermod -aG kvm $USER` and restart WSL with `wsl --shutdown`).
- You can run `host-agent` directly as your user against a local workspace directory (e.g. `/tmp/lightningvm-workspaces`) to run the real Firecracker integration tests without modifying host systemd configuration.
- Local WSL2 verification validates Firecracker boot, vsock readiness, and cleanup behavior; it is **not** a substitute for hardening a dedicated production Linux/KVM server.
