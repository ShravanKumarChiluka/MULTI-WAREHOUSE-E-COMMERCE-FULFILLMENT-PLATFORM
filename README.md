# Multi-Warehouse E-Commerce Fulfillment Platform

Multi-tenant order ingestion, deterministic multi-warehouse inventory allocation, transactional outbox messaging, RabbitMQ distributed workers, simulated payment/shipping fulfillment with HMAC webhooks, compensation/crash recovery, and Prometheus/JSON observability built with Python, FastAPI, PostgreSQL, Redis, and RabbitMQ.

---

## Quick Start (< 10 Commands)

```bash
# 1. Clone and enter the repository
git clone https://github.com/ShravanKumarChiluka/MULTI-WAREHOUSE-E-COMMERCE-FULFILLMENT-PLATFORM.git
cd MULTI-WAREHOUSE-E-COMMERCE-FULFILLMENT-PLATFORM

# 2. Create local environment configuration (do not commit .env)
cp .env.example .env

# 3. Build and start PostgreSQL, Redis, RabbitMQ, API (runs alembic upgrade head), and Worker
docker compose up --build -d --wait

# 4. Seed repeatable demo dataset (3 orgs, 10 warehouses, 100 SKUs, 1,050 orders)
docker compose exec -T api python -m app.seed

# 5. Verify health and dependency readiness
curl http://localhost:8000/health
curl http://localhost:8000/ready
```

Open interactive interfaces:
- **Control Plane Web UI:** `http://localhost:8000/` (or `http://localhost:8000/ui`)
- **Swagger UI:** `http://localhost:8000/docs`
- **OpenAPI JSON:** `http://localhost:8000/openapi.json`
- **Prometheus Metrics:** `http://localhost:8000/metrics`
- **RabbitMQ Management UI:** `http://localhost:15672` (`fulfillment` / `fulfillment` from `.env.example`)

---

## Demo Credentials (Seeded by `python -m app.seed`)

| Role | Identifier | Secret / Password | Tenant Scope |
| --- | --- | --- | --- |
| `super_admin` | `superadmin@rockfort.example.com` | `RockfortDemoPassword123!` | Platform-wide (`organization_id = null`) |
| `organization_admin` | `admin@rockfort-alpha.example.com` | `RockfortDemoPassword123!` | `rockfort-alpha` |
| `warehouse_manager` | `manager@rockfort-alpha.example.com` | `RockfortDemoPassword123!` | `rockfort-alpha` |
| `api_client` | `client_id: client-rockfort-alpha` | `RockfortClientSecret123!` | `rockfort-alpha` |

> Organizations seeded: `rockfort-alpha`, `rockfort-beta`, `rockfort-gamma` (`admin@rockfort-beta.example.com`, `admin@rockfort-gamma.example.com`, `manager@rockfort-beta.example.com`, `manager@rockfort-gamma.example.com` also use `RockfortDemoPassword123!`).

---

## Architecture & Event Flow

### System Topology

```mermaid
flowchart TB
    Client["API Clients & Swagger UI"] -->|HTTP + JWT + Idempotency-Key + X-Correlation-ID| API["FastAPI Service (:8000)"]
    Providers["External / Simulated Payment & Shipping Webhooks"] -->|POST /webhooks/provider + HMAC-SHA256| API

    API -->|Row Locks SELECT FOR UPDATE + Constraints| PG[("PostgreSQL 16")]
    API -->|/ready PING Check| Redis[("Redis 7")]
    API -->|/metrics| Prom["Prometheus Scrape"]

    PG -->|Poll Pending outbox_events SKIP LOCKED| Worker["Async Worker Process (aio-pika)"]
    Worker -->|Publish v1 EventEnvelope| RMQ["RabbitMQ 3.13 (fulfillment.events)"]
    RMQ -->|Consume Durable Queue| Worker
    Worker -->|Transient Error -> TTL Retry Queue| RMQRetry["fulfillment.events.retry"]
    RMQRetry -->|Backoff Expired| RMQ
    Worker -->|Max Attempts Exhausted -> DLX| RMQDLQ["fulfillment.events.dlq"]
    Worker -->|Record processed_events + failed_jobs -> Ack After Commit| PG
```

### Order Allocation, Outbox, Payment & Crash Recovery Flow

```mermaid
sequenceDiagram
    participant C as Client
    participant A as FastAPI API
    participant DB as PostgreSQL
    participant W as Worker (Outbox + Consumer)
    participant Q as RabbitMQ
    participant P as Fake Payment/Shipping

    C->>A: POST /orders (Idempotency-Key, X-Correlation-ID)
    A->>DB: Acquire advisory lock + check idempotency_records (SHA-256)
    A->>DB: Select active region warehouses (priority, id) FOR UPDATE
    A->>DB: Split-allocate stock, write reservations + outbox_events (same tx)
    A-->>C: 201 Created (or 200 Replay / 409 Payload Mismatch)

    loop Outbox Publisher (SKIP LOCKED)
        W->>DB: Claim pending outbox_events
        W->>Q: Publish persistent EventEnvelope v1
        W->>DB: Mark published
    end

    Q->>W: Deliver event (manual ack)
    W->>DB: Begin tx -> execute handler + insert processed_events -> COMMIT
    W->>Q: Basic.Ack strictly after commit (crash before ack is safe on redelivery)

    C->>A: POST /fulfillment/orders/{id}/pay (outside open DB tx)
    A->>P: Charge via deterministic provider
    alt Payment Succeeded
        A->>DB: Record payment + transition PAID + emit outbox event
    else Payment Failed
        A->>DB: Release inventory reservations + mark PAYMENT_FAILED
    end
```

---

## Sample API Requests

Set a token and test the full tenant-isolated flow:

```bash
# 1. Login as Alpha Organization Admin
TOKEN=$(curl -s -X POST http://localhost:8000/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"admin@rockfort-alpha.example.com","password":"RockfortDemoPassword123!"}' \
  | python -c "import sys,json; print(json.load(sys.stdin)['access_token'])")

# 2. List seeded warehouses and products
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/warehouses | head -c 400
curl -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/products | head -c 400

# 3. Create an order idempotently with correlation ID (replace product_id from step 2)
ORDER_ID=$(curl -s -X POST http://localhost:8000/orders \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: demo-order-001" \
  -H "X-Correlation-ID: demo-corr-001" \
  -d '{"delivery_region":"US-EAST","external_reference":"DEMO-001","items":[{"product_id":1,"quantity":2}]}' \
  | python -c "import sys,json; print(json.load(sys.stdin)['id'])")

# 4. Replay exact same key + payload -> HTTP 200 returning existing order
curl -i -X POST http://localhost:8000/orders \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: demo-order-001" \
  -d '{"delivery_region":"US-EAST","external_reference":"DEMO-001","items":[{"product_id":1,"quantity":2}]}'

# 5. Execute payment & shipment for the created order
curl -s -X POST "http://localhost:8000/fulfillment/orders/$ORDER_ID/pay" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{}'

curl -s -X POST "http://localhost:8000/fulfillment/orders/$ORDER_ID/ship" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{}'

# 6. Inspect outbox / processed events and Prometheus metrics
curl -s -H "Authorization: Bearer $TOKEN" "http://localhost:8000/events/outbox?limit=10"
curl -s -H "Authorization: Bearer $TOKEN" "http://localhost:8000/events/processed?limit=10"
curl -s http://localhost:8000/metrics | grep http_requests_total
```

---

## Architectural Decisions & Tradeoffs

| Area | Chosen | Skipped / Deferred | Why |
| --- | --- | --- | --- |
| **Inventory Safety** | PostgreSQL row-level locks (`SELECT ... FOR UPDATE` ordered by warehouse/product ID) + DB `CHECK (reserved <= on_hand, on_hand >= 0, reserved >= 0)` constraints | Distributed Redis Redlock | Single transactional source of truth with atomic stock reservation + movement + order persistence and hard database guarantees against overselling. |
| **Tenant Isolation** | Signed JWT claims (`organization_id`, `role`, `subject_type`) checked server-side on every query | Tenant IDs in request bodies/headers | Prevents cross-tenant spoofing and enforces strict per-organization filtering across routers and workers. |
| **Event Delivery** | Transactional Outbox (`outbox_events`) + `SKIP LOCKED` publisher + durable RabbitMQ (`fulfillment.events`, retry TTL queue, DLQ) + manual ack after DB commit | Dual-writing directly to RabbitMQ in HTTP handlers, or Kafka | Guarantees zero lost or ghost events on DB rollback and keeps worker crashes/redeliveries idempotent via `processed_events`. |
| **External Providers** | Deterministic simulated payment/shipping providers called strictly outside open DB transactions + HMAC-SHA256 webhooks with deduplication | Paid external Stripe/Shippo accounts & holding DB locks during network calls | Satisfies zero-cost/offline reproducibility while preventing DB connection pool exhaustion. |
| **Frontend / Infra** | Minimal static HTML/JS Control Plane UI served by FastAPI (`/` & `/ui`), Swagger UI (`/docs`), Docker Compose | Separate React SPA build container, Kubernetes, Terraform, OTel collector | Zero-build single-command local startup with full interactive auth, order creation/replay, fulfillment actions, inventory adjustments, and event inspection. |

---

## Verification & Load Test Summary

### Running Tests & Load Tests

> Stop the standalone `worker` container before running `pytest` so its background outbox poller does not consume `pending` test fixtures concurrently.

```bash
# Run full 26-test suite (live Postgres, Redis, RabbitMQ)
docker compose stop worker
docker compose run --rm --no-deps -T -v "$(pwd)/tests:/app/tests" -v "$(pwd)/pytest.ini:/app/pytest.ini" api pytest -v
docker compose start worker

# Run repeatable idempotent seeder twice
docker compose exec -T api python -m app.seed
docker compose exec -T api python -m app.seed

# Run headless Locust load test against live Compose API
docker compose run --rm --no-deps -T -v "$(pwd)/locustfile.py:/app/locustfile.py" api \
  locust -f /app/locustfile.py --headless -u 20 -r 5 -t 20s --host http://api:8000 --only-summary
```

### Measured Results (M7–M8 Verification)
- **Pytest Suite:** `26 passed in 33.19s` across M1–M8 (auth/RBAC + tenant isolation across all 4 roles, 20-way concurrent stock reservation without oversell, 10-way concurrent idempotent order ingestion + split allocation + state machine, RabbitMQ outbox + TTL retry + DLQ + failed-job replay, crash-after-commit-before-ack and crash-before-commit recovery, `/health` + `/ready` + `/metrics` + JSON logs + repeatable seeding + static Control Plane UI routes `/` & `/ui`).
- **Repeatable Seeding:** Two consecutive `python -m app.seed` runs returned identical totals (`organizations=3`, `warehouses=10`, `products=100`, `inventory_items=334`, `orders=1050`, `order_items=1575`, `payments=702`, `shipments=348`).
- **Locust Load Test (Measured):**
  - **Hardware / Config:** `AMD Ryzen 5 3500U with Radeon Vega Mobile Gfx` (4 cores / 8 logical processors), `5.92 GB RAM`, Windows Docker Desktop, single Uvicorn `api` worker, `20` concurrent users spawned at `5/s` for `20s` against `http://api:8000`.
  - **Results:** `164` requests, `0` failures (`0.00%`), `8.75 req/s` aggregated, median `1200 ms`, avg `1797 ms`, p95 `6200 ms`, p99 `7500 ms` (`POST /auth/login` 20 reqs med `5800 ms` under simultaneous Argon2 logins; `GET /health` 18 reqs med `95 ms`; `POST /orders` 18 reqs med `2000 ms`, 0 fails).

---

## 5–10 Minute Demo & Screen Recording Checklist

Use this sequence when recording the submission walkthrough video:

1. **Repo & Clean Startup (0:00–1:30):** Show `git log --oneline -n 8`, `.env.example`, run `docker compose up --build -d` and `docker compose exec -T api python -m app.seed` twice to prove zero duplicates (`3` orgs, `10` warehouses, `100` products, `1,050` orders).
2. **Observability & Swagger (1:30–2:30):** Open `http://localhost:8000/docs`, probe `/health`, `/ready`, `/metrics`, and show `X-Correlation-ID` inside structured JSON `docker compose logs api worker`.
3. **Auth & Tenant Isolation (2:30–4:00):** Login as `admin@rockfort-alpha.example.com`, inspect `/auth/me`, demonstrate `403` when accessing `rockfort-beta` resources, and show `manager@rockfort-alpha.example.com` blocked from `/auth/admin-check`.
4. **Idempotent Split Allocation & Events (4:00–6:00):** Submit `POST /orders` with `Idempotency-Key` + `X-Correlation-ID`, replay exact payload (`200`), send conflicting payload (`409`), verify warehouse split allocation and RabbitMQ/worker `outbox_events` + `processed_events`.
5. **Payment, Shipping, Webhooks & Recovery Tests (6:00–8:30):** Execute `/fulfillment/orders/{id}/pay`, `/ship`, failure compensation (`PAY_FAIL` releases stock), HMAC-signed `/webhooks/payment`, and run `pytest -v` showing all `26` tests passing including crash recovery.
6. **Upload & Verify Access (Final Check):** Upload the 5–10 minute video to Google Drive, set sharing to **Anyone with the link → Viewer**, open the link in an incognito browser tab to confirm playback without login prompts, and confirm GitHub repository visibility is **Public**.
