from pydantic import BaseModel, EmailStr, Field
from typing import Literal

class RegisterIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    role: Literal["customer", "restaurant", "rider", "admin"]

class LoginIn(BaseModel):
    email: EmailStr
    password: str

class ItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    quantity: int = Field(ge=1, le=50)
    unit_price: float = Field(gt=0)

class OrderCreate(BaseModel):
    restaurant_id: int
    items: list[ItemIn] = Field(min_length=1)
    delivery_lat: float = Field(ge=-90, le=90)
    delivery_lng: float = Field(ge=-180, le=180)

class StatusIn(BaseModel):
    status: Literal["ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]

class LocationIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)

class AcceptIn(BaseModel):
    pass

class AskIn(BaseModel):
    question: str = Field(min_length=3, max_length=1000)

class RestaurantCreate(BaseModel):
    name: str
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class EvalNear(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)

class EvalActorsIn(BaseModel):
    riders: int = Field(default=0, ge=0, le=500)
    restaurants: int = Field(default=0, ge=0, le=100)
    customers: int = Field(default=0, ge=0, le=500)
    near: EvalNear = Field(default_factory=lambda: EvalNear(lat=22.7196, lng=75.8577))
    rider_capacity: int = Field(default=2, ge=1, le=20)
