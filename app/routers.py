import asyncio
import hashlib
import hmac
import json
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import SessionLocal, get_db
from app.dispatch import accept_offer, distance_km
from app.models import (
    IdempotencyRecord, Offer, Order, OrderItem, OrderStatus, Payment,
    Restaurant, Rider, RiderLocation, Role, User, WebhookEvent,
)
from app.redis_client import client as redis_client
from app.schemas import (
    AskIn, LocationIn, LoginIn, OrderCreate, RegisterIn, RestaurantCreate, StatusIn, EvalActorsIn,
)
from app.security import create_token, current_user, hash_password, require_roles, verify_password
from app.worker import dispatch_order

api = APIRouter(prefix="/api")

def err(status: int, code: str, message: str):
    raise HTTPException(status_code=status, detail={"error": code, "message": message})

@api.post("/auth/register", status_code=201)
def register(data: RegisterIn, db: Session = Depends(get_db)):
    # Admin privileges must never be self-assigned through public registration.
    if data.role == "admin":
        err(403, "admin_registration_disabled", "Admin accounts must be provisioned securely")
    if db.query(User).filter(User.email == data.email).first():
        err(409, "duplicate_user", "Email already registered")
    user = User(name=data.name, email=data.email, password_hash=hash_password(data.password), role=Role(data.role))
    db.add(user)
    try:
        db.flush()
        if user.role == Role.rider:
            db.add(Rider(user_id=user.id, capacity=2, active_load=0, is_available=True))
        db.commit()
    except IntegrityError:
        db.rollback()
        err(409, "duplicate_user", "Email already registered")
    db.refresh(user)
    result = {"id": user.id, "email": user.email, "role": user.role.value}
    if user.role == Role.rider:
        rider = db.query(Rider).filter_by(user_id=user.id).first()
        result["rider_id"] = rider.id
    return result

@api.post("/auth/login")
def login(data: LoginIn, db: Session = Depends(get_db)):
    user = db.query(User).filter(User.email == data.email).first()
    if not user or not verify_password(data.password, user.password_hash):
        err(401, "invalid_credentials", "Email or password is incorrect")
    result = {"access_token": create_token(user.id, user.role.value), "token_type": "bearer", "user_id": user.id, "role": user.role.value}
    if user.role == Role.rider:
        rider = db.query(Rider).filter_by(user_id=user.id).first()
        if rider:
            result["rider_id"] = rider.id
    return result

@api.post("/restaurants")
def create_restaurant(data: RestaurantCreate, user=Depends(require_roles("restaurant")), db: Session = Depends(get_db)):
    if db.query(Restaurant).filter_by(user_id=user.id).first():
        err(409, "restaurant_exists", "Restaurant profile already exists")
    restaurant = Restaurant(user_id=user.id, **data.model_dump())
    db.add(restaurant)
    db.commit()
    db.refresh(restaurant)
    return {"id": restaurant.id, "name": restaurant.name}

@api.post("/orders", status_code=201)
def create_order(
    data: OrderCreate,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=255),
    user=Depends(require_roles("customer")),
    db: Session = Depends(get_db),
):
    restaurant = db.get(Restaurant, data.restaurant_id)
    if not restaurant:
        err(404, "restaurant_not_found", "Restaurant not found")
    payload = data.model_dump(mode="json")
    request_hash = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    existing = db.query(IdempotencyRecord).filter_by(customer_id=user.id, key=idempotency_key).first()
    if existing:
        if existing.request_hash != request_hash:
            err(409, "idempotency_conflict", "Key was used with a different request")
        order = db.get(Order, existing.order_id)
        return {"id": order.id, "status": order.status.value, "total": float(order.total)}
    total = sum(Decimal(str(item.unit_price)) * item.quantity for item in data.items)
    order = Order(
        customer_id=user.id, restaurant_id=restaurant.id, status=OrderStatus.PLACED,
        total=total, delivery_lat=data.delivery_lat, delivery_lng=data.delivery_lng,
        idempotency_key=idempotency_key,
    )
    db.add(order)
    try:
        db.flush()
        for item in data.items:
            db.add(OrderItem(order_id=order.id, name=item.name, quantity=item.quantity, unit_price=item.unit_price))
        db.add(Payment(order_id=order.id, amount=total, status="PENDING"))
        db.add(IdempotencyRecord(customer_id=user.id, key=idempotency_key, request_hash=request_hash, order_id=order.id))
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.query(IdempotencyRecord).filter_by(customer_id=user.id, key=idempotency_key).first()
        if existing and existing.request_hash == request_hash:
            order = db.get(Order, existing.order_id)
            return {"id": order.id, "status": order.status.value, "total": float(order.total)}
        if existing:
            err(409, "idempotency_conflict", "Key was used with a different request")
        raise
    db.refresh(order)
    return {"id": order.id, "status": order.status.value, "total": float(order.total), "payment_status": "PENDING"}

@api.post("/orders/{order_id}/status")
def update_status(order_id: int, data: StatusIn, user=Depends(current_user), db: Session = Depends(get_db)):
    order = db.execute(select(Order).where(Order.id == order_id).with_for_update()).scalar_one_or_none()
    if not order:
        err(404, "order_not_found", "Order not found")
    role = user.role.value
    if role == "restaurant":
        restaurant = db.query(Restaurant).filter_by(user_id=user.id).first()
        if not restaurant or restaurant.id != order.restaurant_id:
            err(403, "forbidden", "Not your restaurant's order")
        allowed = {"PLACED": {"ACCEPTED"}, "ACCEPTED": {"READY"}}
    elif role == "rider":
        rider = db.query(Rider).filter_by(user_id=user.id).first()
        if not rider or rider.id != order.rider_id:
            err(403, "forbidden", "Not assigned to this order")
        allowed = {"READY": {"PICKED_UP"}, "PICKED_UP": {"DELIVERED"}}
    elif role == "customer":
        if user.id != order.customer_id:
            err(403, "forbidden", "Not your order")
        allowed = {"PLACED": {"CANCELLED"}, "ACCEPTED": {"CANCELLED"}}
    elif role == "admin":
        allowed = {"PLACED": {"CANCELLED"}, "ACCEPTED": {"CANCELLED"}, "READY": {"CANCELLED"}}
    else:
        err(403, "forbidden", "Role cannot update status")
    target, current = data.status, order.status.value
    if target not in allowed.get(current, set()):
        err(409, "invalid_transition", f"Cannot move order from {current} to {target}")
    if target == "ACCEPTED":
        payment = db.query(Payment).filter_by(order_id=order.id).first()
        if not payment or payment.status != "SUCCEEDED":
            err(409, "payment_required", "Payment must succeed before acceptance")
    order.status = OrderStatus(target)
    if target == "CANCELLED":
        db.query(Offer).filter(Offer.order_id == order.id, Offer.status == "PENDING").update({"status": "CANCELLED"})
    if target in {"DELIVERED", "CANCELLED"} and order.rider_id:
        rider = db.execute(select(Rider).where(Rider.id == order.rider_id).with_for_update()).scalar_one_or_none()
        if rider:
            rider.active_load = max(0, rider.active_load - 1)
            rider.is_available = rider.active_load < rider.capacity
    db.commit()
    dispatch_enqueued = None
    if target == "READY":
        try:
            dispatch_order.delay(order.id)
            dispatch_enqueued = True
        except Exception:
            # The scheduled recovery task will retry READY, unassigned orders.
            dispatch_enqueued = False
    return {"id": order.id, "status": order.status.value, "total": float(order.total), "dispatch_enqueued": dispatch_enqueued}

@api.post("/riders/{rider_id}/location")
def rider_location(rider_id: int, data: LocationIn, user=Depends(require_roles("rider")), db: Session = Depends(get_db)):
    rider = db.query(Rider).filter_by(id=rider_id, user_id=user.id).first()
    if not rider:
        err(404, "rider_not_found", "Rider profile not found")
    now = datetime.now(timezone.utc)
    rider.lat, rider.lng, rider.last_seen = data.lat, data.lng, now
    db.add(RiderLocation(rider_id=rider.id, lat=data.lat, lng=data.lng, recorded_at=now))
    db.commit()
    try:
        redis_client.geoadd("riders:geo", [(data.lng, data.lat, str(rider.id))])
        redis_client.setex(f"rider:{rider.id}:last_seen", settings.location_ttl_seconds, now.isoformat())
    except Exception:
        pass
    return {"rider_id": rider.id, "updated": True}

@api.get("/riders/{rider_id}/offers")
def rider_offers(rider_id: int, user=Depends(require_roles("rider")), db: Session = Depends(get_db)):
    rider = db.query(Rider).filter_by(id=rider_id, user_id=user.id).first()
    if not rider:
        err(404, "rider_not_found", "Rider not found")
    offers = db.query(Offer).filter_by(rider_id=rider_id, status="PENDING").filter(Offer.expires_at > datetime.now(timezone.utc)).all()
    return {"offers": [{"offer_id": offer.id, "order_id": offer.order_id} for offer in offers]}

@api.post("/riders/{rider_id}/offers/{offer_id}/accept")
def rider_accept(rider_id: int, offer_id: int, user=Depends(require_roles("rider")), db: Session = Depends(get_db)):
    rider = db.query(Rider).filter_by(id=rider_id, user_id=user.id).first()
    if not rider:
        err(404, "rider_not_found", "Rider not found")
    order = accept_offer(db, rider_id, offer_id)
    if not order:
        err(409, "offer_unavailable", "Offer expired, cancelled, or no longer available")
    return {"order_id": order.id, "rider_id": rider_id, "status": "ASSIGNED"}

@api.get("/orders/{order_id}")
def get_order(order_id: int, user=Depends(current_user), db: Session = Depends(get_db)):
    order = db.get(Order, order_id)
    if not order:
        err(404, "order_not_found", "Order not found")
    if user.role.value != "admin" and user.id != order.customer_id:
        if user.role.value == "restaurant":
            restaurant = db.query(Restaurant).filter_by(user_id=user.id).first()
            if not restaurant or restaurant.id != order.restaurant_id:
                err(403, "forbidden", "Not your order")
        elif user.role.value == "rider":
            rider = db.query(Rider).filter_by(user_id=user.id).first()
            if not rider or rider.id != order.rider_id:
                err(403, "forbidden", "Not your order")
        else:
            err(403, "forbidden", "Not your order")
    return {"id": order.id, "status": order.status.value, "total": float(order.total), "rider_id": order.rider_id}

@contextmanager
def session_scope():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()

def estimate_eta(rider, order):
    if not rider or rider.lat is None or rider.lng is None:
        return None
    # Straight-line estimate assumes 15 km/h in-city average; road routing is not configured.
    return max(1, round(distance_km(rider.lat, rider.lng, order.delivery_lat, order.delivery_lng) / 0.25))

@api.get("/orders/{order_id}/track")
async def track_order(order_id: int, user=Depends(current_user), db: Session = Depends(get_db)):
    order = db.get(Order, order_id)
    if not order or (user.role.value not in {"admin", "customer"} or (user.role.value == "customer" and order.customer_id != user.id)):
        err(404, "order_not_found", "Order not found")
    async def events():
        last = None
        for _ in range(120):
            with session_scope() as session:
                current = session.get(Order, order_id)
                rider = session.get(Rider, current.rider_id) if current and current.rider_id else None
                payload = {
                    "order_id": order_id,
                    "status": current.status.value if current else "UNKNOWN",
                    "rider_location": {"lat": rider.lat, "lng": rider.lng} if rider and rider.lat is not None else None,
                    "eta_minutes": estimate_eta(rider, current) if rider else None,
                }
            encoded = json.dumps(payload)
            if encoded != last:
                yield f"event: tracking\ndata: {encoded}\n\n"
                last = encoded
            await asyncio.sleep(5)
    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@api.post("/payments/webhook")
async def payment_webhook(request: Request, x_signature: str = Header(alias="X-Signature"), db: Session = Depends(get_db)):
    raw = await request.body()
    try:
        parts = dict(piece.strip().split("=", 1) for piece in x_signature.split(","))
        timestamp, signature = parts["t"], parts["v1"]
        if abs(int(time.time()) - int(timestamp)) > 300:
            err(401, "stale_webhook", "Webhook timestamp outside tolerance")
        expected = hmac.new(settings.webhook_secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            err(401, "invalid_signature", "Webhook signature invalid")
        event = json.loads(raw)
        event_id = str(event["id"])
        event_type = event.get("type")
        data = event["data"]
        order_id = int(data["order_id"])
        amount = Decimal(str(data["amount"]))
    except HTTPException:
        raise
    except Exception:
        err(400, "invalid_webhook", "Malformed signature or JSON")
    if not event_id or len(event_id) > 255:
        err(400, "invalid_webhook", "A valid event id is required")
    if event_type != "payment.succeeded":
        return {"received": True, "ignored": True}
    if db.query(WebhookEvent).filter_by(event_id=event_id).first():
        return {"received": True, "duplicate": True}
    payment = db.execute(select(Payment).where(Payment.order_id == order_id).with_for_update()).scalar_one_or_none()
    if not payment:
        err(404, "payment_not_found", "Payment not found")
    # Recheck after locking the payment row to make concurrent replays idempotent.
    if db.query(WebhookEvent).filter_by(event_id=event_id).first():
        return {"received": True, "duplicate": True}
    if amount != Decimal(str(payment.amount)):
        err(400, "amount_mismatch", "Payment amount does not match")
    order = db.get(Order, order_id)
    if order.status == OrderStatus.CANCELLED:
        err(409, "order_cancelled", "Payment cannot be applied to a cancelled order")
    payment.status = "SUCCEEDED"
    payment.provider_reference = event_id
    db.add(WebhookEvent(event_id=event_id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if db.query(WebhookEvent).filter_by(event_id=event_id).first():
            return {"received": True, "duplicate": True}
        raise
    return {"received": True, "processed": True}

# Small, explicit data tools keep support answers grounded in persisted order records.
def tool_get_order_status(db: Session, order_id: int):
    order = db.get(Order, order_id)
    if not order:
        return None
    payment = db.query(Payment).filter_by(order_id=order_id).first()
    return {"id": order.id, "status": order.status.value, "total": float(order.total),
            "rider_id": order.rider_id, "payment_status": payment.status if payment else "UNKNOWN", "order": order}

def tool_get_rider_location(db: Session, rider_id: int):
    rider = db.get(Rider, rider_id)
    if not rider or rider.lat is None or rider.lng is None:
        return None
    return {"lat": rider.lat, "lng": rider.lng, "last_seen": rider.last_seen}

def tool_classify_delay(order, payment_status: str):
    # This classifies the observed workflow stage, not an unverified real-world cause.
    if payment_status != "SUCCEEDED": return "PAYMENT_NOT_CONFIRMED"
    if order.status == OrderStatus.PLACED: return "AWAITING_RESTAURANT_ACCEPTANCE"
    if order.status == OrderStatus.ACCEPTED: return "RESTAURANT_PREPARATION"
    if order.status == OrderStatus.READY and order.rider_id is None: return "AWAITING_RIDER_ASSIGNMENT"
    if order.status == OrderStatus.READY and order.rider_id is not None: return "RIDER_ASSIGNED_AWAITING_PICKUP"
    if order.status == OrderStatus.PICKED_UP: return "RIDER_EN_ROUTE"
    return "NO_ACTIVE_DELIVERY_DELAY_INDICATED"

@api.post("/support/ask")
def support_ask(data: AskIn, user=Depends(current_user), db: Session = Depends(get_db)):
    question = data.question.lower()
    match = re.search(r"\b(\d+)\b", question)
    order_id = int(match.group(1)) if match else None
    asks_where = any(term in question for term in ("where", "status", "track", "order"))
    asks_delay = any(term in question for term in ("late", "delay", "why"))
    if not (asks_where or asks_delay or order_id):
        return {"answer": "Ask where your order is or why it may be delayed. Include an order ID or ask about your latest order.", "tool_calls": []}
    if order_id is None:
        order = db.query(Order).filter_by(customer_id=user.id).order_by(Order.created_at.desc()).first()
        order_id = order.id if order else None
    if order_id is None:
        return {"answer": "There are no orders associated with your account.", "tool_calls": ["get_latest_customer_order"]}
    result = tool_get_order_status(db, order_id)
    if not result or (user.role.value != "admin" and result["order"].customer_id != user.id):
        return {"answer": "I could not find an order matching that ID in your account.", "tool_calls": ["get_order_status"]}
    order = result["order"]
    rider_location = tool_get_rider_location(db, order.rider_id) if order.rider_id else None
    classification = tool_classify_delay(order, result["payment_status"])
    answer = f"Order {order.id} is {order.status.value}. Payment status: {result['payment_status']}."
    if rider_location:
        answer += f" Latest stored rider location: latitude {rider_location['lat']}, longitude {rider_location['lng']}."
    elif order.rider_id:
        answer += " No rider location is currently available."
    else:
        answer += " A rider has not been assigned yet."
    if asks_delay:
        answer += f" Current workflow classification: {classification}. This is based on recorded order data; no other delay cause is confirmed."
    return {"answer": answer, "order_id": order.id, "status": order.status.value,
            "delay_classification": classification,
            "tool_calls": ["get_order_status", "get_rider_location", "classify_delay_stage"]}

@api.post("/eval/actors")
def eval_actors(data: EvalActorsIn, db: Session = Depends(get_db)):
    if not settings.enable_eval_actors:
        err(404, "not_found", "Evaluation hooks are disabled")
    near = data.near
    result = {"riders": [], "restaurants": [], "customers": []}
    suffix = time.time_ns()
    for index in range(data.customers):
        user = User(name=f"Eval Customer {index}", email=f"eval_customer_{index}_{suffix}@example.test", password_hash=hash_password("EvalPass123!"), role=Role.customer)
        db.add(user)
        db.flush()
        result["customers"].append({"id": user.id, "token": create_token(user.id, "customer")})
    for index in range(data.restaurants):
        user = User(name=f"Eval Restaurant {index}", email=f"eval_restaurant_{index}_{suffix}@example.test", password_hash=hash_password("EvalPass123!"), role=Role.restaurant)
        db.add(user)
        db.flush()
        restaurant = Restaurant(user_id=user.id, name=f"Eval Restaurant {index}", lat=near.lat, lng=near.lng)
        db.add(restaurant)
        db.flush()
        result["restaurants"].append({"id": restaurant.id, "token": create_token(user.id, "restaurant")})
    for index in range(data.riders):
        user = User(name=f"Eval Rider {index}", email=f"eval_rider_{index}_{suffix}@example.test", password_hash=hash_password("EvalPass123!"), role=Role.rider)
        db.add(user)
        db.flush()
        rider = Rider(user_id=user.id, capacity=data.rider_capacity, active_load=0, is_available=True,
                      last_seen=datetime.now(timezone.utc), lat=near.lat + index * 0.0001, lng=near.lng)
        db.add(rider)
        db.flush()
        result["riders"].append({"id": rider.id, "token": create_token(user.id, "rider"), "capacity": rider.capacity})
    db.commit()
    for rider_info in result["riders"]:
        try:
            rider = db.get(Rider, rider_info["id"])
            redis_client.geoadd("riders:geo", [(rider.lng, rider.lat, str(rider.id))])
            redis_client.setex(f"rider:{rider.id}:last_seen", settings.location_ttl_seconds, rider.last_seen.isoformat())
        except Exception:
            pass
    return result
