"""訂餐系統商業邏輯：餘額、家長可異動判斷、家長總覽。"""

from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.meal import MealDailyMenu, MealLock, MealOrder, MealRoster, MealSetting, MealTopup
from app.models.student import Student
from app.services.attendance_service import TAIPEI_TZ

MAX_ITEMS = 100
DEFAULT_CUTOFF_HOUR = 16
DEFAULT_CUTOFF_MINUTE = 0


def taipei_now() -> datetime:
    return datetime.now(TAIPEI_TZ)


async def get_cutoff(db: AsyncSession) -> tuple[int, int]:
    setting = (
        await db.execute(select(MealSetting).order_by(MealSetting.id).limit(1))
    ).scalar_one_or_none()
    if setting is None:
        return DEFAULT_CUTOFF_HOUR, DEFAULT_CUTOFF_MINUTE
    return setting.cutoff_hour, setting.cutoff_minute


def is_parent_editable(
    now: datetime,
    order_date: date,
    locked: bool,
    cutoff_hour: int = DEFAULT_CUTOFF_HOUR,
    cutoff_minute: int = DEFAULT_CUTOFF_MINUTE,
) -> bool:
    """家長只能在老師設定的當天截止時間前異動且該日未被鎖定；過的日期不可改。"""
    if locked or order_date < now.date():
        return False
    if order_date == now.date() and now.time() >= time(cutoff_hour, cutoff_minute):
        return False
    return True


async def compute_balance(db: AsyncSession, student_id: int, before: date | None = None) -> int:
    """目前餘額 = 加值合計 − 已訂餐金額合計（可為負）。before 為不含該日之前。"""
    topup_q = select(func.coalesce(func.sum(MealTopup.amount), 0)).where(MealTopup.student_id == student_id)
    order_q = select(func.coalesce(func.sum(MealOrder.price), 0)).where(
        MealOrder.student_id == student_id, MealOrder.status == "ordered"
    )
    if before is not None:
        topup_q = topup_q.where(MealTopup.topup_date < before)
        order_q = order_q.where(MealOrder.order_date < before)
    topups = (await db.execute(topup_q)).scalar_one()
    spent = (await db.execute(order_q)).scalar_one()
    return int(topups) - int(spent)


async def get_menu(db: AsyncSession, branch_id: int | None, menu_date: date) -> MealDailyMenu | None:
    if branch_id is None:
        return None
    result = await db.execute(
        select(MealDailyMenu).where(
            MealDailyMenu.branch_id == branch_id, MealDailyMenu.menu_date == menu_date
        )
    )
    return result.scalar_one_or_none()


async def is_locked(db: AsyncSession, branch_id: int | None, lock_date: date) -> bool:
    if branch_id is None:
        return False
    result = await db.execute(
        select(MealLock.id).where(MealLock.branch_id == branch_id, MealLock.lock_date == lock_date)
    )
    return result.scalar_one_or_none() is not None


async def clear_order(db: AsyncSession, student_id: int, order_date: date) -> None:
    result = await db.execute(
        select(MealOrder).where(MealOrder.student_id == student_id, MealOrder.order_date == order_date)
    )
    order = result.scalar_one_or_none()
    if order:
        await db.delete(order)


async def upsert_order(
    db: AsyncSession,
    student: Student,
    menu: MealDailyMenu,
    status: str | None,
    actor: str,
) -> MealOrder | None:
    """寫入/更新/清除訂餐；status=None 代表清除。品項與金額取自當日菜單快照。"""
    result = await db.execute(
        select(MealOrder).where(
            MealOrder.student_id == student.id, MealOrder.order_date == menu.menu_date
        )
    )
    order = result.scalar_one_or_none()
    if status is None:
        if order:
            await db.delete(order)
        return None
    if order is None:
        order = MealOrder(student_id=student.id, order_date=menu.menu_date)
        db.add(order)
    order.branch_id = menu.branch_id
    order.item_name = menu.item_name
    order.price = menu.price
    order.note = menu.note
    order.status = status
    order.updated_by = actor
    return order


async def resolve_branch_id(db: AsyncSession, student: Student) -> int | None:
    """訂餐所屬教室：以老師加入的訂餐名單為準，沒加入才退回學生本身的教室。"""
    rostered = (
        await db.execute(
            select(MealRoster.branch_id)
            .where(MealRoster.student_id == student.id)
            .order_by(MealRoster.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    return rostered if rostered is not None else student.branch_id


async def parent_overview(db: AsyncSession, student: Student, now: datetime) -> dict:
    today = now.date()
    branch_id = await resolve_branch_id(db, student)
    cutoff_hour, cutoff_minute = await get_cutoff(db)
    days: list[dict] = []
    history: list[dict] = []

    if branch_id is not None:
        end = today + timedelta(days=30)
        menus = (
            await db.execute(
                select(MealDailyMenu)
                .where(
                    MealDailyMenu.branch_id == branch_id,
                    MealDailyMenu.menu_date >= today,
                    MealDailyMenu.menu_date <= end,
                )
                .order_by(MealDailyMenu.menu_date)
            )
        ).scalars().all()
        orders = (
            await db.execute(
                select(MealOrder).where(
                    MealOrder.student_id == student.id,
                    MealOrder.order_date >= today,
                    MealOrder.order_date <= end,
                )
            )
        ).scalars().all()
        locked_dates = set(
            (
                await db.execute(
                    select(MealLock.lock_date).where(
                        MealLock.branch_id == branch_id,
                        MealLock.lock_date >= today,
                        MealLock.lock_date <= end,
                    )
                )
            ).scalars().all()
        )
        order_map = {o.order_date: o for o in orders}
        for menu in menus:
            order = order_map.get(menu.menu_date)
            locked = menu.menu_date in locked_dates
            days.append(
                {
                    "date": menu.menu_date.isoformat(),
                    "weekday": menu.menu_date.isoweekday(),
                    "item_name": menu.item_name,
                    "price": menu.price,
                    "note": menu.note,
                    "status": order.status if order else None,
                    "locked": locked,
                    "editable": is_parent_editable(
                        now, menu.menu_date, locked, cutoff_hour, cutoff_minute
                    ),
                    "is_today": menu.menu_date == today,
                }
            )

    history_rows = (
        await db.execute(
            select(MealOrder)
            .where(
                MealOrder.student_id == student.id,
                MealOrder.order_date < today,
                MealOrder.status == "ordered",
            )
            .order_by(MealOrder.order_date.desc())
            .limit(60)
        )
    ).scalars().all()
    history = [
        {
            "date": r.order_date.isoformat(),
            "item_name": r.item_name,
            "price": r.price,
            "note": r.note,
        }
        for r in history_rows
    ]

    return {
        "student_id": student.id,
        "student_name": student.student_name,
        "student_number": student.student_number,
        "grade": student.grade,
        "balance": await compute_balance(db, student.id),
        "today": today.isoformat(),
        "cutoff_hour": cutoff_hour,
        "cutoff_minute": cutoff_minute,
        "days": days,
        "history": history,
    }
