# LightningVM --- Implementation Plan Source of Truth

**Status:** Implementation baseline v1.0\
**Rule:** Complete milestones in order. Do not start performance tuning
before the end-to-end functional path and cleanup are reliable.

## 1. Delivery definition

The project is complete when a reviewer can: 1. Open a public HTTPS
demo. 2. Register or sign in using a demo account. 3. Create a microVM
using a documented profile. 4. Watch provisioning status change to
ready. 5. Execute a bounded command such as `python3 -c "print(1 + 1)"`.
6. See stdout, stderr, exit code and execution duration. 7. Stop/delete
the VM. 8. Inspect VM history and latency metrics. 9. Read the public
GitHub repository, architecture docs, deployment guide and benchmark
report.

The demo must use a real Firecracker microVM on a KVM host. A mock
adapter is acceptable for local API development and CI, but must be
clearly labelled and must not be presented as the live demo runtime.

## 2. Repository layout

``` text
lightningvm/
  README.md
  architecture.md
  database_design.md
  implementation_plan.md
  CHANGELOG.md
  .env.example
  .gitignore
  backend/
    app/
    tests/
    Dockerfile
    pyproject.toml
  frontend/
    src/
    public/
    package.json
  host-agent/
    app/
    tests/
    pyproject.toml
    systemd/
  guest-agent/
    src/
    build/
  images/
    README.md
    scripts/
  infra/
    docker-compose.yml
    prometheus/
    grafana/
    scripts/
    deploy/
  benchmarks/
    scripts/
    reports/
  docs/
    adr/
    runbooks/
    threat-model.md
  .github/
    workflows/
```

## 3. API contract

Prefix: `/api/v1` for all application and business API endpoints (root-level
unauthenticated infrastructure endpoints `/health/live`, `/health/ready`,
and `/metrics` live outside `/api/v1/`)\
Content type: JSON\
Authentication: - Browser endpoints use a short-lived JWT access
token. - Programmatic endpoints accept
`Authorization: Bearer <API_KEY>`. - Never put API keys in URLs or logs.

All errors use a consistent envelope:

``` json
{
  "error": {
    "code": "VM_PROFILE_NOT_FOUND",
    "message": "The requested VM profile is unavailable",
    "request_id": "uuid"
  }
}
```

### 3.1 Authentication and account

  Method   Path                   Purpose
  -------- ---------------------- -------------------------------
  POST     `/auth/register`       Create account
  POST     `/auth/login`          Obtain access token
  POST     `/auth/refresh`        Refresh session
  POST     `/auth/logout`         Revoke session
  GET      `/users/me`            Current user
  GET      `/api-keys`            List key metadata
  POST     `/api-keys`            Create key; show raw key once
  DELETE   `/api-keys/{key_id}`   Revoke key

### 3.2 Profiles and images

  Method   Path             Purpose
  -------- ---------------- -----------------------
  GET      `/vm-profiles`   List enabled profiles
  GET      `/vm-images`     List enabled images

Clients select an identifier from these lists. They cannot submit host
filesystem paths, kernel arguments, raw Firecracker configuration or
arbitrary networking settings.

### 3.3 VM lifecycle

#### `POST /vms`

Headers: - `Authorization: Bearer <API_KEY>` -
`Idempotency-Key: <unique-client-generated-value>`

Request:

``` json
{
  "profile": "small",
  "image": "python-slim-v1",
  "ttl_seconds": 600
}
```

Response: `202 Accepted`

``` json
{
  "id": "uuid",
  "status": "queued",
  "status_url": "/api/v1/vms/uuid",
  "created_at": "2026-01-01T00:00:00Z"
}
```

Rules: - Validate profile/image allowlists. - Enforce per-user
concurrent VM quota and TTL bounds. - Same idempotency key and same
request returns the original VM. - Same idempotency key with a different
request returns `409 IDEMPOTENCY_CONFLICT`. - The API returns accepted
status, not a false claim that the VM is ready.

#### Other lifecycle endpoints

  Method   Path                    Purpose
  -------- ----------------------- --------------------------------------
  GET      `/vms`                  List caller's VMs; cursor pagination
  GET      `/vms/{vm_id}`          Get VM state and timestamps
  DELETE   `/vms/{vm_id}`          Request stop/delete; `202 Accepted`
  GET      `/vms/{vm_id}/events`   Lifecycle event history

A user can only access their own VM. Admin access is explicit and
audited.

### 3.4 Execution

#### `POST /vms/{vm_id}/executions`

Request:

``` json
{
  "command": "python3 -c \"print(1 + 1)\"",
  "timeout_seconds": 10
}
```

Response: `202 Accepted` with execution ID and status URL.

  Method   Path                                  Purpose
  -------- ------------------------------------- --------------------------
  POST     `/vms/{vm_id}/executions`             Submit bounded execution
  GET      `/executions/{execution_id}`          Get execution result
  POST     `/executions/{execution_id}/cancel`   Request cancellation

Limits: - Maximum command/script payload size is configured
server-side. - Timeout cannot exceed the selected VM profile limit. -
stdout and stderr are truncated at a fixed documented byte limit. - Only
the owning user may execute in a VM. - VM must be `ready`. - Guest
execution uses the guest-agent protocol, not a shell on the host.

### 3.5 Metrics and health

Root-level unauthenticated infrastructure endpoints (separate from `/api/v1/`):

  -----------------------------------------------------------------------
  Method                  Path                    Purpose
  ----------------------- ----------------------- -----------------------
  GET                     `/health/live`          Process liveness (no
                                                  external dependencies)

  GET                     `/health/ready`         PostgreSQL and Redis
                                                  readiness

  GET                     `/metrics`              Prometheus scrape
  -----------------------------------------------------------------------

Versioned business summary endpoint (under `/api/v1/`):

  -----------------------------------------------------------------------
  Method                  Path                       Purpose
  ----------------------- -------------------------- --------------------
  GET                     `/api/v1/dashboard/summary` User-visible
                                                     aggregate counts
                                                     and latency
  -----------------------------------------------------------------------

Infrastructure endpoints must not require JWT authentication and must
never expose credentials, internal hostnames, or secrets.

Host registration/heartbeat and host-agent commands are private
control-plane APIs, not public customer APIs. Their exact payload
schemas must be defined in code and documented before host-agent
integration.

## 4. Backend modules and tasks

### Auth

-   Registration, login, refresh and logout.
-   Password hashing and JWT validation.
-   API key creation, one-time display, hashing and revocation.
-   Rate limiting and audit events.

### Users and quotas

-   Account status.
-   Per-user concurrent VM limit.
-   Per-user maximum TTL and execution limits.
-   Ownership checks on every VM and execution query.

### Profiles and images

-   Seed approved profiles.
-   Register immutable image metadata.
-   Reject disabled or unknown image/profile identifiers.

### VM lifecycle

-   State machine validation.
-   Idempotent create/delete.
-   Persist state transitions and VM events.
-   Expiry worker.
-   Reconciliation worker.

### Scheduler

-   Host heartbeat freshness.
-   Capacity calculation.
-   Atomic resource reservation.
-   Least-loaded placement.
-   Reservation rollback/release.

### Host-agent client

-   Authenticated private communication (WireGuard + HTTPS + mTLS,
    per-host revocable credentials, and HMAC-SHA256 request signing; see
    [ADR-0001](docs/adr/0001-secure-control-plane-host-agent-channel.md)).
-   Request IDs (`X-Request-ID`), nonce replay protection, and durable
    execution idempotency (PostgreSQL + Host Agent SQLite WAL).
-   Bounded timeouts and retry policy with pre-retry reconciliation.
-   Structured error mapping.
-   Agent health monitoring.

### Execution

-   Ownership and ready-state checks.
-   Bounded payload and timeout.
-   Guest-agent request/response protocol.
-   Store bounded result and duration.
-   Cancellation and timeout handling.

### Dashboard

-   Authentication and API-key management.
-   VM list and detail.
-   Create VM form using available profiles.
-   Live status via WebSocket; polling fallback.
-   Execution console with output and exit status.
-   Latency, usage, and live compute host online/offline status (`compute_hosts_online` / `compute_hosts_total` on `GET /api/v1/dashboard/summary`).
-   Clear warning banners when compute nodes are offline or when using mock runtime.

## 5. Host-agent tasks

1.  Install and pin Firecracker on Ubuntu 24.04 KVM host.
2.  Verify `/dev/kvm` access and required kernel support.
3.  Create a dedicated service user and restricted workspace.
4.  Implement agent identity and authenticated control-plane connection.
5.  Implement heartbeat and host capacity reporting.
6.  Validate profile/image IDs against local allowlists.
7.  Create per-VM workspace and Firecracker config from trusted
    templates.
8.  Launch and monitor Firecracker.
9.  Wait for guest-agent readiness.
10. Implement bounded guest execution through vsock.
11. Implement stop, cleanup and idempotent retry.
12. Implement startup reconciliation after agent restart.
13. Export health and metrics.
14. Add integration tests on a real KVM host.

Do not run Firecracker as root merely to simplify permissions. Document
the exact privilege model and test it.

## 6. Milestones

### Milestone 0 --- Repository and contracts

Deliver: - GitHub repository. - Three source-of-truth documents. -
README skeleton. - `.env.example`, `.gitignore`, branch and commit
conventions. - ADR template. - Initial GitHub Actions lint/test
workflow.

Acceptance: - Fresh clone instructions are clear. - No secrets are
committed. - Documents agree on names, states, API prefix and
technology.

### Milestone 1 --- Local control-plane foundation

Deliver: - FastAPI app. - PostgreSQL and Redis via Docker Compose. -
SQLAlchemy models and Alembic migrations. - Structured logging and
configuration. - Health endpoints.

Tests: - App startup. - DB connection. - Redis connection. - Migration
up/down. - Health readiness behavior.

### Milestone 2 --- Authentication, keys and quotas

Deliver: - Register/login/refresh/logout. - API key
create/list/revoke. - Password hashing. - User ownership dependencies. -
Rate limiting and basic quotas.

Tests: - Valid/invalid credentials. - Expired/revoked API key. - Key
never stored in plaintext. - Cross-user access denied. - Quota
enforcement.

### Milestone 3 --- VM lifecycle using a mock runtime

Deliver: - Profiles and image metadata. - VM create/get/list/delete
APIs. - State machine and events. - Idempotency. - Mock host-agent
adapter for local development and CI.

Tests: - Every allowed state transition. - Invalid transition
rejected. - Duplicate create is idempotent. - Conflicting idempotency
request returns 409. - User cannot access another user's VM. - Failure
and cleanup paths.

The mock runtime is a development tool only. It is not the final product
runtime.

### Milestone 4 --- Real Firecracker host

Deliver: - Ubuntu/KVM host setup runbook. - Pinned Firecracker
installation. - Reproducible guest kernel/rootfs image. - Host Agent
service. - Host heartbeat and registration. - Real create/start/stop
lifecycle. - Guest readiness handshake.

Tests: - KVM capability check. - Guest boots from approved image. -
Agent restart reconciliation. - Firecracker process crash handling. -
Resource cleanup after failure. - Repeated create/delete cycles do not
leak resources.

### Milestone 5 --- Guest execution

Deliver: - Guest agent and vsock protocol. - Execute bounded
command/script. - Return stdout, stderr, exit code and duration. -
Timeout/cancel behavior. - Output truncation and request-size limits.

Tests: - Successful command. - Non-zero exit. - Timeout. - Oversized
request/output. - VM stopped during execution. - Guest agent
unavailable. - Cross-VM and cross-user access denied.

### Milestone 6 --- Scheduler and multi-VM capacity

Deliver: - Host capacity accounting. - Least-loaded scheduler. - Atomic
reservations. - Concurrent provisioning. - Host draining and offline
behavior. - Expiry and reconciliation workers.

Tests: - Two concurrent requests cannot over-reserve the same
capacity. - Offline host not selected. - Failed provisioning releases
capacity. - Delete releases capacity once. - Orphaned VM is detected and
cleaned up.

### Milestone 7 --- Frontend and live demo experience

Deliver: - Login/register. - Dashboard summary. - VM creation and
lifecycle table. - VM detail page and event timeline. - Execution
console. - API key management. - Latency chart. - WebSocket updates with
polling fallback. - Responsive layout and empty/error/loading states.

Tests: - Main user journey end-to-end. - Unauthorized routes. - API
errors shown clearly. - WebSocket reconnect/polling fallback. - No
mock-runtime label hidden when mock mode is active.

### Milestone 8 --- Performance, security and public deployment

Deliver: - Prewarmed VM pool. - Snapshot/restore experiment after pool
correctness. - Benchmark scripts and report. - Threat model and security
runbook. - Public frontend/API deployment. - Dedicated KVM compute
host. - TLS, domain, logs, backups and health checks. - Demo account
with strict quotas.

Acceptance: - Public URL works from a clean browser. - Real Firecracker
runtime is confirmed in the demo. - User can create, execute and delete
a VM. - No public access to Firecracker socket or host-agent admin
interface. - Benchmark reports cold, warm and snapshot modes
separately. - 500ms claim is made only if measured and reproducible
under stated conditions.

## 7. Testing strategy

### Unit tests

-   State machine.
-   Quota checks.
-   Idempotency.
-   Profile validation.
-   Scheduler selection.
-   Capacity accounting.
-   API key hashing/verification.
-   Execution limit validation.

### Integration tests

-   PostgreSQL repositories and migrations.
-   Redis locks and rate limits.
-   API-to-agent client with a fake agent.
-   Agent-to-Firecracker lifecycle on KVM host.
-   Guest-agent execution protocol.
-   Expiry and reconciliation.

### End-to-end tests

-   Register → login → create key.
-   Create VM → wait ready → execute → inspect result → delete.
-   Quota exceeded.
-   Host offline.
-   Provisioning failure and cleanup.
-   User A cannot access User B's VM.

### Performance tests

Record: - API acceptance latency. - Provisioning ready latency. - Guest
execution latency. - Concurrent request throughput. - Host CPU/memory
consumption. - VM startup failure rate.

Use at least 100 samples for an initial useful report; use more for
stable percentile claims. Record hardware, software versions and
workload. Report p50/p95/p99 and sample count. Do not compare runs with
different hardware or profiles as if they were equivalent.

### Security tests

-   API key leakage checks.
-   Authentication and ownership bypass tests.
-   Payload and output limits.
-   Command timeout enforcement.
-   Guest network isolation checks.
-   Host path and configuration injection attempts.
-   Agent authentication and replay/idempotency behavior.
-   Cleanup after malicious or crashed guest process.

## 8. GitHub workflow and commit discipline

Use a public repository unless there is a reason to keep it private.
Keep secrets, private host addresses, credentials, API keys and
production environment files out of Git.

Suggested branches: - `main`: stable, deployable. - `feat/<short-name>`:
focused feature branches. - `fix/<short-name>`: focused fixes. -
`docs/<short-name>`: documentation changes.

Commit after each coherent, tested unit of work. Do not make one giant
commit at the end.

Suggested commit sequence:

``` text
chore: initialize LightningVM repository
docs: add architecture and database source of truth
docs: add implementation plan and ADR template
chore: add backend scaffold and local compose stack
feat: add database models and initial migrations
feat: implement authentication and API keys
feat: add VM profile and image registry
feat: implement VM lifecycle state machine
feat: add mock runtime adapter
feat: add scheduler and host capacity reservations
feat: add authenticated host agent
feat: integrate Firecracker VM lifecycle
feat: add guest agent execution protocol
feat: implement bounded command execution
feat: add expiry and reconciliation workers
feat: build VM dashboard and execution console
feat: add metrics and benchmark tooling
test: add end-to-end provisioning workflow
docs: add deployment and security runbooks
ci: add lint test and build workflows
```

Commit messages should describe the change, not claim completion of
untested work. Every commit should build or have a clear reason why an
intermediate commit does not.

Before merging: - Format and lint. - Run unit tests. - Run relevant
integration tests. - Build frontend and backend. - Review migration. -
Check for secrets. - Update docs if contracts changed.

GitHub Actions should run backend lint/tests, frontend lint/build,
migration checks where practical, and container build checks. Real
Firecracker integration tests run on a self-hosted KVM runner or the
dedicated test host, not on a generic runner without KVM.

## 9. Deployment and public link

A real public demo needs two distinct infrastructure roles:

1.  **Public control plane:** frontend, API, database and Redis.
2.  **Private compute plane:** Ubuntu/KVM host with Firecracker and Host
    Agent.

Deployment checklist: - Verify KVM support before provisioning the
compute host. - Pin Firecracker and guest image versions. - Configure
firewall and private agent communication. - Configure TLS and domain. -
Create a limited demo user. - Set low per-user VM concurrency and TTL. -
Add automatic cleanup and spending alerts. - Configure backups for
PostgreSQL. - Verify no host management port is publicly exposed. - Run
the full user journey from an external network.

A working public link cannot be produced by documentation alone. It
becomes real only after a suitable KVM host, domain and deployment
credentials are available and the deployment passes the end-to-end
checks.

## 10. Risks and mitigations

  -----------------------------------------------------------------------
  Risk                                Mitigation
  ----------------------------------- -----------------------------------
  VPS lacks KVM                       Verify `/dev/kvm` and provider
                                      policy before purchase

  Cold boot misses 500ms              Measure honestly; use prewarmed
                                      pool and evaluate snapshots

  VM leaks resources                  Idempotent cleanup and
                                      reconciliation

  Scheduler overcommits host          Transactional capacity reservations

  Guest compromises host              Firecracker/KVM, least privilege,
                                      network isolation, security review

  Agent disconnects                   Durable desired state and
                                      reconciliation

  Demo cost grows                     Quotas, TTL, auto-stop, alerts

  AI coding tools drift architecture  Treat these docs and API contracts
                                      as normative; require ADR for
                                      changes
  -----------------------------------------------------------------------

## 11. Definition of done for every feature

A feature is not done merely because code was generated.

It is done only when: - Its API/schema behavior is documented. - It has
tests. - It has been run in the intended environment. - Failure behavior
is understood. - Logs do not leak secrets. - The relevant
source-of-truth documents are updated if contracts changed. - A focused
Git commit exists. - The README or runbook explains how to operate it
where necessary.

## 12. Working with AI coding tools

At the start of every implementation session, provide: -
`architecture.md` - `database_design.md` - `implementation_plan.md` -
The current Git branch and latest commit. - The exact milestone/task
being implemented.

Instruction to the coding agent:

> These three documents are the source of truth. Do not redesign
> architecture, rename public APIs, change database relationships,
> replace technologies, or expand scope. First inspect the existing
> repository and identify the exact task. Implement only that task, add
> or update tests, run the relevant checks, and report changed files,
> commands run, test results and any deviation. If a crucial conflict is
> found, stop and propose an ADR instead of silently changing the
> design. Never claim a test, deployment or commit succeeded unless it
> actually did.

## 13. Immediate next steps

1.  Create the GitHub repository `lightningvm`.
2.  Add these three documents at the repository root.
3.  Commit them as the initial architecture baseline.
4.  Verify the chosen KVM host option before investing in Firecracker
    integration.
5.  Begin Milestone 0 and Milestone 1 only; do not build all modules in
    one AI-generated pass.
