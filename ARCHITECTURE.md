# Tomato Live Architecture

## Request and event flow

```mermaid
flowchart LR
  C[Customer / Restaurant / Rider] --> API[FastAPI Order API]
  API --> PG[(PostgreSQL)]
  API --> R[(Redis GEO + TTL)]
  API --> Q[Redis Celery Queue]
  Q --> W[Celery Dispatch Worker]
  W --> PG
  W --> R
  C --> SSE[SSE Tracking Endpoint]
  SSE --> PG
```

## Main records

- `users`: identity, password hash, role.
- `restaurants`: restaurant owner and coordinates.
- `riders`: capacity, active load, availability, last location and heartbeat.
- `orders` / `order_items`: customer, restaurant, lifecycle, total and delivery coordinates.
- `payments` / `webhook_events`: payment state and idempotent provider event IDs.
- `offers`: rider offer, status and expiry.
- `rider_locations`: location history; Redis GEO stores latest searchable coordinates and heartbeat keys expire.
- `idempotency_records`: customer + request key uniqueness and request fingerprint.

## Concurrency and lifecycle

PostgreSQL row locks serialize dispatch for the same order and serialize acceptance against the rider row. The offer is accepted only if it is still pending, has not expired, the order is still READY and unassigned, and the rider has remaining capacity. A late acceptance is rejected. The scheduled Celery tasks expire offers and re-enqueue READY, unassigned orders. A live pending offer prevents another offer being created for the same order.

The order transitions are `PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`; customer/ops cancellation is restricted to the configured early states. Restaurant acceptance is blocked until the signed payment webhook confirms the matching amount.

## Trade-offs and known limitations

- The dispatch candidate query currently filters fresh rider rows in PostgreSQL and calculates Haversine distance in the worker; Redis GEO is updated for latest location but is not yet the source of the candidate query. A production high-volume deployment should query Redis GEO or PostGIS and partition location history.
- SSE emits a fresh database snapshot every five seconds. Redis Pub/Sub event fan-out is not yet implemented.
- ETA uses straight-line distance and a fixed 15 km/h assumption, not road-network routing.
- Support uses explicit database-backed tools and returns a grounded workflow-stage classification. It does not call an external generative AI model and does not claim an unverified real-world delay cause.
- Menu/catalog pricing is not implemented; order item prices are supplied by the API caller. Production must validate them against restaurant-owned catalog data.
- The included tests are smoke/contract tests, not a full PostgreSQL load or dispatch-race suite. Run concurrency/load tests against PostgreSQL before claiming the 100-rider / 300-order target.
- Schema creation currently uses SQLAlchemy `create_all`; production should use Alembic migrations.
