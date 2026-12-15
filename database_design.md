# LightningVM --- Database Design Source of Truth

**Status:** Database baseline v1.0\
**Database:** PostgreSQL\
**ORM:** SQLAlchemy 2.x async\
**Migrations:** Alembic

> PostgreSQL is the durable source of truth for users, API keys, VM
> lifecycle, host assignments, executions and audit events. Redis is
> only for ephemeral coordination and caching.

## 1. Design principles

-   Use UUID primary keys for externally addressable entities.
-   Use `TIMESTAMPTZ` for all timestamps and store UTC.
-   Use explicit status columns and enforce valid values.
-   Store secrets only as hashes.
-   Use foreign keys and database constraints for durable invariants.
-   Use JSONB only for bounded metadata that is not central to
    relational queries.
-   Do not store command output without strict size limits.
-   Do not persist transient locks in PostgreSQL.
-   All schema changes must be Alembic migrations committed to Git.

## 2. ER diagram

``` mermaid
erDiagram
    USERS ||--o{ API_KEYS : owns
    USERS ||--o{ VMS : creates
    USERS ||--o{ EXECUTIONS : submits
    VM_PROFILES ||--o{ VMS : configures
    VM_IMAGES ||--o{ VMS : boots
    HOSTS ||--o{ VMS : runs
    VMS ||--o{ EXECUTIONS : contains
    USERS ||--o{ AUDIT_LOGS : performs
    HOSTS ||--o{ HOST_HEARTBEATS : reports
    VMS ||--o{ VM_EVENTS : emits

    USERS {
      uuid id PK
      varchar email UK
      varchar password_hash
      varchar role
      varchar status
      timestamptz created_at
    }
    API_KEYS {
      uuid id PK
      uuid user_id FK
      varchar name
      varchar key_prefix
      varchar key_hash
      timestamptz expires_at
      timestamptz revoked_at
    }
    VM_PROFILES {
      uuid id PK
      varchar name UK
      int vcpu
      int memory_mb
      int disk_mb
      int max_runtime_seconds
      boolean enabled
    }
    VM_IMAGES {
      uuid id PK
      varchar name
      varchar version
      varchar kernel_digest
      varchar rootfs_digest
      boolean enabled
    }
    HOSTS {
      uuid id PK
      varchar name UK
      varchar status
      int total_vcpu
      bigint total_memory_mb
      int reserved_vcpu
      bigint reserved_memory_mb
      timestamptz last_heartbeat_at
    }
    VMS {
      uuid id PK
      uuid user_id FK
      uuid profile_id FK
      uuid image_id FK
      uuid host_id FK
      varchar status
      varchar idempotency_key
      timestamptz created_at
      timestamptz ready_at
      timestamptz stopped_at
      timestamptz expires_at
    }
    EXECUTIONS {
      uuid id PK
      uuid vm_id FK
      uuid user_id FK
      varchar status
      text command
      int exit_code
      text stdout
      text stderr
      int duration_ms
      timestamptz created_at
      timestamptz completed_at
    }
    HOST_HEARTBEATS {
      uuid id PK
      uuid host_id FK
      int available_vcpu
      bigint available_memory_mb
      int running_vm_count
      timestamptz reported_at
    }
    VM_EVENTS {
      uuid id PK
      uuid vm_id FK
      varchar event_type
      varchar from_status
      varchar to_status
      jsonb details
      timestamptz created_at
    }
    AUDIT_LOGS {
      uuid id PK
      uuid user_id FK
      varchar action
      varchar resource_type
      uuid resource_id
      jsonb details
      inet source_ip
      timestamptz created_at
    }
```

## 3. Tables and columns

### 3.1 `users`

  -----------------------------------------------------------------------
  Column                  Type                    Rules
  ----------------------- ----------------------- -----------------------
  id                      UUID                    PK

  email                   VARCHAR(320)            NOT NULL, unique,
                                                  normalized lowercase

  password_hash           TEXT                    NOT NULL

  role                    VARCHAR(30)             NOT NULL, default
                                                  `user`

  status                  VARCHAR(20)             NOT NULL, default
                                                  `active`; `active`,
                                                  `suspended`

  created_at              TIMESTAMPTZ             NOT NULL, default now()

  updated_at              TIMESTAMPTZ             NOT NULL, default now()
  -----------------------------------------------------------------------

Do not store plaintext passwords. Use a modern password hashing scheme
such as Argon2id.

### 3.2 `api_keys`

  Column         Type           Rules
  -------------- -------------- ------------------------------------------
  id             UUID           PK
  user_id        UUID           FK users.id, NOT NULL, ON DELETE CASCADE
  name           VARCHAR(100)   NOT NULL
  key_prefix     VARCHAR(16)    NOT NULL
  key_hash       TEXT           NOT NULL, unique
  last_used_at   TIMESTAMPTZ    nullable
  expires_at     TIMESTAMPTZ    nullable
  revoked_at     TIMESTAMPTZ    nullable
  created_at     TIMESTAMPTZ    NOT NULL, default now()

The raw API key is shown once at creation and never stored. Hash with a
server-side pepper and a cryptographic hash suitable for high-entropy
tokens. Prefix supports safe identification in the dashboard.

### 3.3 `vm_profiles`

Profiles are server-managed resource presets. Users cannot choose
arbitrary host-level settings.

  Column                  Type          Rules
  ----------------------- ------------- ------------------------
  id                      UUID          PK
  name                    VARCHAR(50)   NOT NULL, unique
  vcpu                    SMALLINT      NOT NULL, \> 0
  memory_mb               INTEGER       NOT NULL, \> 0
  disk_mb                 INTEGER       NOT NULL, \> 0
  max_runtime_seconds     INTEGER       NOT NULL, \> 0
  max_execution_seconds   INTEGER       NOT NULL, \> 0
  enabled                 BOOLEAN       NOT NULL, default true
  created_at              TIMESTAMPTZ   NOT NULL

Seed a small set of profiles, for example `small` and `medium`, only
after validating what the demo host can safely support.

### 3.4 `vm_images`

  Column          Type           Rules
  --------------- -------------- ------------------------
  id              UUID           PK
  name            VARCHAR(100)   NOT NULL
  version         VARCHAR(50)    NOT NULL
  kernel_digest   VARCHAR(128)   NOT NULL
  rootfs_digest   VARCHAR(128)   NOT NULL
  architecture    VARCHAR(30)    NOT NULL
  enabled         BOOLEAN        NOT NULL, default true
  created_at      TIMESTAMPTZ    NOT NULL

Unique constraint: `(name, version)`. Digests identify immutable
artifacts. Never accept an arbitrary rootfs path from an API caller.

### 3.5 `hosts`

  -----------------------------------------------------------------------
  Column                  Type                    Rules
  ----------------------- ----------------------- -----------------------
  id                      UUID                    PK

  name                    VARCHAR(100)            NOT NULL, unique

  agent_identity          VARCHAR(100)            NOT NULL, unique

  status                  VARCHAR(20)             NOT NULL; `online`,
                                                  `offline`, `draining`,
                                                  `maintenance`

  total_vcpu              INTEGER                 NOT NULL, \> 0

  total_memory_mb         BIGINT                  NOT NULL, \> 0

  reserved_vcpu           INTEGER                 NOT NULL, default 0,
                                                  \>= 0

  reserved_memory_mb      BIGINT                  NOT NULL, default 0,
                                                  \>= 0

  firecracker_version     VARCHAR(50)             nullable

  kernel_version          VARCHAR(100)            nullable

  last_heartbeat_at       TIMESTAMPTZ             nullable

  created_at              TIMESTAMPTZ             NOT NULL

  updated_at              TIMESTAMPTZ             NOT NULL
  -----------------------------------------------------------------------

Capacity must never be reserved beyond host totals. Use a transaction
and row-level locking for reservation. Host status and heartbeat
freshness both determine eligibility.

### 3.6 `vms`

  Column                    Type           Rules
  ------------------------- -------------- ---------------------------------------
  id                        UUID           PK
  user_id                   UUID           FK users.id, NOT NULL
  profile_id                UUID           FK vm_profiles.id, NOT NULL
  image_id                  UUID           FK vm_images.id, NOT NULL
  host_id                   UUID           FK hosts.id, nullable until placement
  status                    VARCHAR(20)    NOT NULL
  idempotency_key           VARCHAR(128)   NOT NULL
  host_vm_id                VARCHAR(128)   nullable; host-local identifier
  requested_at              TIMESTAMPTZ    NOT NULL
  provisioning_started_at   TIMESTAMPTZ    nullable
  ready_at                  TIMESTAMPTZ    nullable
  stopped_at                TIMESTAMPTZ    nullable
  expires_at                TIMESTAMPTZ    NOT NULL
  failure_code              VARCHAR(80)    nullable
  failure_message           TEXT           nullable, sanitized
  created_at                TIMESTAMPTZ    NOT NULL
  updated_at                TIMESTAMPTZ    NOT NULL

Allowed statuses: `queued`, `provisioning`, `starting`, `ready`,
`stopping`, `stopped`, `expired`, `failed`.

Constraints: - `expires_at > requested_at`. - `ready_at` is nullable; if
set, it cannot precede `requested_at`. - `stopped_at` is nullable. -
`(user_id, idempotency_key)` is unique. - A user can only read or mutate
their own VM unless an administrator is acting. - `host_id` is nullable
only before placement or after a documented retention policy; retain it
for historical attribution in v1.

### 3.7 `executions`

  -----------------------------------------------------------------------
  Column                  Type                    Rules
  ----------------------- ----------------------- -----------------------
  id                      UUID                    PK

  vm_id                   UUID                    FK vms.id, NOT NULL

  user_id                 UUID                    FK users.id, NOT NULL

  status                  VARCHAR(20)             NOT NULL; `queued`,
                                                  `running`, `succeeded`,
                                                  `failed`, `timed_out`,
                                                  `cancelled`

  command                 TEXT                    NOT NULL, bounded
                                                  length

  exit_code               INTEGER                 nullable

  stdout                  TEXT                    nullable, bounded

  stderr                  TEXT                    nullable, bounded

  duration_ms             INTEGER                 nullable, \>= 0

  idempotency_key         VARCHAR(128)            nullable

  request_payload_hash    VARCHAR(64)             nullable

  created_at              TIMESTAMPTZ             NOT NULL

  started_at              TIMESTAMPTZ             nullable

  completed_at            TIMESTAMPTZ             nullable
  -----------------------------------------------------------------------

The service must verify `executions.user_id = vms.user_id`. Enforce
maximum command, stdout and stderr sizes in application code and at the
guest protocol boundary. Do not use this table for unlimited logs.

### 3.8 `host_heartbeats`

  Column                Type          Rules
  --------------------- ------------- -----------------------
  id                    UUID          PK
  host_id               UUID          FK hosts.id, NOT NULL
  available_vcpu        INTEGER       NOT NULL, \>= 0
  available_memory_mb   BIGINT        NOT NULL, \>= 0
  running_vm_count      INTEGER       NOT NULL, \>= 0
  reported_at           TIMESTAMPTZ   NOT NULL

Append heartbeat samples at a controlled interval. Apply a retention
job; this is time-series-like operational data, not an infinite log.

### 3.9 `vm_events`

  Column        Type          Rules
  ------------- ------------- ------------------------
  id            UUID          PK
  vm_id         UUID          FK vms.id, NOT NULL
  event_type    VARCHAR(60)   NOT NULL
  from_status   VARCHAR(20)   nullable
  to_status     VARCHAR(20)   nullable
  details       JSONB         NOT NULL, default `{}`
  created_at    TIMESTAMPTZ   NOT NULL

Append lifecycle events. Do not update old event rows. Never place
credentials, raw API keys or sensitive guest output in `details`.

### 3.10 `audit_logs`

  Column          Type           Rules
  --------------- -------------- ------------------------------------------
  id              UUID           PK
  user_id         UUID           FK users.id, nullable for system actions
  action          VARCHAR(100)   NOT NULL
  resource_type   VARCHAR(50)    NOT NULL
  resource_id     UUID           nullable
  details         JSONB          NOT NULL, default `{}`
  source_ip       INET           nullable
  created_at      TIMESTAMPTZ    NOT NULL

Append-only application behavior. Record API key creation/revocation, VM
create/delete, execution requests, host credential lifecycle events, admin
host changes and security-relevant failures. Redact secrets.

### 3.11 `host_agent_credentials` (Migration `0005`)

  Column           Type           Rules
  ---------------- -------------- ----------------------------------------------------
  id               UUID           PK
  host_id          UUID           FK hosts.id, nullable until bootstrap claim
  agent_identity   VARCHAR(120)   NOT NULL, bound to issuing host identity
  credential_type  VARCHAR(20)    NOT NULL (`bootstrap` or `agent`)
  token_prefix     VARCHAR(20)    NOT NULL (for operator display/logging only)
  token_hash       VARCHAR(128)   NOT NULL, UNIQUE (HMAC-SHA256 hex digest)
  expires_at       TIMESTAMPTZ    NOT NULL
  revoked_at       TIMESTAMPTZ    nullable
  last_used_at     TIMESTAMPTZ    nullable
  created_at       TIMESTAMPTZ    NOT NULL

Raw `lvm_boot_...` / `lvm_agent_...` tokens are shown once upon issuance or
registration exchange and never stored in plaintext.

## 4. Indexes

Create these indexes in Alembic migrations:

  --------------------------------------------------------------------------------------------
  Table                   Index                                        Reason
  ----------------------- -------------------------------------------- -----------------------
  users                   unique index on `lower(email)`               Case-insensitive login

  api_keys                unique `(key_hash)`                          Authenticate key

  api_keys                `(user_id, revoked_at)`                      List active keys

  vm_profiles             unique `(name)`                              Profile lookup

  vm_images               unique `(name, version)`                     Immutable image lookup

  hosts                   `(status, last_heartbeat_at)`                Scheduler host
                                                                       selection

  vms                     `(user_id, created_at DESC)`                 User VM list

  vms                     `(host_id, status)`                          Host reconciliation

  vms                     `(status, expires_at)`                       Expiry worker

  vms                     unique `(user_id, idempotency_key)`          Idempotent create

  executions              unique `(vm_id, idempotency_key)`          Durable execution idempotency

  executions              `(vm_id, created_at DESC)`                   VM execution history

  executions              `(user_id, created_at DESC)`                 User execution history

  host_heartbeats         `(host_id, reported_at DESC)`                Recent host health

  vm_events               `(vm_id, created_at)`                        VM event timeline

  audit_logs              `(user_id, created_at DESC)`                 User audit history

  audit_logs              `(resource_type, resource_id, created_at)`   Resource audit lookup
  --------------------------------------------------------------------------------------------

Use partial indexes for active rows only when query plans demonstrate
value. Avoid premature indexing.

## 5. Relationships and delete behavior

-   User → API keys: cascade delete in account deletion workflow;
    normally revoke first.
-   User → VMs: restrict hard deletion while VM history exists; use
    account deactivation for v1.
-   VM profile/image → VMs: restrict deletion; disable profiles/images
    instead.
-   Host → VMs: retain historical association; do not cascade delete.
-   VM → executions/events: cascade only if a deliberate data-retention
    deletion is performed.
-   User → audit logs: preserve audit data according to retention
    policy; user may be nullable for system events.

## 6. Transactions and concurrency

### 6.1 VM creation

Within a transaction: 1. Check or insert the
`(user_id, idempotency_key)` request. 2. Check quota. 3. Insert VM in
`queued`. 4. Commit before external host-agent call.

Host reservation is a separate transaction: 1. Select an eligible host
using `SELECT ... FOR UPDATE SKIP LOCKED` or an equivalent safe
reservation strategy. 2. Verify free CPU and memory. 3. Increment
reserved resources. 4. Assign host to VM. 5. Commit.

Never keep a database transaction open while waiting for Firecracker
boot.

### 6.2 Capacity release

Release reserved capacity exactly once after confirmed stop/failure
cleanup. Make the release operation idempotent. Reconciliation must
detect discrepancies between database reservations and actual host VMs.

### 6.3 Lifecycle events

Every successful state transition updates `vms` and inserts a
`vm_events` row in the same transaction.

## 7. Redis data

Redis is not durable truth. Use it for: - Short-lived scheduler locks. -
API rate-limit counters. - WebSocket pub/sub notifications. -
Short-lived host-agent command correlation, if needed.

Use namespaced keys with TTLs. A Redis restart must not erase VM history
or make the system unable to reconcile actual host state.

## 8. Retention

Initial demo policy: - VM metadata and lifecycle events: retain for
project demo duration. - Execution output: bounded and retained for a
short configurable period. - Heartbeats: retain a rolling window, e.g. 7
days. - Audit events: retain for the demo duration. - Expired API keys:
revoke and retain metadata, never raw key material.

Implement cleanup as explicit jobs. Do not silently delete records
needed for debugging.

## 9. Alembic migration order

1.  users
2.  api_keys
3.  vm_profiles
4.  vm_images
5.  hosts
6.  vms
7.  executions
8.  host_heartbeats
9.  vm_events
10. audit_logs
11. indexes, check constraints and seed data

Every migration must be reversible where practical. Seed data should be
idempotent and must not overwrite operator changes.
