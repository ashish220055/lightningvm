# Control Plane ↔ Host Agent & Guest Protocol Specification

> **Normative Contract (Milestone 4+):** Per [`implementation_plan.md` §3.5](../implementation_plan.md), host registration, heartbeats, and Host Agent commands are **private internal APIs**, separate from the public `/api/v1/` customer API.

---

## 1. Authentication & Security Boundary

- **Transport:** Private network / loopback / WireGuard / VPC TLS. Never expose Host Agent ports (`8090`) or Firecracker Unix sockets to the public internet.
- **Credential:** `Authorization: Bearer <HOST_AGENT_SHARED_TOKEN>` verified using constant-time comparison (`hmac.compare_digest`).
- **Rejection:** Public customer JWT access tokens and `lvm_...` customer API keys are **rejected** (`401`/`403`) on `/internal/hosts/*` and on all Host Agent endpoints.
- **Allowlists:** The Control Plane sends only approved `profile`, `image_name`, `image_version`, `kernel_digest`, and `rootfs_digest`. The Host Agent resolves local paths strictly from its trusted manifest and never accepts arbitrary host filesystem paths, kernel command lines, or raw Firecracker JSON from callers.

---

## 2. Control Plane Internal Host APIs (`/internal/hosts/*`)

### `POST /internal/hosts/register`
Registers a Host Agent on startup (or updates an existing host matching `agent_identity`) and marks it `online`.

Request:
```json
{
  "name": "kvm-node-01",
  "agent_identity": "host-agent-kvm-node-01",
  "total_vcpu": 8,
  "total_memory_mb": 16384,
  "firecracker_version": "v1.18.0",
  "kernel_version": "6.1.155"
}
```

Response (`200 OK`):
```json
{
  "host_id": "uuid",
  "name": "kvm-node-01",
  "agent_identity": "host-agent-kvm-node-01",
  "status": "online",
  "heartbeat_interval_seconds": 10
}
```

### `POST /internal/hosts/{host_id}/heartbeat`
Appends a row to `host_heartbeats` and updates `hosts.last_heartbeat_at`.

Request:
```json
{
  "available_vcpu": 6,
  "available_memory_mb": 14336,
  "running_vm_count": 2
}
```

Response (`200 OK`):
```json
{
  "status": "ok",
  "host_id": "uuid",
  "recorded_at": "2026-12-15T00:00:00Z"
}
```

### `POST /internal/hosts/{host_id}/reconcile`
Sent by the Host Agent after startup to align Control Plane `vms` records with locally active Firecracker VMs. Any non-terminal VM assigned to `host_id` that is no longer active on the host is transitioned to `failed` → `stopped` (with `failure_code = "HOST_VM_MISSING_ON_RECONCILE"`).

Request:
```json
{
  "active_host_vm_ids": ["fc-<vm_uuid>"]
}
```

Response (`200 OK`):
```json
{
  "host_id": "uuid",
  "reconciled_missing_vm_ids": ["uuid"]
}
```

### `GET /internal/hosts` and `POST /internal/hosts/{host_id}/status`
Lists registered compute hosts and their `reserved_vcpu` / `reserved_memory_mb` accounting, or transitions a host's status (`online`, `offline`, `draining`, `maintenance`). Draining hosts reject new VM placements while existing VMs remain accessible and cleanable.

---

## 3. Host Agent Private Management API (`http://<host-agent>:8090`)

### `GET /health` (unauthenticated health summary, no secrets)
Returns KVM, vsock, Firecracker binary, and approved image readiness:
```json
{
  "status": "ready",
  "kvm_available": true,
  "vhost_vsock_available": true,
  "firecracker_version": "Firecracker v1.18.0",
  "running_vm_count": 0
}
```

### `GET /metrics`
Prometheus text exposition (`host_agent_running_vms`, `host_agent_vm_starts_total`, `host_agent_vm_failures_total`, `host_agent_vm_boot_duration_seconds`).

### `GET /vms` (authenticated)
Lists active local Firecracker VMs tracked by the agent.

### `POST /vms` (authenticated, idempotent by `vm_id` / `request_id`)
Creates a restricted workspace, validates `kernel_digest` & `rootfs_digest` against the local approved image manifest, copies the rootfs into the VM workspace, renders a trusted Firecracker JSON config, starts `firecracker`, waits for the guest `vsock` readiness handshake, and returns:
```json
{
  "host_vm_id": "fc-<vm_uuid>",
  "status": "ready",
  "runtime_mode": "firecracker",
  "is_simulated": false
}
```

### `DELETE /vms/{host_vm_id}` (authenticated, idempotent)
Terminates the Firecracker process (`SIGTERM` → `SIGKILL` fallback), removes API/vsock sockets and the VM workspace directory, and returns:
```json
{
  "host_vm_id": "fc-<vm_uuid>",
  "cleaned_up": true
}
```

### `POST /vms/{host_vm_id}/executions` (authenticated)
Forwards a bounded command execution request to the guest agent over `<workspace>/vsock.sock`:
```json
{
  "execution_id": "uuid",
  "command": "python3 -c \"print(1 + 1)\"",
  "timeout_seconds": 10,
  "max_output_bytes": 65536
}
```
Response (`200 OK`):
```json
{
  "status": "succeeded",
  "exit_code": 0,
  "stdout": "2\n",
  "stderr": "",
  "duration_ms": 18,
  "truncated": false
}
```

### `POST /vms/{host_vm_id}/executions/{execution_id}/cancel` (authenticated)
Requests immediate process-group cancellation of an in-flight guest execution over vsock.

---

## 4. Guest Readiness & Execution Protocol (`AF_VSOCK` Port `5050`)

Inside each microVM, `guest_agent.py` listens on `AF_VSOCK` (`VMADDR_CID_ANY`, port `5050`).
From the host, the Host Agent connects to Firecracker's Unix domain vsock socket (`<workspace>/vsock.sock`) and performs Firecracker's standard host-initiated vsock handshake:
1. Host sends `CONNECT 5050\n` and reads `OK <port>\n`.
2. Host sends one bounded JSON line:
   - Readiness ping: `{"type": "ping"}\n` → `{"status": "ready", "agent_version": "0.2.0"}\n`.
   - Command execution: `{"type": "exec", "execution_id": "...", "command": "...", "timeout_seconds": 10, "max_output_bytes": 65536}\n` → `{"status": "succeeded"|"failed"|"timed_out"|"cancelled", "exit_code": 0, "stdout": "...", "stderr": "...", "duration_ms": 18, "truncated": false}\n`.
   - Cancellation: `{"type": "cancel", "execution_id": "..."}\n` → `{"status": "cancelled"|"not_found", "found": true|false}\n`.
