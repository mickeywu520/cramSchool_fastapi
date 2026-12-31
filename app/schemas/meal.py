"""訂餐系統 request schemas。"""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class MealItemCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    price: int = Field(ge=0, le=100000)
    note: str | None = None


class MealItemUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    price: int | None = Field(default=None, ge=0, le=100000)
    note: str | None = None


class MenuSetRequest(BaseModel):
    branch_id: int
    date: date
    item_id: int


class AdminOrderRequest(BaseModel):
    student_id: int
    date: date
    status: Literal["ordered", "cancelled"] | None = None
    branch_id: int | None = None


class TopupRequest(BaseModel):
    student_id: int
    amount: int = Field(gt=0, le=100000)
    note: str | None = None


class LockRequest(BaseModel):
    branch_id: int
    date: date
    locked: bool


class RosterAddRequest(BaseModel):
    branch_id: int
    student_id: int


class CutoffSettingRequest(BaseModel):
    hour: int = Field(ge=0, le=23)
    minute: int = Field(ge=0, le=59)


class ParentOrderRequest(BaseModel):
    student_id: int
    date: date
    action: Literal["order", "cancel"]
