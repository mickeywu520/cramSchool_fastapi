"""Meal ordering models: 商家品項、每日菜單、訂餐、加值、每日鎖定。"""

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class MealItem(Base):
    """商家管理：可選品項（最多 100 筆，上限在 router 檢查）。"""

    __tablename__ = "meal_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class MealDailyMenu(Base):
    """每個教室、每天一家店、一個金額（品項與金額為快照，刪除商家品項不影響歷史）。"""

    __tablename__ = "meal_daily_menus"
    __table_args__ = (UniqueConstraint("branch_id", "menu_date", name="uq_meal_daily_menu"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    branch_id: Mapped[int] = mapped_column(Integer, ForeignKey("branches.id"), nullable=False)
    menu_date: Mapped[date] = mapped_column(Date, nullable=False)
    item_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("meal_items.id"), nullable=True)
    item_name: Mapped[str] = mapped_column(String(100), nullable=False)
    price: Mapped[int] = mapped_column(Integer, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class MealOrder(Base):
    """學生某天的訂餐；status 為 ordered 或 cancelled（保留取消紀錄）。"""

    __tablename__ = "meal_orders"
    __table_args__ = (UniqueConstraint("student_id", "order_date", name="uq_meal_order"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    student_id: Mapped[int] = mapped_column(Integer, ForeignKey("students.id"), nullable=False)
    order_date: Mapped[date] = mapped_column(Date, nullable=False)
    branch_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("branches.id"), nullable=True)
    item_name: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    price: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="ordered")
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


class MealTopup(Base):
    """老師在櫃台代收後 key-in 的加值紀錄。"""

    __tablename__ = "meal_topups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    student_id: Mapped[int] = mapped_column(Integer, ForeignKey("students.id"), nullable=False)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    topup_date: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class MealRoster(Base):
    """訂餐名單：老師在訂餐表按 + 加入的學生（依教室保存，不自動帶入全部學生）。"""

    __tablename__ = "meal_roster"
    __table_args__ = (UniqueConstraint("branch_id", "student_id", name="uq_meal_roster"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    branch_id: Mapped[int] = mapped_column(Integer, ForeignKey("branches.id"), nullable=False)
    student_id: Mapped[int] = mapped_column(Integer, ForeignKey("students.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class MealSetting(Base):
    """訂餐系統設定（目前只有家長異動截止時間，全系統一組）。"""

    __tablename__ = "meal_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cutoff_hour: Mapped[int] = mapped_column(Integer, nullable=False, default=16)
    cutoff_minute: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class MealLock(Base):
    """老師鎖定某教室某天的訂餐；存在即代表鎖定，解鎖＝刪除。"""

    __tablename__ = "meal_locks"
    __table_args__ = (UniqueConstraint("branch_id", "lock_date", name="uq_meal_lock"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    branch_id: Mapped[int] = mapped_column(Integer, ForeignKey("branches.id"), nullable=False)
    lock_date: Mapped[date] = mapped_column(Date, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
