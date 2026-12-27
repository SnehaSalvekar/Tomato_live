import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Order, Rider, Offer, OrderStatus


def distance_km(lat1, lon1, lat2, lon2):
    radius = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    delta_lat = math.radians(lat2 - lat1)
    delta_lng = math.radians(lon2 - lon1)
    value = math.sin(delta_lat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(delta_lng / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(value))


def _nearby_rider_ids(order):
    """Use Redis GEO for nearest candidates; return None to request DB fallback."""
    try:
        from app.redis_client import client as redis_client
        hits = redis_client.geosearch(
            "riders:geo",
            longitude=order.delivery_lng,
            latitude=order.delivery_lat,
            radius=settings.dispatch_radius_km,
            unit="km",
            sort="ASC",
        )
        rider_ids = [int(member) for member in hits]
        return rider_ids or None
    except Exception:
        return None


def offer_next_rider(db: Session, order_id: int):
    # Serialize dispatch decisions for an order. A pending offer is unique in effect.
    order = db.execute(select(Order).where(Order.id == order_id).with_for_update()).scalar_one_or_none()
    if not order or order.status != OrderStatus.READY or order.rider_id is not None:
        return None

    now = datetime.now(timezone.utc)
    db.query(Offer).filter(
        Offer.order_id == order_id, Offer.status == "PENDING", Offer.expires_at <= now
    ).update({"status": "EXPIRED"})

    active_offer = db.query(Offer).filter(
        Offer.order_id == order_id, Offer.status == "PENDING", Offer.expires_at > now
    ).first()
    if active_offer:
        db.commit()
        return active_offer.id

    already_offered = select(Offer.rider_id).where(Offer.order_id == order_id)
    nearby_ids = _nearby_rider_ids(order)
    base_query = select(Rider).where(
        Rider.is_available.is_(True),
        Rider.active_load < Rider.capacity,
        Rider.last_seen.is_not(None),
        Rider.last_seen >= now - timedelta(seconds=settings.location_ttl_seconds),
        ~Rider.id.in_(already_offered),
    )
    if nearby_ids is None:
        # Fallback keeps the API functional during Redis outages.
        possible_riders = db.execute(base_query).scalars().all()
        possible_riders.sort(key=lambda rider: distance_km(
            rider.lat or 0, rider.lng or 0, order.delivery_lat, order.delivery_lng
        ))
        ordered_ids = [rider.id for rider in possible_riders]
    else:
        ordered_ids = nearby_ids

    for rider_id in ordered_ids:
        rider = db.execute(
            select(Rider).where(Rider.id == rider_id).with_for_update(skip_locked=True)
        ).scalar_one_or_none()
        if not rider or not rider.is_available or rider.active_load >= rider.capacity:
            continue
        if not rider.last_seen or rider.last_seen < now - timedelta(seconds=settings.location_ttl_seconds):
            continue
        if rider.lat is None or rider.lng is None:
            continue
        if rider.id in db.scalars(already_offered).all():
            continue
        distance = distance_km(rider.lat, rider.lng, order.delivery_lat, order.delivery_lng)
        if distance > settings.dispatch_radius_km:
            continue
        offer = Offer(
            order_id=order.id,
            rider_id=rider.id,
            status="PENDING",
            expires_at=now + timedelta(seconds=settings.offer_timeout_seconds),
        )
        db.add(offer)
        db.commit()
        return offer.id

    db.commit()
    return None


def accept_offer(db: Session, rider_id: int, offer_id: int):
    now = datetime.now(timezone.utc)
    offer = db.execute(select(Offer).where(Offer.id == offer_id).with_for_update()).scalar_one_or_none()
    if not offer or offer.rider_id != rider_id or offer.status != "PENDING" or offer.expires_at <= now:
        if offer and offer.status == "PENDING" and offer.expires_at <= now:
            offer.status = "EXPIRED"
            db.commit()
        return None

    order = db.execute(select(Order).where(Order.id == offer.order_id).with_for_update()).scalar_one()
    rider = db.execute(select(Rider).where(Rider.id == rider_id).with_for_update()).scalar_one()
    if order.status != OrderStatus.READY or order.rider_id is not None or rider.active_load >= rider.capacity:
        offer.status = "REJECTED"
        db.commit()
        return None

    order.rider_id = rider.id
    rider.active_load += 1
    rider.is_available = rider.active_load < rider.capacity
    offer.status = "ACCEPTED"
    db.query(Offer).filter(
        Offer.order_id == order.id, Offer.id != offer.id, Offer.status == "PENDING"
    ).update({"status": "CANCELLED"})
    db.commit()
    return order
