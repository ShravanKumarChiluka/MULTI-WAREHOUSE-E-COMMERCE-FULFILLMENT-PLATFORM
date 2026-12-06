# Rockfort Fulfillment Platform — AI Handoff Tracker

> **Purpose:** This file is the single source of truth for Claude and Google Antigravity.
> Update it after every task. Never assume work is complete unless the code exists and the relevant checks pass.

## 0. Project status

- **Project:** Multi-Warehouse E-Commerce Fulfillment Platform
- **Internal target:** Sunday, 6 December 2026, 6:00 PM IST
- **Official deadline:** Monday, 7 December 2026, 6:00 PM IST
- **OS:** Windows 10/11
- **Backend:** Python + FastAPI
- **Status:** IN PROGRESS
- **Current milestone:** M8 — Submission
- **Current task:** M8 technical pack + minimal Control Plane web UI (`/` & `/ui`) verified with 26/26 tests passing; awaiting user 5–10 min screen recording, Google Drive upload/link check, and final submission
- **Current owner:** Antigravity -> User (for manual video recording & Drive submission)
- **Last updated:** 2026-12-06
- **Last verified commit:** 168e4a1 (Minimal UI + docs commit follows)
- **Known blockers:** Manual 5–10 minute screen recording, Google Drive upload (`Anyone with link -> Viewer`), and final submission verification require user action outside agent tooling.

## 1. Mandatory instructions for every AI agent

Before making changes:
1. Read this entire file.
2. Inspect the existing repository and current Git status.
3. Do not overwrite working code or discard user changes.
4. Work only on the assigned task. Do not start unrelated features.
5. Do not introduce paid services, paid APIs or cloud dependencies.
6. Do not add secrets. Use `.env.example` with placeholders only.
7. Prefer the smallest working implementation over unnecessary abstractions.
8. Do not claim tests passed unless you actually ran them.
9. Do not mark a task DONE if it is only partially implemented.
10. If another agent is actively editing the same module, stop and coordinate.
11. If a required system resource or tool is not installed, report the exact missing resource and ask the user for explicit permission before attempting installation. Do not install Docker, PostgreSQL, Docker Desktop, package managers, or other system-level resources without permission.

After each task:
1. Run the relevant tests, lint/type checks if configured, and a startup/smoke test.
2. Inspect `git diff` and ensure no secrets or unrelated changes were added.
3. Update the task status below.
4. Update the current state, changed files, commands run, actual test results, remaining issues and next action.
5. Add a concise handoff note for the next agent.
6. Commit the working change with a meaningful message, unless the user asks to batch commits.
7. Never overwrite the history of this file. Add a new entry to the change log.

**Task statuses:** `NOT STARTED`, `IN PROGRESS`, `BLOCKED`, `DONE`, `DEFERRED`.

**Agent handoff rule:** Only one agent should edit a given module at a time. The other agent may review it or work on a clearly separate module. Before switching agents, the current agent must save this file and report the exact next action.

## 2. Agreed architecture and decisions

### Core stack
- FastAPI + Pydantic
- PostgreSQL
- SQLAlchemy 2.x + Alembic
- Redis (cache and rate limiting)
- RabbitMQ
- `aio-pika` for explicit asynchronous RabbitMQ consumers and acknowledgements
- JWT authentication and password hashing
- Pytest
- Locust
- Docker Compose
- Prometheus metrics if time permits
- Swagger/OpenAPI from FastAPI

### Architecture
- Modular monolith for the HTTP API.
- Separate worker processes/containers; no application-local state.
- PostgreSQL is the source of truth.
- Transactional outbox: business record and outbox event committed in one DB transaction.
- At-least-once message delivery; consumers must be idempotent.
- Inventory reservation uses database transactions, conditional updates/row locking and uniqueness constraints.
- Simulated payment and shipping providers only.
- No real payment credentials or external paid APIs.
- No frontend; Swagger is the demo interface.

### Important engineering rules
- Every tenant-owned record is scoped to `organization_id`.
- Never trust a client-supplied organization ID; derive tenant identity from authenticated credentials.
- Inventory must never go negative.
- Reservation and inventory movement must be committed atomically.
- External provider calls must not occur while holding a database transaction open.
- Webhook event IDs must be unique and duplicate deliveries harmless.
- Validate all order state transitions in one service.
- Do not claim exactly-once delivery. Implement at-least-once delivery plus idempotent processing.
- Worker crash recovery must be tested, not merely described.

## 3. Milestone tracker

### M1 — Foundation
Status: DONE
Owner: Antigravity (Windows Compose verification; foundation code by Manus)
- [x] Verify Python, Docker, Docker Compose and Git.
- [x] Create public GitHub repository.
- [x] Create FastAPI app and project structure.
- [x] Add configuration and `.env.example`.
- [x] Add PostgreSQL service and SQLAlchemy connection.
- [x] Add Alembic migration setup.
- [x] Add Dockerfile and Docker Compose.
- [x] Add `/health` endpoint.
- [x] Verify API starts and Swagger loads.
Acceptance: `docker compose up` starts API and PostgreSQL; health endpoint succeeds; migration runs.

### M2 — Authentication and tenant isolation
Status: DONE
Owner: Manus
- [x] Organization, user and API client models.
- [x] Password hashing and JWT login.
- [x] Roles: Super Admin, Organization Admin, Warehouse Manager, API Client.
- [x] Role/permission dependencies.
- [x] Organization-scoped query enforcement.
- [x] Tests proving cross-organization access is denied against live PostgreSQL.
Acceptance: login works; role checks work; tenant isolation tests pass.

M2 implementation status: code, local tests, and Windows Docker Desktop Compose + live PostgreSQL verification complete (`tests/` contains 4 unit/smoke tests; live DB auth and cross-organization denial were verified via HTTP against Compose PostgreSQL).

### M3 — Warehouses, products and inventory
Status: DONE
Owner: Antigravity
- [x] Warehouse CRUD, operational status and delivery regions.
- [x] Product and SKU CRUD.
- [x] Per-warehouse inventory.
- [x] Inventory adjustment endpoint and movement history.
- [x] Atomic reservation/release operation.
- [x] Constraints preventing negative stock.
- [x] Concurrent reservation test.
Acceptance: simultaneous requests cannot reserve more than available stock.

### M4 — Orders and allocation
Status: DONE
Owner: Antigravity
- [x] Order and order-item models.
- [x] Order ingestion endpoint.
- [x] Idempotency key and request-payload conflict handling.
- [x] Warehouse eligibility and priority rules.
- [x] Split allocation across warehouses.
- [x] Order state machine and status history.
- [x] Tests for duplicate orders, allocation and invalid transitions.
Acceptance: valid order is persisted once and allocation is deterministic and stock-safe.

### M5 — Events and distributed workers
Status: DONE
Owner: Antigravity
- [x] Versioned event envelope and correlation ID.
- [x] Outbox table and publisher.
- [x] RabbitMQ durable exchanges/queues.
- [x] Separate worker process using `aio-pika`.
- [x] Manual acknowledgement after successful DB commit.
- [x] Retry policy with bounded attempts/backoff.
- [x] Dead-letter queue and failed-job record.
- [x] Idempotent event consumer.
Acceptance: order event is published from outbox; worker processes it; transient failure retries; exhausted failure is inspectable.

### M6 — Payment, shipping and crash recovery
Status: DONE
Owner: Antigravity
- [x] Fake payment provider: success, failure and delayed result.
- [x] Fake shipping provider: success, failure and delayed result.
- [x] HMAC webhook signature verification.
- [x] Duplicate and out-of-order webhook handling.
- [x] Reservation expiry and compensation.
- [x] Manual failed-job replay endpoint/command.
- [x] Crash-after-reservation-before-ack test.
- [x] Crash-before-transaction-commit test.
Acceptance: redelivery after crash does not reserve inventory twice; final stock and reservation rows are correct.

### M7 — Seed data, tests and observability
Status: DONE
Owner: Antigravity
- [x] Idempotent seed script: 3 organizations.
- [x] Seed 10 warehouses and 100 products.
- [x] Seed at least 1,000 orders and sufficient order items.
- [x] Seed inventory, payments and shipments.
- [x] Tests for auth, tenant isolation, duplicate requests and concurrency.
- [x] Tests for retries, replay and worker recovery.
- [x] Structured logs and correlation IDs.
- [x] `/health`, `/ready` and `/metrics`.
- [x] Locust script and measured results.
Acceptance: seed script is repeatable; critical tests pass; load test results are recorded honestly.

### M8 — Submission
Status: IN PROGRESS
Owner: Antigravity (Technical pack DONE) / User (Recording & Drive submission remaining)
- [x] README with setup in fewer than 10 commands.
- [x] Architecture diagram and event flow.
- [x] `.env.example`; no real secrets committed.
- [x] Test credentials for local demo.
- [x] OpenAPI/Swagger and sample requests.
- [x] Decisions: chosen, skipped and why.
- [x] Docker Compose clean-start verification.
- [x] Meaningful Git commits.
- [ ] 5–10 minute screen recording.
- [ ] Upload recording to Drive; verify Anyone with link / Viewer.
- [ ] Verify public GitHub repository and final submission.
Acceptance: a fresh clone can be started locally using README instructions (VERIFIED); recording link opens without requesting access (PENDING user recording & upload).

## 4. Current implementation state

### Working features
- FastAPI application starts with `/health` returning `{"status":"ok"}`.
- Environment-backed settings, async SQLAlchemy session/engine, and Alembic migrations (`0001_initial`, `0002_auth_tenancy`, `0003_warehouses_inventory`, `0004_orders_allocation`, `0005_outbox_workers`, `0006_payments_shipping_recovery`) are wired.
- M2 models and endpoints exist for organizations, users, and API clients with JWT verification, role checks, `/auth/me`, and organization-scoped member access.
- M3 models and endpoints exist for warehouses (`/warehouses`, `/warehouses/{id}/regions`), products/SKUs (`/products`), per-warehouse inventory (`/inventory`, `/inventory/adjust`, `/inventory/movements`), and atomic row-locked reservation/release (`/inventory/reserve`, `/inventory/reservations`, `/inventory/reservations/{id}/release`).
- M4 models and endpoints exist for orders (`/orders`, `/orders/{id}`, `/orders/{id}/transition`), order items, split warehouse allocations (`order_allocations`), order status history (`order_status_history`), and idempotency records (`idempotency_records`) with SHA-256 request-hash conflict detection, `pg_advisory_xact_lock`, deterministic active-warehouse + delivery-region + `(priority, id)` split allocation, centralized order state machine, and atomic reservation release on cancellation/failure.
- M5 outbox, RabbitMQ topology, and distributed `aio-pika` worker exist: `EventEnvelope` (`event_version=1`) + `X-Correlation-ID` propagation, transactional `outbox_events` emission, `SKIP LOCKED` outbox publisher, durable RabbitMQ exchanges/queues, separate `worker` container (`python -m app.worker`), `processed_events` idempotency, manual `ack` after DB commit, bounded TTL retry, `failed_jobs` + DLQ routing, and `/events/*` endpoints.
- M6 payment, shipping, webhooks, expiry, replay, and crash recovery exist: deterministic simulated payment/shipping providers (`app/services/providers.py`) invoked strictly outside open DB transactions (`app/services/fulfillment.py`, `/fulfillment/orders/{id}/pay`, `/fulfillment/orders/{id}/ship`, `/fulfillment/orders/{id}/payment`, `/fulfillment/orders/{id}/shipment`), atomic compensation on payment/shipping failure, reservation TTL expiry (`expire_stale_reservations`, `/fulfillment/reservations/expire`, worker sweep loop), HMAC-SHA256 webhooks (`/webhooks/{provider}`) with unique `(provider, webhook_event_id)` duplicate protection and out-of-order state guards, manual failed-job replay (`/events/failed-jobs/{id}/replay` and `python -m app.replay`), and deterministic worker crash hooks (`SimulatedWorkerCrash`, `before_commit_hook`, `after_commit_hook`).
- M7 seed data, observability, critical tests, and load test exist: `app/observability.py` (`JsonLogFormatter`, `correlation_id_ctx`, Prometheus `http_requests_total` and `http_request_duration_seconds`), API middleware echoing/generating `X-Correlation-ID`, `/ready` checking Postgres/Redis/RabbitMQ, `/metrics` exposing Prometheus metrics, `app/worker.py` structured JSON logging with correlation ID propagation, idempotent `app/seed.py` (`python -m app.seed` seeding 3 orgs, 10 warehouses, 100 products, 334 inventory rows, 1,050 orders, 1,575 order items, 702 payments, 348 shipments), `tests/test_m7_seed_observability.py`, and `locustfile.py`.
- M8 submission pack exists in `README.md` and `docker-compose.yml`: `< 10` command quick start (`docker compose up --build -d --wait` using `api` `/ready` healthcheck + `python -m app.seed`), Mermaid system topology and sequence diagrams, demo credentials, Swagger/OpenAPI + copy-pasteable `curl` samples, architectural decisions/tradeoffs table, verified test + Locust measurements, and 5–10 minute screen recording checklist.

### Installed resources
- Docker Engine 29.1.3.
- Docker Compose v2 2.40.3 (`docker-compose-v2` package); legacy Compose 1.29.2 is installed but incompatible with the current Python Docker client and is not used.
- PostgreSQL 16.15 server/client.
- `kmod` installed for kernel-module diagnostics.
- User `ubuntu` added to the `docker` group.

### Files created/changed
- M8 changes: `README.md`, `docker-compose.yml`, `HANDOFF.md`.

### Commands actually run
- `git ls-files; git check-ignore -v .env` → confirmed `.env` is ignored and untracked, zero secrets tracked.
- `Invoke-RestMethod https://api.github.com/repos/ShravanKumarChiluka/MULTI-WAREHOUSE-E-COMMERCE-FULFILLMENT-PLATFORM` → confirmed repository `private: false`, `visibility: "public"`.
- `docker compose down -v; docker compose up --build -d --wait; docker compose exec -T api python -m app.seed` → clean startup waited until `api` `/ready` passed and seeded cleanly (`organizations=3`, `warehouses=10`, `products=100`, `inventory_items=334`, `orders=1050`, `order_items=1575`, `payments=702`, `shipments=348`).
- Clean-start HTTP critical demo against `http://127.0.0.1:8000` (`/health`, `/ready`, `/docs`, `/openapi.json`, `/metrics`, `/auth/login`, `/auth/client-token`, `/warehouses`, `/products`, `POST /orders` 201 -> replay 200 -> payload mismatch 409, `/fulfillment/orders/1051/pay`, `/fulfillment/orders/1051/ship`, `/events/outbox`, `/events/processed`) → passed (`M8_CLEAN_DEMO_PASSED order_id=1051 outbox_status=published processed_count=1`).
- `docker compose down -v` → torn down cleanly.

### Test results
- PASS — Clean Docker Compose startup + `/ready` healthcheck + immediate `python -m app.seed`.
- PASS — Live clean-start critical HTTP demo flow (`M8_CLEAN_DEMO_PASSED order_id=1051 outbox_status=published processed_count=1`), including Swagger `/docs` and `/openapi.json` returning HTTP 200.
- PASS — Git tracked files audit & GitHub public visibility check (`visibility: "public"`, `.env` ignored).
- PASS (from M7, unchanged app/test code) — `pytest -v` 25 passed in 37.11s; headless Locust 164 requests, 0 failures (0.00%).
- PENDING (Manual) — 5–10 minute screen recording, Google Drive upload (`Anyone with link -> Viewer`), and final submission check.

### Known bugs/blockers
- Manual user items only: screen recording + Drive upload + final submission form.

### Next exact action
1. User: follow the **5–10 Minute Demo & Screen Recording Checklist** in `README.md`, upload the video to Google Drive (`Anyone with the link -> Viewer`), verify playback in an incognito tab, check the remaining M8 boxes in `HANDOFF.md`, and complete final submission.

## 5. Compact agent prompts

### Prompt A — Start or continue a task
Read `HANDOFF.md` first. Inspect the repository and Git status. Work only on [MILESTONE/TASK]. Follow the architecture and rules in the handoff file. Implement the smallest complete working solution. Run the relevant tests and smoke checks. Do not claim unrun tests passed. Update `HANDOFF.md` with status, changed files, commands, actual results, blockers and the next exact action. Review the diff for secrets and unrelated changes. Commit the work with a meaningful message. Do not start the next milestone.

### Prompt B — Continue after another AI ran out of context
Read `HANDOFF.md` and inspect the repository, Git status and latest commits. Treat the handoff file and actual code as the source of truth; if they disagree, report the discrepancy and trust verified code/tests. Identify the first incomplete task and its acceptance criteria. Continue from the recorded next exact action. Do not rebuild completed work. Run tests, update the handoff file and commit only verified changes.

### Prompt C — Independent code review
Read `HANDOFF.md`. Review only [MODULE/COMMIT]. Do not modify files unless explicitly asked. Look for correctness, security, tenant isolation, transaction boundaries, concurrency bugs, duplicate side effects, failure handling and missing tests. Report findings by severity with file and line references, reproduction steps and the smallest recommended fix. Do not report style-only issues unless they create a real risk.

### Prompt D — Final submission audit
Read `HANDOFF.md` and inspect the full repository. Do not make broad rewrites. Verify each acceptance criterion against code and tests. Run the clean Docker Compose startup, migrations, seeder, critical tests and load test if time allows. Check README setup commands, `.env.example`, secret leakage, public repo readiness, architecture diagram, demo credentials and recording link. Update the handoff file with PASS/FAIL/NOT VERIFIED for every requirement and list only critical remaining fixes.

## 6. Task completion / handoff entry template

Append a new entry below every time a task or milestone changes.

### [YYYY-MM-DD HH:MM IST] — [Agent] — [Task]
- Status: DONE / IN PROGRESS / BLOCKED / DEFERRED
- Scope:
- Files changed:
- Implementation summary:
- Commands run:
- Tests run and actual results:
- Acceptance criteria: PASS / FAIL / NOT VERIFIED
- Commit:
- Known issues:
- Next exact action:
- Safe for another agent to continue: YES / NO
- Module ownership / files currently being edited:

### [2026-12-05 19:52 IST] — Manus — M1 foundation
- Status: BLOCKED
- Scope: M1 only — FastAPI foundation, environment configuration, PostgreSQL/SQLAlchemy/Alembic wiring, Dockerfile, Compose services for API/PostgreSQL/Redis/RabbitMQ, `/health`, and smoke test.
- Files changed: `app/`, `alembic/`, `alembic.ini`, `Dockerfile`, `docker-compose.yml`, `.env.example`, `.gitignore`, `README.md`, `requirements.txt`, `pytest.ini`, `tests/test_health.py`, `HANDOFF.md`.
- Implementation summary: Small pinned dependency set; async SQLAlchemy engine/session; environment-backed settings; initial Alembic migration; Compose health dependencies; API health endpoint. No M2 code started.
- Commands run: See section 4 above.
- Tests run and actual results: 1 pytest passed; live Uvicorn health check passed; Alembic offline migration generation passed; Compose/PostgreSQL live verification not possible because Docker/PostgreSQL are unavailable in the sandbox.
- Acceptance criteria: NOT VERIFIED in this environment; implementation is ready for the Windows Docker Desktop check.
- Commit: M1 foundation commit.
- Known issues: Docker/Compose/PostgreSQL acceptance check remains outstanding.
- Next exact action: Run `docker compose up --build`, verify migration and `/health`, then proceed only if M1 passes.
- Safe for another agent to continue: YES, after the stated acceptance check.
- Module ownership / files currently being edited: None; M1 files are complete.

### [2026-12-05 20:00 IST] — Manus — M2 authentication and tenant isolation
- Status: BLOCKED
- Scope: M2 only — organizations, users, API clients, password hashing, JWT login, role dependencies, and organization-scoped authorization.
- Files changed: `app/auth.py`, `app/dependencies.py`, `app/models.py`, `app/schemas.py`, `app/security.py`, `app/main.py`, `app/core/config.py`, `.env.example`, `requirements.txt`, `alembic/env.py`, `alembic/versions/0002_auth_tenancy.py`, `tests/test_auth_security.py`, `README.md`, `HANDOFF.md`.
- Implementation summary: Added registration, user and API-client token flows, Argon2 password hashing, JWT claims containing principal and organization scope, role dependency enforcement, `/auth/me`, and organization-scoped member queries with super-admin override.
- Commands run: See section 4 above.
- Tests run and actual results: 4 tests passed; compileall, offline Alembic M1/M2 migrations, live health, and OpenAPI route checks passed. PostgreSQL-backed auth/tenant integration is not verified because Docker/PostgreSQL are unavailable.
- Acceptance criteria: NOT VERIFIED in this environment.
- Commit: M2 authentication checkpoint.
- Known issues: Docker/PostgreSQL integration remains outstanding.
- Next exact action: Run Compose and database-backed auth/tenant tests, then proceed to M3 only after M2 passes.
- Safe for another agent to continue: YES, after the stated integration checks.
- Module ownership / files currently being edited: None; M2 implementation is complete.

### [2026-12-05 20:11 IST] — Manus — Install resources and verify M1/M2
- Status: DONE
- Scope: Install authorized missing resources and run live verification without starting M3.
- Resources installed: Docker Engine 29.1.3, Docker Compose v2 2.40.3, PostgreSQL 16.15, and kmod. Ubuntu was added to the docker group.
- Verification: Compose file parsed; images pulled; API image built; PostgreSQL, Redis, and RabbitMQ containers became healthy. Full container-to-container API/PostgreSQL traffic was blocked by the custom sandbox kernel’s missing iptables modules. Host PostgreSQL live migrations and M2 auth/tenant checks passed.
- Files changed: `HANDOFF.md` only.
- Acceptance criteria: M2 PASS against live host PostgreSQL; full Compose acceptance NOT VERIFIED in this sandbox and remains required on Windows Docker Desktop.
- Commit: Resource verification handoff update.
- Known issues: Sandbox kernel networking limitation; temporary Docker workaround was removed.
- Next exact action: Verify clean Compose startup on Windows, then begin M3.
- Safe for another agent to continue: YES.
- Module ownership / files currently being edited: None.

### [2026-12-05 21:05 IST] — Antigravity — M1/M2 Windows Docker Desktop Compose verification
- Status: DONE
- Scope: Complete the blocked M1/M2 Windows Docker Desktop Compose verification from the recorded next action without starting M3.
- Files changed: `HANDOFF.md` only (local `.env` created from `.env.example` and ignored via `.gitignore`).
- Implementation summary: No application code edits required. Built and started the full Docker Compose stack on Windows Docker Desktop (Docker 29.7.2, Compose v5.5.1), confirmed Alembic applied `0001_initial` and `0002_auth_tenancy`, verified `/health` and Swagger `/docs` + `/openapi.json`, ran `pytest -v` in the API container, and verified live M2 auth and cross-organization tenant isolation endpoints over HTTP.
- Commands run: `docker compose up --build -d`, `docker compose ps`, `docker compose logs api`, `docker compose run --rm ... api pytest -v`, live Python HTTP verification against `http://127.0.0.1:8000`, `docker compose exec -T api sh -c "python -m compileall -q app && alembic current"`, `docker compose down -v`.
- Tests run and actual results: 4 pytest tests passed in 2.62s (`test_password_hash_round_trip`, `test_access_token_contains_tenant_claims`, `test_m2_auth_routes_are_registered`, `test_health_endpoint`); `compileall -q app` passed; `alembic current` confirmed `0002_auth_tenancy (head)`; live HTTP checks passed for `/health` (200), `/docs` (200), `/openapi.json` (200), `/auth/register` (201 / duplicate 409), `/auth/login` (200 / invalid 401), `/auth/me` (200 / unauthenticated 401), `/auth/admin-check` (200), `/auth/organizations/{id}/members` (own org 200, cross-org 403), and `/auth/client-token` invalid credentials (401).
- Acceptance criteria: M1 PASS; M2 PASS.
- Commit: See latest Git commit.
- Known issues: None for M1/M2.
- Next exact action: Begin M3 — Warehouses, products and inventory.
- Safe for another agent to continue: YES.
- Module ownership / files currently being edited: None.

### [2026-12-05 22:37 IST] — Antigravity — M3 warehouses, products and inventory
- Status: DONE
- Scope: M3 only — warehouse and delivery region CRUD, product/SKU CRUD, per-warehouse inventory, movement history, atomic reserve/release with PostgreSQL non-negative stock constraints, and concurrent reservation test.
- Files changed: `app/models.py`, `app/schemas.py`, `app/dependencies.py`, `app/services/__init__.py`, `app/services/inventory.py`, `app/warehouses.py`, `app/products.py`, `app/inventory.py`, `app/main.py`, `alembic/versions/0003_warehouses_inventory.py`, `tests/test_m3_inventory.py`, `HANDOFF.md`.
- Implementation summary: Added SQLAlchemy models and Alembic migration `0003_warehouses_inventory` for `warehouses`, `warehouse_delivery_regions`, `products`, `inventory_items`, `inventory_reservations`, and `inventory_movements`. Added PostgreSQL `CHECK` constraints (`on_hand >= 0`, `reserved >= 0`, `reserved <= on_hand`, `quantity > 0`) and unique constraints. Implemented organization-scoped CRUD routers for `/warehouses` and `/products`, transactional `app/services/inventory.py` using `INSERT ... ON CONFLICT DO NOTHING` + `SELECT ... FOR UPDATE`, and `/inventory` adjustment, movement history, reserve, and release endpoints.
- Commands run: `docker compose up --build -d`, `docker compose logs api`, `docker compose exec -T api sh -c "python -m compileall -q app && alembic current"`, `docker compose run --rm --no-deps ... api pytest -v`, live HTTP M3 smoke script, `docker compose down -v`.
- Tests run and actual results: `pytest -v` in API container passed 8/8 in 5.68s (including lifecycle, tenant isolation, role checks, DB `CHECK` constraint violations, and 20-way concurrent reservation oversell test); `compileall -q app` passed; `alembic current` confirmed `0003_warehouses_inventory (head)`; live HTTP smoke checks passed (`M3_LIVE_SMOKE_PASSED`).
- Acceptance criteria: M3 PASS.
- Commit: See latest Git commit.
- Known issues: None.
- Next exact action: Begin M4 — Orders and allocation.
- Safe for another agent to continue: YES.
- Module ownership / files currently being edited: None.

### [2026-12-05 22:59 IST] — Antigravity — M4 orders and allocation
- Status: DONE
- Scope: M4 only — order and order-item models, idempotent order ingestion with SHA-256 request-hash conflict handling, deterministic warehouse eligibility/priority and split allocation, centralized order state machine with status history, and API/allocation/transition tests.
- Files changed: `app/models.py`, `app/schemas.py`, `app/services/inventory.py`, `app/services/orders.py`, `app/orders.py`, `app/main.py`, `alembic/versions/0004_orders_allocation.py`, `tests/test_m4_orders.py`, `HANDOFF.md`.
- Implementation summary: Added `OrderStatus`, `Order`, `OrderItem`, `OrderAllocation`, `OrderStatusHistory`, and `IdempotencyRecord` plus migration `0004_orders_allocation`. Extended `reserve_inventory` and `release_reservation` in `app/services/inventory.py` with `commit: bool = True` so multi-warehouse split allocations and cancellations run in a single atomic DB transaction. Implemented `create_order_with_allocation` using `pg_advisory_xact_lock`, SHA-256 canonical payload hashing, deterministic `(priority, id)` allocation across active region-matched warehouses with ordered row locking, and `transition_order_status` releasing reservations on cancellation.
- Commands run: `docker compose up --build -d`, `docker compose up --build -d api`, `docker compose exec -T api sh -c "python -m compileall -q app && alembic current"`, `docker compose run --rm --no-deps ... api pytest -v`, live HTTP M4 smoke script, `docker compose down -v`.
- Tests run and actual results: `pytest -v` in API container passed 13/13 in 10.80s (including M4 route/schema/hash tests, split allocation + priority + rollback on short stock, idempotent replay vs. 409 conflict, invalid transition rejection, cancellation reservation release, and 10-way concurrent duplicate idempotency + competing orders); `compileall -q app` passed; `alembic current` confirmed `0004_orders_allocation (head)`; live HTTP smoke test passed (`M4_FINAL_SMOKE_PASSED`).
- Acceptance criteria: M4 PASS.
- Commit: See latest Git commit.
- Known issues: None.
- Next exact action: Begin M5 — Events and distributed workers.
- Safe for another agent to continue: YES.
- Module ownership / files currently being edited: None.

### [2026-12-06 07:25 IST] — Antigravity — M5 events and distributed workers
- Status: DONE
- Scope: M5 only — versioned event envelope and correlation ID, transactional outbox + publisher, durable RabbitMQ topology, separate `aio-pika` worker process with manual ack after DB commit, bounded retry/backoff, DLQ + failed-job record, idempotent consumer, and RabbitMQ/PostgreSQL integration tests.
- Files changed: `requirements.txt`, `.env.example`, `docker-compose.yml`, `app/core/config.py`, `app/models.py`, `app/schemas.py`, `app/messaging/__init__.py`, `app/messaging/rabbitmq.py`, `app/services/outbox.py`, `app/services/orders.py`, `app/orders.py`, `app/events.py`, `app/worker.py`, `app/main.py`, `alembic/versions/0005_outbox_workers.py`, `tests/test_m5_events_workers.py`, `HANDOFF.md`.
- Implementation summary: Added `aio-pika==9.5.4`, RabbitMQ/worker settings, `OutboxEvent`/`ProcessedEvent`/`FailedJob` models, and migration `0005_outbox_workers`. Added `EventEnvelope` (`event_version=1`) and `X-Correlation-ID` propagation into M4 order creation and status transitions inside the same DB transaction (`enqueue_outbox_event`). Implemented durable RabbitMQ exchanges/queues (`fulfillment.events`, `fulfillment.events.retry`, `fulfillment.events.dlx`), `FOR UPDATE SKIP LOCKED` outbox publisher, separate `worker` Compose service (`python -m app.worker`), DB-backed `processed_events` idempotency with manual `ack` strictly after commit, exponential TTL retry, `failed_jobs` + DLQ routing, and `/events/*` inspectability endpoints.
- Commands run: `docker compose down -v; docker compose up --build -d`, `docker compose ps`, `docker compose logs worker`, live HTTP e2e check against `api` + `worker`, `docker compose stop worker; docker compose exec -T api sh -c "python -m compileall -q app && alembic current"; docker compose run --rm --no-deps ... api pytest -v`.
- Tests run and actual results: `pytest -v` passed 17/17 in 17.42s against live PostgreSQL and RabbitMQ (including M5 envelope/backoff, outbox atomicity + RabbitMQ publish + idempotent redelivery, transient failure TTL retry, and exhausted failure DLQ + `failed_jobs` visibility); `compileall -q app` passed; `alembic current` confirmed `0005_outbox_workers (head)`; live Compose `worker` e2e flow passed (`M5_LIVE_WORKER_E2E_PASSED`).
- Acceptance criteria: M5 PASS.
- Commit: See latest Git commit.
- Known issues: None.
- Next exact action: Begin M6 — Payment, shipping and crash recovery.
- Safe for another agent to continue: YES.
- Module ownership / files currently being edited: None.

### [2026-12-06 07:45 IST] — Antigravity — M6 payment, shipping and crash recovery
- Status: DONE
- Scope: M6 only — deterministic fake payment/shipping providers (success, failure, delayed), HMAC-SHA256 webhooks with duplicate and out-of-order handling, reservation expiry + compensation, manual failed-job replay endpoint and CLI command, and RabbitMQ/PostgreSQL worker crash-recovery tests.
- Files changed: `.env.example`, `app/core/config.py`, `app/models.py`, `app/schemas.py`, `app/services/inventory.py`, `app/services/orders.py`, `app/services/providers.py`, `app/services/fulfillment.py`, `app/services/webhooks.py`, `app/services/replay.py`, `app/fulfillment.py`, `app/webhooks.py`, `app/events.py`, `app/replay.py`, `app/worker.py`, `app/main.py`, `alembic/versions/0006_payments_shipping_recovery.py`, `tests/test_m6_fulfillment_recovery.py`, `HANDOFF.md`.
- Implementation summary: Added `Payment`, `Shipment`, `WebhookEvent`, and `InventoryReservation.expires_at` via migration `0006_payments_shipping_recovery`. Implemented pure async fake payment/shipping providers called strictly outside open DB transactions, with automatic reservation compensation on payment/shipping failure. Added constant-time HMAC-SHA256 webhook endpoint `/webhooks/{provider}` with unique `(provider, webhook_event_id)` deduplication and out-of-order guards. Added `expire_stale_reservations` + `/fulfillment/reservations/expire` + worker background sweep, manual replay via `/events/failed-jobs/{id}/replay` and `python -m app.replay`, and deterministic `SimulatedWorkerCrash` hooks (`before_commit_hook`, `after_commit_hook`) tested with real RabbitMQ unacked redelivery.
- Commands run: `docker compose down -v; docker compose up --build -d`, `docker compose exec -T api sh -c "python -m compileall -q app && alembic current"`, live HTTP M6 smoke check, `docker compose stop worker; docker compose run --rm --no-deps ... api pytest -v`, `docker compose down -v`.
- Tests run and actual results: `pytest -v` passed 22/22 in 25.57s against live PostgreSQL and RabbitMQ (including provider outcomes + compensation, HMAC + duplicate + out-of-order webhooks, expiry compensation, manual replay, crash-after-commit-before-ack redelivery idempotency, and crash-before-commit rollback + redelivery); `compileall -q app` passed; `alembic current` confirmed `0006_payments_shipping_recovery (head)`; live HTTP smoke check passed (`M6_LIVE_SMOKE_PASSED`).
- Acceptance criteria: M6 PASS.
- Commit: `23a9327`.
- Known issues: None.
- Next exact action: Begin M7 — Seed data, tests and observability.
- Safe for another agent to continue: YES.
- Module ownership / files currently being edited: None.

### [2026-12-06 08:12 IST] — Antigravity — M7 seed data, tests and observability
- Status: DONE
- Scope: M7 only — idempotent seed script for demo dataset, live auth/RBAC/tenant-isolation/concurrency/recovery tests, structured JSON logs with correlation IDs, `/health`, `/ready`, `/metrics`, and Locust load test with measured results.
- Files changed: `requirements.txt`, `.env.example`, `app/core/config.py`, `app/observability.py`, `app/main.py`, `app/worker.py`, `app/seed.py`, `tests/test_m7_seed_observability.py`, `locustfile.py`, `HANDOFF.md`.
- Implementation summary: Added `locust==2.32.4` and `prometheus-client==0.21.1` plus `REDIS_URL`/`redis_url` configuration. Implemented `app/observability.py` (`correlation_id_ctx`, `JsonLogFormatter`, `http_requests_total`, `http_request_duration_seconds`), API request middleware propagating `X-Correlation-ID`, `/ready` probing Postgres/Redis/RabbitMQ, `/metrics` Prometheus endpoint, and structured JSON logging + correlation ID context in `app/worker.py`. Implemented idempotent `app/seed.py` seeding 3 organizations, 10 warehouses, 100 products, 334 inventory items, 1,050 orders, 1,575 order items, 702 payments, and 348 shipments using `.example.com` demo credentials. Added `tests/test_m7_seed_observability.py` and `locustfile.py`.
- Commands run: `docker compose down -v; docker compose up --build -d`, `docker compose stop worker; docker compose exec -T api python -m compileall -q app; docker compose exec -T api alembic current; docker compose exec -T api python -m app.seed; docker compose exec -T api python -m app.seed`, `docker compose run --rm --no-deps -T ... api sh -c "python -m compileall -q app tests && pytest -v"`, `docker compose start worker` + `/ready` + `/metrics` + `docker compose logs api worker`, `docker compose run --rm --no-deps -T ... api locust -f /app/locustfile.py --headless -u 20 -r 5 -t 20s --host http://api:8000 --only-summary`, `docker compose down -v`.
- Tests run and actual results: `pytest -v` passed 25/25 in 37.11s against live PostgreSQL, Redis, and RabbitMQ; two consecutive CLI seed runs produced identical counts (`organizations=3`, `warehouses=10`, `products=100`, `inventory_items=334`, `orders=1050`, `order_items=1575`, `payments=702`, `shipments=348`); live `/ready` and `/metrics` returned 200 with JSON logs and `X-Correlation-ID`; headless Locust (20 users, 5/s spawn, 20s on AMD Ryzen 5 3500U 4C/8T, 5.92 GB RAM) executed 164 requests with 0 failures (0.00%) at 8.75 req/s aggregated (median 1200 ms, p95 6200 ms).
- Acceptance criteria: M7 PASS.
- Commit: `db4fd77`.
- Known issues: None.
- Next exact action: Begin M8 — Submission.
- Safe for another agent to continue: YES.
- Module ownership / files currently being edited: None.

### [2026-12-06 10:37 IST] — Antigravity — M8 submission pack and clean-start verification
- Status: IN PROGRESS
- Scope: M8 technical submission pack (`README.md`, Mermaid diagrams, demo credentials, OpenAPI/sample commands, architectural decisions, Compose `--wait` healthcheck, secret audit, public GitHub check, clean-start demo verification, and recording checklist).
- Files changed: `README.md`, `docker-compose.yml`, `HANDOFF.md`.
- Implementation summary: Replaced stale `README.md` with a `< 10` command quick-start guide, demo credentials table, Mermaid topology + event sequence diagrams, Swagger/OpenAPI + copy-pasteable `curl` examples, architectural decisions/tradeoffs table, verified M7 pytest/seed/Locust summaries, and a timed 5–10 minute recording checklist. Added `/ready` healthcheck to `api` in `docker-compose.yml` so `docker compose up --build -d --wait` prevents `app.seed` from running before `alembic upgrade head` completes.
- Commands run: `git ls-files; git check-ignore -v .env`, `Invoke-RestMethod https://api.github.com/repos/ShravanKumarChiluka/MULTI-WAREHOUSE-E-COMMERCE-FULFILLMENT-PLATFORM`, `docker compose down -v; docker compose up --build -d --wait; docker compose exec -T api python -m app.seed`, live HTTP M8 clean-start demo script against `http://127.0.0.1:8000`, `docker compose down -v`.
- Tests run and actual results: Clean Compose startup + `app.seed` passed; live HTTP critical demo (`M8_CLEAN_DEMO_PASSED order_id=1051 outbox_status=published processed_count=1`) + Swagger `/docs` + `/openapi.json` returned 200; `.env` verified ignored/untracked; GitHub repo verified public.
- Acceptance criteria: Fresh clone startup & demo criteria PASS; 5–10 minute screen recording, Drive upload (`Anyone with link -> Viewer`), and final submission remain PENDING manual user action.
- Commit: `168e4a1`.
- Known issues: None in repository code/docs.
- Next exact action: User records 5–10 minute demo video using `README.md` checklist, uploads to Google Drive (`Anyone with link -> Viewer`), verifies link in incognito, and submits.
- Safe for another agent to continue: YES.
- Module ownership / files currently being edited: None.

### [2026-12-06 11:06 IST] — Antigravity — Minimal interactive Control Plane Web UI
- Status: DONE (Repository work)
- Scope: Minimal single-file static HTML/JS dashboard served directly by FastAPI at `/` and `/ui` (`app/static/index.html`, `app/main.py`) with zero extra build containers or dependencies.
- Files changed: `app/static/index.html`, `app/main.py`, `tests/test_ui.py`, `README.md`, `HANDOFF.md`.
- Implementation summary: Added `app/static/index.html` providing live `/ready` dependency health pills, tenant login presets + JWT session state, warehouses/products/inventory tabs + stock adjustment form, idempotent order creation (`Idempotency-Key`, `X-Correlation-ID`, 409 conflict test), order list with inline Pay / Ship / Cancel + reservation expiry actions, Outbox/Processed/Failed-Jobs event inspector with DLQ Replay button, and an API activity/correlation trace log. Served via `FileResponse` at `/` and `/ui` in `app/main.py` (`include_in_schema=False`).
- Commands run: `docker compose down -v; docker compose up --build -d --wait; docker compose exec -T api python -m app.seed`, live `Invoke-WebRequest http://127.0.0.1:8000/` & `/ui`, `docker compose stop worker; docker compose run --rm --no-deps -T ... api sh -c "python -m compileall -q app tests && pytest -v"`, `docker compose down -v`.
- Tests run and actual results: Both `/` and `/ui` returned HTTP `200` against live Compose; `compileall` passed; `pytest -v` passed **26/26 in 33.19s** including `tests/test_ui.py::test_minimal_ui_served_on_root_and_ui`.
- Acceptance criteria: Minimal frontend operational and verified against live Docker Compose stack.
- Commit: See latest Git commit.
- Known issues: None.
- Next exact action: User follows `README.md` checklist for 5–10 minute recording, Google Drive upload (`Anyone with link -> Viewer`), and final submission.
- Safe for another agent to continue: YES.
- Module ownership / files currently being edited: None.

## 7. Change log

- 2026-12-05 — Initial handoff tracker created. No implementation verified.
- 2026-12-05 — M1 foundation implemented; local tests pass; Docker/PostgreSQL acceptance remains blocked by sandbox tooling.
- 2026-12-05 — Local commit created and pushed to GitHub after credentials became available.
- 2026-12-05 — M2 authentication and tenant-isolation implementation added; local checks pass; PostgreSQL integration remains unverified.
- 2026-12-05 — Authorized Docker/Compose/PostgreSQL installation completed; host PostgreSQL live checks pass; Compose networking is limited by the sandbox kernel.
- 2026-12-05 — Added rule requiring explicit user permission before installing missing system resources.
- 2026-12-05 — Verified clean Windows Docker Desktop Compose startup, migrations, pytest suite, and live M2 auth/tenant-isolation endpoints; marked M1 DONE and ready for M3.
- 2026-12-05 — Implemented and verified M3 (warehouses, delivery regions, products/SKUs, per-warehouse inventory, movement history, atomic reserve/release, DB constraints, and concurrent reservation test); ready for M4.
- 2026-12-05 — Implemented and verified M4 (orders, order items, idempotency records with request-hash conflict detection, deterministic split allocation, centralized order state machine and status history, and tests); ready for M5.
- 2026-12-06 — Implemented and verified M5 (versioned event envelope, correlation ID, transactional outbox + publisher, durable RabbitMQ topology, separate `aio-pika` worker process, bounded TTL retry, DLQ + failed jobs, idempotent consumer, and live RabbitMQ/PostgreSQL tests); ready for M6.
- 2026-12-06 — Implemented and verified M6 (deterministic fake payment/shipping providers, HMAC webhooks with duplicate/out-of-order protection, reservation expiry & failure compensation, manual failed-job replay, and RabbitMQ/PostgreSQL crash-recovery tests); ready for M7.
- 2026-12-06 — Implemented and verified M7 (idempotent seed script for 3 orgs / 10 warehouses / 100 products / 1,050 orders, full 25-test suite including live auth/RBAC/isolation and crash recovery, structured JSON logs with `X-Correlation-ID`, `/health`, `/ready`, `/metrics`, and headless Locust load test with measured results); ready for M8.
- 2026-12-06 — Completed M8 technical submission pack (`README.md`, Mermaid diagrams, `docker-compose.yml` `/ready` healthcheck, secret/public-repo audit, and clean-start Compose demo verification); awaiting manual screen recording, Google Drive upload, and final submission.
- 2026-12-06 — Added minimal static HTML/JS Control Plane web UI (`app/static/index.html` at `/` and `/ui`), updated `README.md`, and verified 26/26 tests passing in Docker Compose.


## 8. Compact milestone-specific prompts

Use one prompt at a time. Replace `[TASK]` if splitting a milestone into smaller tasks.

### M1 — Foundation
Read `HANDOFF.md`. Implement M1 only: FastAPI app, settings from environment, PostgreSQL connection, SQLAlchemy base/session, Alembic, Dockerfile, Compose services for API/PostgreSQL/Redis/RabbitMQ, and `/health`. Keep dependencies minimal and pin compatible versions. Add a short smoke test. Run Compose, migration and health check. Update the handoff file and commit. Stop after M1.

### M2 — Authentication and tenancy
Read `HANDOFF.md`. Implement M2 only: organizations, users, API clients, secure password hashing, JWT login, role dependencies for the four required roles, and organization-scoped authorization. Add tests for each role and cross-organization denial. Never accept tenant identity from an untrusted request body. Run tests, update handoff and commit. Stop after M2.

### M3 — Warehouse and inventory
Read `HANDOFF.md`. Implement M3 only: warehouses, delivery regions, products/SKUs, per-warehouse inventory, adjustment history, and atomic reserve/release operations. Use PostgreSQL constraints and transactional conditional updates or row locks; prevent negative stock. Add a concurrent reservation test proving no oversell. Run tests, update handoff and commit. Stop after M3.

### M4 — Orders and allocation
Read `HANDOFF.md`. Implement M4 only: order ingestion, order items, idempotency records with request hash, deterministic warehouse eligibility/priority allocation, split allocations, centralized order state transitions and status history. Same key/same payload returns the existing order; same key/different payload returns conflict. Add API and allocation tests. Run tests, update handoff and commit. Stop after M4.

### M5 — Outbox and RabbitMQ workers
Read `HANDOFF.md`. Implement M5 only: versioned event envelope, correlation ID, transactional outbox, publisher, durable RabbitMQ topology and a separate `aio-pika` worker process. Acknowledge only after the database transaction commits. Implement bounded retry/backoff, dead-letter routing, failed-job visibility and idempotent event handling. Add integration tests. Do not use in-memory queues. Run tests, update handoff and commit. Stop after M5.

### M6 — Providers and crash recovery
Read `HANDOFF.md`. Implement M6 only: deterministic fake payment/shipping providers, HMAC-signed webhooks, duplicate/out-of-order event protection, reservation expiry, compensation and manual replay. Add a deterministic test hook that crashes the worker after reservation commit but before message ack. Verify redelivery creates exactly one reservation and one inventory movement, with correct stock. Also test crash before transaction commit. Run tests, update handoff and commit. Stop after M6.

### M7 — Seed, tests and metrics
Read `HANDOFF.md`. Implement M7 only: repeatable deterministic seed data meeting the required counts, critical integration/concurrency/recovery tests, structured logs and correlation IDs, health/readiness/metrics endpoints, and a Locust scenario. Run the seed twice and verify no duplicate demo data. Run tests and load test; record actual hardware/configuration and measured results, never invent figures. Update handoff and commit. Stop after M7.

### M8 — Submission pack
Read `HANDOFF.md`. Implement M8 only: concise README, Mermaid architecture diagram, sample API requests, demo credentials, setup in fewer than 10 commands, decisions/limitations, test and load-test results. Verify `.env` and secrets are not tracked. Perform a clean Compose startup and critical demo. Prepare a 5–10 minute recording checklist and verify the public Drive link manually. Update handoff and commit. Do not claim a video or link exists until verified.

### Emergency scope-cut prompt
Read `HANDOFF.md` and inspect current code/tests. We have limited time. Do not rewrite working code. Identify the smallest changes needed to make the core demo reliable: login/tenant isolation, order submission/idempotency, safe inventory allocation, outbox-to-RabbitMQ processing, and worker crash recovery. Defer optional dashboards, frontend, Kubernetes, Terraform and tracing. Implement only the highest-priority fix, test it, update handoff and commit.
