"""訂餐系統 router：老師後台（商家管理、學生訂餐）與家長端。"""

import calendar
from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.middleware.auth_middleware import require_student, require_teacher_or_admin
from app.models.branch import Branch
from app.models.meal import (
    MealDailyMenu,
    MealItem,
    MealLock,
    MealOrder,
    MealRoster,
    MealSetting,
    MealTopup,
)
from app.models.student import Student
from app.models.user import User
from app.schemas.meal import (
    AdminOrderRequest,
    CutoffSettingRequest,
    LockRequest,
    MealItemCreate,
    MealItemUpdate,
    MenuSetRequest,
    ParentOrderRequest,
    RosterAddRequest,
    TopupRequest,
)
from app.services import meal_service
from app.utils.exceptions import ConflictException, NotFoundException, ValidationException

router = APIRouter(prefix="/meals", tags=["Meals"])

_WEEKDAYS = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "日"}


def _item_dict(item: MealItem) -> dict:
    return {"id": item.id, "name": item.name, "price": item.price, "note": item.note}


def _actor(user: User) -> str:
    return (user.username or user.email or user.role)[:20]


async def _get_owned_student(db: AsyncSession, user_id: int, student_id: int | None) -> Student:
    """家長/學生本人只能存取自己的小孩；沿用 communication.py 的檢查方式。"""
    if student_id is not None:
        student = (await db.execute(select(Student).where(Student.id == student_id))).scalar_one_or_none()
        if student and (student.user_id == user_id or student.parent_user_id == user_id):
            return student
        raise NotFoundException("Student")
    student = (await db.execute(select(Student).where(Student.user_id == user_id))).scalar_one_or_none()
    if not student:
        student = (
            await db.execute(
                select(Student).where(Student.parent_user_id == user_id).order_by(Student.id.asc()).limit(1)
            )
        ).scalar_one_or_none()
    if not student:
        raise NotFoundException("Student")
    return student


# ── 商家管理 ──

@router.get("/admin/items")
async def list_items(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    items = (await db.execute(select(MealItem).order_by(MealItem.id))).scalars().all()
    return [_item_dict(i) for i in items]


@router.post("/admin/items", status_code=201)
async def create_item(
    data: MealItemCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    count = (await db.execute(select(func.count(MealItem.id)))).scalar_one()
    if count >= meal_service.MAX_ITEMS:
        raise ValidationException(f"品項最多 {meal_service.MAX_ITEMS} 筆")
    item = MealItem(name=data.name.strip(), price=data.price, note=(data.note or "").strip() or None)
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return _item_dict(item)


@router.put("/admin/items/{item_id}")
async def update_item(
    item_id: int,
    data: MealItemUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    item = (await db.execute(select(MealItem).where(MealItem.id == item_id))).scalar_one_or_none()
    if not item:
        raise NotFoundException("Item")
    changes = data.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] is not None:
        item.name = changes["name"].strip()
    if "price" in changes and changes["price"] is not None:
        item.price = changes["price"]
    if "note" in changes:
        item.note = (changes["note"] or "").strip() or None
    await db.commit()
    await db.refresh(item)
    return _item_dict(item)


@router.delete("/admin/items/{item_id}")
async def delete_item(
    item_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    item = (await db.execute(select(MealItem).where(MealItem.id == item_id))).scalar_one_or_none()
    if not item:
        raise NotFoundException("Item")
    await db.delete(item)
    await db.commit()
    return {"success": True}


# ── 學生訂餐（老師後台）──

@router.get("/admin/grid")
async def admin_grid(
    branch_id: int = Query(...),
    year: int = Query(..., ge=2000, le=2100),
    month: int = Query(..., ge=1, le=12),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    first = date(year, month, 1)
    last = date(year, month, calendar.monthrange(year, month)[1])

    students = (
        await db.execute(
            select(Student)
            .join(MealRoster, MealRoster.student_id == Student.id)
            .where(MealRoster.branch_id == branch_id)
            .order_by(Student.id)
        )
    ).scalars().all()
    ids = [s.id for s in students]

    menus = (
        await db.execute(
            select(MealDailyMenu).where(
                MealDailyMenu.branch_id == branch_id,
                MealDailyMenu.menu_date >= first,
                MealDailyMenu.menu_date <= last,
            )
        )
    ).scalars().all()
    menu_map = {m.menu_date: m for m in menus}
    locked_dates = set(
        (
            await db.execute(
                select(MealLock.lock_date).where(
                    MealLock.branch_id == branch_id,
                    MealLock.lock_date >= first,
                    MealLock.lock_date <= last,
                )
            )
        ).scalars().all()
    )

    orders_by_student: dict[int, dict[str, str]] = {sid: {} for sid in ids}
    ordered_dates_by_student: dict[int, list[date]] = {sid: [] for sid in ids}
    ordered_amount_by_date: dict[date, int] = {}
    topups_by_date: dict[date, int] = {}
    top_all: dict[int, int] = {}
    top_before: dict[int, int] = {}
    top_month: dict[int, int] = {}
    ord_all: dict[int, int] = {}
    ord_before: dict[int, int] = {}
    if ids:
        order_rows = (
            await db.execute(
                select(MealOrder).where(
                    MealOrder.student_id.in_(ids),
                    MealOrder.order_date >= first,
                    MealOrder.order_date <= last,
                )
            )
        ).scalars().all()
        for o in order_rows:
            orders_by_student[o.student_id][o.order_date.isoformat()] = o.status
            if o.status == "ordered":
                ordered_dates_by_student[o.student_id].append(o.order_date)
                ordered_amount_by_date[o.order_date] = ordered_amount_by_date.get(o.order_date, 0) + o.price

        topups_by_date = {
            row_date: int(amount)
            for row_date, amount in (
                await db.execute(
                    select(MealTopup.topup_date, func.sum(MealTopup.amount))
                    .where(MealTopup.student_id.in_(ids))
                    .group_by(MealTopup.topup_date)
                )
            ).all()
        }

        top_all = dict(
            (
                await db.execute(
                    select(MealTopup.student_id, func.sum(MealTopup.amount))
                    .where(MealTopup.student_id.in_(ids))
                    .group_by(MealTopup.student_id)
                )
            ).all()
        )
        top_before = dict(
            (
                await db.execute(
                    select(MealTopup.student_id, func.sum(MealTopup.amount))
                    .where(MealTopup.student_id.in_(ids), MealTopup.topup_date < first)
                    .group_by(MealTopup.student_id)
                )
            ).all()
        )
        top_month = dict(
            (
                await db.execute(
                    select(MealTopup.student_id, func.sum(MealTopup.amount))
                    .where(
                        MealTopup.student_id.in_(ids),
                        MealTopup.topup_date >= first,
                        MealTopup.topup_date <= last,
                    )
                    .group_by(MealTopup.student_id)
                )
            ).all()
        )
        ord_all = dict(
            (
                await db.execute(
                    select(MealOrder.student_id, func.sum(MealOrder.price))
                    .where(MealOrder.student_id.in_(ids), MealOrder.status == "ordered")
                    .group_by(MealOrder.student_id)
                )
            ).all()
        )
        ord_before = dict(
            (
                await db.execute(
                    select(MealOrder.student_id, func.sum(MealOrder.price))
                    .where(
                        MealOrder.student_id.in_(ids),
                        MealOrder.status == "ordered",
                        MealOrder.order_date < first,
                    )
                    .group_by(MealOrder.student_id)
                )
            ).all()
        )

    days = []
    # 餐費袋餘額：加值累計 − 該日之前的已訂餐金額（當天尚未扣款）；隔天起自動扣掉前一天金額
    running_topups = sum(int(v) for v in top_before.values())
    orders_before_day = sum(int(v) for v in ord_before.values())
    for i in range(1, last.day + 1):
        d = date(year, month, i)
        menu = menu_map.get(d)
        running_topups += topups_by_date.get(d, 0)
        meal_balance = running_topups - orders_before_day
        day_amount = ordered_amount_by_date.get(d, 0)
        days.append(
            {
                "date": d.isoformat(),
                "day": i,
                "weekday": d.isoweekday(),
                "locked": d in locked_dates,
                "meal_balance": meal_balance,
                "subtotal": meal_balance - day_amount,
                "menu": (
                    {
                        "item_id": menu.item_id,
                        "item_name": menu.item_name,
                        "price": menu.price,
                        "note": menu.note,
                    }
                    if menu
                    else None
                ),
            }
        )
        orders_before_day += day_amount

    student_rows = []
    for s in students:
        weekdays = sorted({d.isoweekday() for d in ordered_dates_by_student[s.id]})
        student_rows.append(
            {
                "id": s.id,
                "name": s.student_name,
                "order_weekdays": ", ".join(_WEEKDAYS[w] for w in weekdays),
                "month_start_balance": int(top_before.get(s.id, 0)) - int(ord_before.get(s.id, 0)),
                "current_balance": int(top_all.get(s.id, 0)) - int(ord_all.get(s.id, 0)),
                "topup_this_month": int(top_month.get(s.id, 0)),
                "orders": orders_by_student[s.id],
            }
        )

    return {
        "branch_id": branch_id,
        "year": year,
        "month": month,
        "days": days,
        "students": student_rows,
    }


@router.get("/admin/students")
async def search_students(
    branch_id: int = Query(...),
    q: str = Query(""),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    """訂餐名單 + 號彈窗：輸入名字帶出在籍相似學生（不綁教室，自習/沒課也可訂餐）。"""
    stmt = select(Student).where(Student.followup_status == "在籍")
    keyword = q.strip()
    if keyword:
        stmt = stmt.where(Student.student_name.contains(keyword))
    rows = (await db.execute(stmt.order_by(Student.student_name).limit(20))).scalars().all()
    roster_ids = set(
        (
            await db.execute(select(MealRoster.student_id).where(MealRoster.branch_id == branch_id))
        ).scalars().all()
    )
    return [
        {
            "id": s.id,
            "name": s.student_name,
            "grade": s.grade,
            "in_roster": s.id in roster_ids,
        }
        for s in rows
    ]


@router.post("/admin/roster", status_code=201)
async def add_to_roster(
    data: RosterAddRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    branch = (await db.execute(select(Branch).where(Branch.id == data.branch_id))).scalar_one_or_none()
    if not branch:
        raise NotFoundException("Branch")
    student = (await db.execute(select(Student).where(Student.id == data.student_id))).scalar_one_or_none()
    if not student:
        raise NotFoundException("Student")
    existing = (
        await db.execute(
            select(MealRoster).where(
                MealRoster.branch_id == data.branch_id, MealRoster.student_id == data.student_id
            )
        )
    ).scalar_one_or_none()
    if existing is None:
        db.add(MealRoster(branch_id=data.branch_id, student_id=data.student_id))
        await db.commit()
    return {"success": True}


@router.put("/admin/menu")
async def set_menu(
    data: MenuSetRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    branch = (await db.execute(select(Branch).where(Branch.id == data.branch_id))).scalar_one_or_none()
    if not branch:
        raise NotFoundException("Branch")
    item = (await db.execute(select(MealItem).where(MealItem.id == data.item_id))).scalar_one_or_none()
    if not item:
        raise NotFoundException("Item")
    menu = await meal_service.get_menu(db, data.branch_id, data.date)
    if menu is None:
        menu = MealDailyMenu(branch_id=data.branch_id, menu_date=data.date)
        db.add(menu)
    menu.item_id = item.id
    menu.item_name = item.name
    menu.price = item.price
    menu.note = item.note
    await db.commit()
    return {
        "date": data.date.isoformat(),
        "menu": {"item_id": item.id, "item_name": item.name, "price": item.price, "note": item.note},
    }


@router.delete("/admin/menu")
async def clear_menu(
    branch_id: int = Query(...),
    date: date = Query(...),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    menu = await meal_service.get_menu(db, branch_id, date)
    if menu is None:
        raise NotFoundException("Menu")
    await db.delete(menu)
    await db.commit()
    return {"success": True}


@router.put("/admin/orders")
async def admin_set_order(
    data: AdminOrderRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    student = (await db.execute(select(Student).where(Student.id == data.student_id))).scalar_one_or_none()
    if not student:
        raise NotFoundException("Student")
    if data.status is None:
        # 清除：不用當天有菜單
        await meal_service.clear_order(db, student.id, data.date)
    else:
        branch_id = data.branch_id if data.branch_id is not None else await meal_service.resolve_branch_id(db, student)
        menu = await meal_service.get_menu(db, branch_id, data.date)
        if menu is None:
            raise ValidationException("此教室當天尚未設定品項")
        await meal_service.upsert_order(db, student, menu, data.status, _actor(current_user))
    await db.commit()
    return {"success": True}


@router.post("/admin/topups")
async def create_topup(
    data: TopupRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    student = (await db.execute(select(Student).where(Student.id == data.student_id))).scalar_one_or_none()
    if not student:
        raise NotFoundException("Student")
    today = meal_service.taipei_now().date()
    db.add(
        MealTopup(
            student_id=data.student_id,
            amount=data.amount,
            note=(data.note or "").strip() or None,
            topup_date=today,
        )
    )
    await db.flush()
    balance = await meal_service.compute_balance(db, data.student_id)
    await db.commit()
    return {"success": True, "balance": balance}


@router.get("/admin/settings")
async def get_settings(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    """家長異動截止時間（全系統一組）。"""
    hour, minute = await meal_service.get_cutoff(db)
    return {"cutoff_hour": hour, "cutoff_minute": minute}


@router.put("/admin/settings")
async def update_settings(
    data: CutoffSettingRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    setting = (
        await db.execute(select(MealSetting).order_by(MealSetting.id).limit(1))
    ).scalar_one_or_none()
    if setting is None:
        setting = MealSetting()
        db.add(setting)
    setting.cutoff_hour = data.hour
    setting.cutoff_minute = data.minute
    await db.commit()
    return {"cutoff_hour": data.hour, "cutoff_minute": data.minute}


@router.put("/admin/locks")
async def set_lock(
    data: LockRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    existing = (
        await db.execute(
            select(MealLock).where(MealLock.branch_id == data.branch_id, MealLock.lock_date == data.date)
        )
    ).scalar_one_or_none()
    if data.locked and existing is None:
        db.add(MealLock(branch_id=data.branch_id, lock_date=data.date))
    elif not data.locked and existing is not None:
        await db.delete(existing)
    await db.commit()
    return {"locked": data.locked}


# ── 家長端 ──

@router.get("/my")
async def my_meals(
    student_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_student),
):
    student = await _get_owned_student(db, current_user.id, student_id)
    return await meal_service.parent_overview(db, student, meal_service.taipei_now())


@router.post("/my/orders")
async def parent_set_order(
    data: ParentOrderRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_student),
):
    student = await _get_owned_student(db, current_user.id, data.student_id)
    branch_id = await meal_service.resolve_branch_id(db, student)
    menu = await meal_service.get_menu(db, branch_id, data.date)
    if menu is None:
        raise ValidationException("此日期沒有提供餐點")
    locked = await meal_service.is_locked(db, branch_id, data.date)
    cutoff_hour, cutoff_minute = await meal_service.get_cutoff(db)
    if not meal_service.is_parent_editable(
        meal_service.taipei_now(), data.date, locked, cutoff_hour, cutoff_minute
    ):
        raise ConflictException(
            f"已超過當日 {cutoff_hour:02d}:{cutoff_minute:02d} 或該日已鎖定，無法異動"
        )
    existing = (
        await db.execute(
            select(MealOrder).where(MealOrder.student_id == student.id, MealOrder.order_date == data.date)
        )
    ).scalar_one_or_none()
    if data.action == "cancel" and (existing is None or existing.status != "ordered"):
        raise ValidationException("尚未訂餐")
    if data.action == "order" and existing is not None and existing.status == "ordered":
        raise ValidationException("已訂餐")
    await meal_service.upsert_order(
        db, student, menu, "ordered" if data.action == "order" else "cancelled", "parent"
    )
    await db.commit()
    return {"success": True, "message": "已加訂" if data.action == "order" else "已取消"}
