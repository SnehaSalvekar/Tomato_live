from celery import Celery
from datetime import datetime, timezone
from app.config import settings
from app.database import SessionLocal
from app.dispatch import offer_next_rider
from app.models import Order, OrderStatus, Offer

celery_app = Celery("tomato_live", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    timezone="UTC",
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    beat_schedule={
        "expire-rider-offers-every-5-seconds": {
            "task": "expire_offers",
            "schedule": 5.0,
        },
        "recover-ready-orders-every-10-seconds": {
            "task": "dispatch_unassigned_orders",
            "schedule": 10.0,
        },
    },
)

@celery_app.task(name="dispatch_order", bind=True, max_retries=5, default_retry_delay=3)
def dispatch_order(self, order_id: int):
    db = SessionLocal()
    try:
        return offer_next_rider(db, order_id)
    except Exception as exc:
        raise self.retry(exc=exc)
    finally:
        db.close()

@celery_app.task(name="expire_offers")
def expire_offers():
    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        expired = db.query(Offer).filter(Offer.status == "PENDING", Offer.expires_at <= now).all()
        order_ids = sorted({offer.order_id for offer in expired})
        for offer in expired:
            offer.status = "EXPIRED"
        db.commit()
        for order_id in order_ids:
            dispatch_order.delay(order_id)
        return len(expired)
    finally:
        db.close()

@celery_app.task(name="dispatch_unassigned_orders")
def dispatch_unassigned_orders():
    db = SessionLocal()
    try:
        order_ids = [row[0] for row in db.query(Order.id).filter(
            Order.status == OrderStatus.READY, Order.rider_id.is_(None)
        ).all()]
        for order_id in order_ids:
            dispatch_order.delay(order_id)
        return len(order_ids)
    finally:
        db.close()
