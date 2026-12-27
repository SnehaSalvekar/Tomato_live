# Tomato Live — Order Dispatch and Live Tracking Backend

FastAPI backend starter for order lifecycle, signed payment webhooks, background rider dispatch, rider location ingestion, SSE tracking and database-grounded support. API documentation is at `/docs`.

## Run with Docker Compose

1. Copy `.env.example` to `.env`. The sample database and Redis hostnames (`db` and `redis`) are for Docker Compose.
2. Replace `SECRET_KEY` with a long random value. Keep `WEBHOOK_SECRET=whsec_aiopen_r2_test` for the provided evaluation contract.
3. Start: `docker compose up --build`.
4. Open `http://localhost:8000/docs`.

The Compose stack runs PostgreSQL, Redis, FastAPI, and a Celery worker with an embedded beat scheduler. Scheduled offer expiry and automatic retry recovery require further integration verification.

## Required API contract

- `POST /api/orders` — customer JWT and required `Idempotency-Key` header; response includes `id`, `status`, `total`. Body: `restaurant_id`, `items[{name,quantity,unit_price}]`, `delivery_lat`, `delivery_lng`.
- `POST /api/orders/{order_id}/status` — role-checked lifecycle transition. Restaurant may accept only after payment success and then mark READY; assigned rider marks PICKED_UP and DELIVERED.
- `POST /api/riders/{rider_id}/location` — rider JWT location ping; updates PostgreSQL current location/history and Redis GEO/heartbeat.
- `POST /api/riders/{rider_id}/offers/{offer_id}/accept` — rider-only, rejects expired offers and capacity overflow.
- `GET /api/orders/{order_id}` — authorized order lookup.
- `GET /api/orders/{order_id}/track` — SSE snapshots (`event: tracking`) every five seconds.
- `GET /api/riders/{rider_id}/offers` — returns `{"offers":[{"offer_id":...,"order_id":...}]}`.
- `POST /api/payments/webhook` — signed webhook; format `t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>`. Five-minute timestamp tolerance; event IDs are persisted for replay protection.
- `POST /api/support/ask` — calls explicit database-backed lookup/location/classification tools; does not invent status.
- `POST /api/eval/actors` — enabled when `ENABLE_EVAL_ACTORS=true`, returns rider/restaurant/customer IDs and JWTs in the exact expected shape.
- `GET /docs` — OpenAPI Swagger UI.

## Roles and accounts

Public registration supports `customer`, `restaurant` and `rider`; admin self-registration is blocked. Rider registration creates a rider profile with capacity two. Restaurant users create their profile using `POST /api/restaurants`. Evaluation actors are provisioned by `/api/eval/actors`. Provision production admin accounts through a secure operator-only process, not public registration.

## Lifecycle and dispatch safety

Lifecycle: `PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`. Payment must be SUCCEEDED before restaurant acceptance. Dispatch is queued to Celery, not performed inside the order-status HTTP request. PostgreSQL row locking and atomic rider capacity checks protect assignment. Offers expire after `OFFER_TIMEOUT_SECONDS`, and late acceptance is rejected. Automatic retry after offer expiry needs further integration verification.

## Tests

Run `pytest -q` in an environment with the pinned requirements installed and PostgreSQL/Redis settings configured as appropriate. Current checked-in tests cover health and basic API schema availability; a PostgreSQL concurrency race suite and 300-orders/2-minutes load test remain necessary before claiming the target load.

## Feature status / honest limitations

- Implemented baseline: JWT roles, input validation, uniform HTTP/validation errors, idempotency key persistence, legal status transitions, signed/idempotent payment events, Celery dispatch queue, 30-second offers, scheduled expiry/recovery, rider capacity checks, Redis GEO heartbeat writes, SSE tracking, ETA estimate, evaluation actors, and data-grounded support tools.
- Partial: Redis GEO writes exist, but candidate selection currently scans fresh PostgreSQL rider rows and calculates Haversine distance. Location history is stored in PostgreSQL without partition/retention yet.
- Partial: SSE polls database snapshots; it is not Redis Pub/Sub fan-out. ETA is straight-line with a fixed speed assumption, not road routing.
- Partial: support invokes deterministic DB-backed tools and classifies observed workflow stage; there is no external LLM call and no verified physical delay-reason telemetry.
- Not implemented: restaurant menu/catalog price validation, rate limiting, batching, surge-aware dispatch, full integration race tests, and the 100-rider/300-order load test.
- Partial: Offer expiry and manual dispatch retry were tested. Automatic retry after expiry needs further integration verification.

## Security notes

Do not commit `.env`; use `.env.example` only. Rotate any credentials that were accidentally shared. `ENABLE_EVAL_ACTORS` should be enabled only on the evaluation deployment. Keep the required webhook test secret only where the evaluator needs it.

## Evaluation Test Logins

Evaluation accounts are generated dynamically using:

`POST /api/eval/actors`

Set `ENABLE_EVAL_ACTORS=true` on the evaluation deployment.

The endpoint returns customer, restaurant and rider IDs with JWT access tokens. Use these tokens as Bearer tokens for protected APIs.

## AI Usage Log

ChatGPT was used during development for:

- Architecture discussion and code explanations.
- Coding assistance and debugging.
- Documentation preparation.
- API testing guidance.

The developer reviewed the implementation and manually tested the API workflows.

The support module uses deterministic database-backed tools:

- get_order_status
- get_rider_location
- classify_delay_stage

It does not currently integrate an external LLM.

# Tomato Live Architecture

## Request and Event Flow

```mermaid
flowchart LR
  C[Customer / Restaurant / Rider] --> API[FastAPI Order API]
  P[Payment Provider] --> WH[Signed Payment Webhook]
  WH --> API
  API --> PG[(PostgreSQL)]
  API --> R[(Redis GEO + TTL)]
  API --> Q[Redis Celery Queue]
  Q --> W[Celery Dispatch Worker]
  W --> PG
  W --> R
  C --> SSE[SSE Tracking Endpoint]
  SSE --> PG
```

## Main Records

- `users`: identity, password hash, role.
- `restaurants`: restaurant owner and coordinates.
- `riders`: capacity, active load, availability, last location and heartbeat.
- `orders` / `order_items`: customer, restaurant, lifecycle, total and delivery coordinates.
- `payments` / `webhook_events`: payment state and idempotent provider event IDs.
- `offers`: rider offer, status and expiry.
- `rider_locations`: location history; Redis GEO stores latest searchable coordinates and heartbeat keys expire.
- `idempotency_records`: customer + request key uniqueness and request fingerprint.

## Concurrency and Lifecycle

PostgreSQL row locks serialize dispatch for the same order and serialize acceptance against the rider row.

The offer is accepted only if it is pending, has not expired, the order is READY and unassigned, and the rider has remaining capacity. Late acceptance is rejected.

Celery Beat is configured to schedule offer expiry and recovery tasks. Offer expiry and manual dispatch retry were tested. Automatic re-enqueue after offer expiry needs further integration verification.

A live pending offer prevents another offer from being created for the same order.

The order transitions are:

`PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`

Restaurant acceptance is blocked until the signed payment webhook confirms the matching amount.

## Trade-offs and Known Limitations

- Dispatch candidates are currently selected using fresh PostgreSQL rider rows and Haversine distance. Redis GEO stores latest locations but is not the candidate query source.
- SSE emits database snapshots every five seconds. Redis Pub/Sub fan-out is not implemented.
- ETA uses straight-line distance and a fixed 15 km/h assumption, not road-network routing.
- Support uses explicit database-backed tools. It does not call an external generative AI model.
- Menu/catalog pricing is not implemented. Production must validate item prices against restaurant-owned catalog data.
- Current tests are smoke/contract tests, not a full PostgreSQL concurrency or load test.
- Schema creation uses SQLAlchemy `create_all`; production should use Alembic migrations.
