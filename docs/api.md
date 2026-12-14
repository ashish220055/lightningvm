# LightningVM — API Documentation

> **Status:** Milestone 1 (Infrastructure endpoints live; `/api/v1/` business endpoints arrive in Milestones 2–6).
> Normative API contract: [`implementation_plan.md` §3](../implementation_plan.md#3-api-contract).

---

## Routing Convention

- **Root-level infrastructure endpoints (unauthenticated):**
  - `GET /health/live`
  - `GET /health/ready`
  - `GET /metrics`
  These routes are intentionally outside `/api/v1/` and do not require JWT or API key authentication so orchestration probes and Prometheus can scrape them. They never expose credentials, connection strings, internal infrastructure details, or secrets.
- **Versioned business API (`/api/v1/`):**
  - All application and business endpoints (authentication, users, API keys, VM profiles, VM images, VM lifecycle, executions, and `/api/v1/dashboard/summary`) are served under `/api/v1/`.

---

## Standard Error Envelope

All error responses from the Control Plane use a consistent JSON envelope:

```json
{
  "error": {
    "code": "ERROR_CODE",
    "message": "Human-readable error description",
    "request_id": "uuid"
  }
}
```

Every HTTP response also includes an `X-Request-ID` header for log and error correlation.

---

## Milestone 1 Endpoints

### `GET /health/live`

Verifies that the FastAPI process is alive without calling PostgreSQL, Redis, or any external dependency.

- **Auth:** None
- **Responses:**
  - `200 OK`
    ```json
    {
      "status": "alive"
    }
    ```

### `GET /health/ready`

Verifies connectivity to required Control Plane dependencies (**PostgreSQL** and **Redis**).

- **Auth:** None
- **Responses:**
  - `200 OK` when both PostgreSQL and Redis respond within the readiness check timeout:
    ```json
    {
      "status": "ready",
      "checks": {
        "database": "ok",
        "redis": "ok"
      }
    }
    ```
  - `503 Service Unavailable` when one or both dependencies are unavailable (returning high-level status only, never credentials or exception tracebacks):
    ```json
    {
      "status": "not_ready",
      "checks": {
        "database": "ok",
        "redis": "unavailable"
      }
    }
    ```

### `GET /metrics`

Exposes Prometheus-compatible metrics in OpenMetrics / Prometheus text exposition format (`text/plain; version=0.0.4; charset=utf-8`).

- **Auth:** None
- **Security:** No user emails, API keys, JWTs, or database credentials appear in metric names or labels.

---

## Planned `/api/v1/` Endpoints (Milestones 2–6)

See [`implementation_plan.md` §3.1–§3.5](../implementation_plan.md#3-api-contract) for the full endpoint contracts covering:
- `/api/v1/auth/*`, `/api/v1/users/me`, `/api/v1/api-keys` (Milestone 2)
- `/api/v1/vm-profiles`, `/api/v1/vm-images`, `/api/v1/vms` (Milestone 3)
- `/api/v1/vms/{vm_id}/executions`, `/api/v1/executions/{execution_id}` (Milestone 5)
- `/api/v1/dashboard/summary` (Milestone 6/7)
