# Review notes for the updated Tomato Live project

## Changes made in this pass

- Removed the uploaded `.env` from the deliverable and added `.env`/secret exclusions to Git and Docker ignore files.
- Changed `.env.example` to use Docker Compose service names (`db`, `redis`).
- Blocked public self-registration as `admin`; rider registration creates a rider profile.
- Added database-backed state transitions for restaurant acceptance after payment and rider pickup/delivery.
- Added cancellation cleanup for pending offers and release of rider capacity when an assigned order is cancelled or delivered.
- Added a live-offer guard so the worker does not create multiple simultaneous pending offers for one order.
- Added periodic Celery Beat tasks for offer expiry and recovery of READY/unassigned orders.
- Added Redis GEO nearest-candidate lookup with PostgreSQL fallback, while validating rider freshness and capacity under row locks.
- Added a second replay check and unique-event race handling for signed payment webhooks.
- Standardized HTTP and validation error response formats.
- Added database-backed support tools and an evidence-based workflow-stage classification. No unverified real-world delay reason is invented.
- Added `ARCHITECTURE.md` and expanded README feature-status notes.
- Added two distance calculation unit tests.

## Verification performed in this workspace

- Python syntax compilation passed (`python -m compileall -q app tests`).
- Distance calculation tests passed (2 tests) using SQLite configuration.
- Full API, PostgreSQL locking, Redis GEO and Celery integration tests were not run in this workspace because the runtime did not have the project's full pinned dependencies and service stack available.

## Important remaining work before submission

- Run all integration tests against PostgreSQL and Redis; add race tests for parallel dispatch and rider capacity.
- Run the required 100-rider / 300-order load simulation.
- Deploy API, PostgreSQL, Redis and the Celery worker; verify in an incognito browser.
- The support endpoint is deterministic tool-grounded support, not an external LLM integration.
- ETA is a straight-line estimate, SSE polls snapshots, and rider location history needs retention/partitioning for production.
- Add menu/catalog price validation, admin provisioning, rate limiting, and operational monitoring.
