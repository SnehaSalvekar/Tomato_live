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

Lifecycle: `PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`. Payment must be SUCCEEDED before restaurant acceptance. Dispatch is queued to Celery, never performed in the order-status HTTP request. A PostgreSQL order-row lock prevents competing workers from creating multiple active offers for one order. Acceptance locks the offer, order and rider, verifies expiry/status/ownership/capacity, and increments rider load atomically. Offers expire after `OFFER_TIMEOUT_SECONDS`; scheduled Celery tasks advance to the next rider. Late acceptance is rejected.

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

POST /api/eval/actors

Set ENABLE_EVAL_ACTORS=true on the evaluation deployment.

The endpoint returns customer, restaurant and rider IDs
along with JWT access tokens.

Use the returned tokens as Bearer tokens for protected APIs.

## AI Usage Log

ChatGPT was used for:
- Architecture discussion and code explanations.
- Debugging and troubleshooting.
- Documentation preparation.
- API testing guidance.

The developer reviewed and manually tested the implementation.
The support module currently uses deterministic database-backed
tools and does not integrate an external LLM.
- get_rider_location
- classify_delay_stage

It does not currently use an external LLM.
