# ADR-0001: Mutual TLS, Per-Host Credentials, HMAC Signing, and Durable Execution Idempotency

- **Status:** Accepted
- **Date:** 2026-12-15
- **Author:** LightningVM Engineering
- **Supersedes:** Milestone 4 static shared-token `Control Plane <-> Host Agent` transport
- **Superseded by:** N/A

## Context

In Milestones 4–8, Control Plane ↔ Host Agent communication authenticated using a single cluster-wide static bearer token (`HOST_AGENT_SHARED_TOKEN`), allowed automatic self-registration for callers holding that shared secret, lacked mandatory TLS/mTLS validation and HMAC anti-replay headers, and did not durably deduplicate retried `execution_id` payloads on the Host Agent or `(vm_id, Idempotency-Key)` on Control Plane execution submissions.

Per `architecture.md` §5 ("Private HTTPS or mutually authenticated channel", reliability & idempotency rules) and Milestone 8+ production security hardening, the Control Plane ↔ Host Agent link requires defense-in-depth prior to public deployment.

## Decision

1. **Transport Encryption & mTLS:** Support and require (in `production`) HTTPS + Mutual TLS (`CERT_REQUIRED`) between Control Plane (`HostAgentClient`) and Host Agent (`ControlPlaneReporter` + Uvicorn TLS server) over a private WireGuard interface using separate CA, cert, and key files (`HOST_AGENT_TLS_*`, `LIGHTNINGVM_AGENT_TLS_*`). Plain HTTP is allowed only when explicitly running in `development`/`test`.
2. **Per-Host Revocable & Bootstrap Credentials:** Add `host_agent_credentials` (Alembic `0005`) storing HMAC-SHA256 hashed credentials, `credential_type` (`bootstrap` vs `agent`), `agent_identity`, `host_id`, `expires_at`, and `revoked_at`. Remove arbitrary self-registration with a shared secret: agents must register using an operator-issued scoped single-use bootstrap credential (receiving a newly minted per-host agent credential shown once) or a pre-issued per-host credential. Every heartbeat/reconcile endpoint binds `host_id` to the authenticated credential.
3. **HMAC-SHA256 Signing & Fail-Closed Redis Replay Protection:** All Control Plane → Host Agent management requests include `X-Request-Timestamp`, `X-Request-Nonce`, `X-Request-ID`, and `X-Request-Signature` (`HMAC-SHA256` over `METHOD + PATH + TIMESTAMP + NONCE + SHA256(BODY)` using `HMAC_SECRET` distinct from TLS keys and bearer credentials). Host Agent enforces `±60s` clock drift and atomic Redis `SET NX` nonce consumption, failing closed (`503`) if Redis is unavailable.
4. **Durable Execution Idempotency:** Add `(vm_id, idempotency_key)` + `request_payload_hash` uniqueness on `executions` (`0005`), and add a WAL-mode SQLite durable ledger (`host_agent_state.db`) on Host Agent keyed by `execution_id` to guarantee at-most-once execution across retries and Host Agent restarts.

## Affected Source-of-Truth Documents

- `architecture.md`: §5 service communication, private WireGuard + mTLS, credential separation, and idempotency rules.
- `database_design.md`: §3 new `host_agent_credentials` table and `executions` idempotency columns (`0005`).
- `implementation_plan.md`: §3 / §8 host credential lifecycle and Host Agent protocol requirements.

## Consequences & Compatibility

- Public customer `/api/v1/` contracts remain backwards-compatible; `Idempotency-Key` on `POST /api/v1/vms/{id}/executions` is optional for existing clients and strictly enforced when supplied.
- Local development remains usable via `ENVIRONMENT=development` (with explicit opt-in HTTP when TLS certs are not configured) and operator CLI scripts (`backend/scripts/manage_host_credentials.py`) for issuing bootstrap/agent credentials.
