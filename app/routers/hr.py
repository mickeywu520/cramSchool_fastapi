"""人資系統同步端點：每堂課人數（系統對系統，X-Api-Key 驗證，不用 JWT）。"""

from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Header
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import settings
from app.database import get_db
from app.models.course import Course
from app.models.enrollment import Enrollment
from app.services.attendance_service import TAIPEI_TZ
from app.utils.exceptions import UnauthorizedException

router = APIRouter(prefix="/hr", tags=["HR Sync"])


async def verify_hr_api_key(
    x_api_key: str | None = Header(None, alias="X-Api-Key"),
):
    if not settings.HR_SYNC_API_KEY:
        raise UnauthorizedException("HR sync API key not configured")
    if x_api_key != settings.HR_SYNC_API_KEY:
        raise UnauthorizedException("Invalid HR sync API key")
    return True


def _fmt_hhmm(value: str | None) -> str | None:
    if value and len(value) == 4 and value.isdigit():
        return f"{value[:2]}:{value[2:]}"
    return value


def _session_dates(course: Course) -> list[date]:
    """依課程起訖日與每週上課星期展開每一堂課的日期。"""
    if not (course.start_date and course.end_date and course.days_of_week):
        return []
    weekdays = {
        int(part) for part in course.days_of_week.split(",") if part.strip().isdigit()
    }
    days: list[date] = []
    current = course.start_date
    while current <= course.end_date:
        if current.isoweekday() in weekdays:
            days.append(current)
        current += timedelta(days=1)
    return days


@router.post("/course-headcounts")
async def course_headcounts(
    db: AsyncSession = Depends(get_db),
    _ok: bool = Depends(verify_hr_api_key),
):
    """回傳所有授課課程當天與之後的每一堂課與目前 active 選課人數，供人資鐘點表同步。"""
    courses = (
        await db.execute(
            select(Course)
            .where(Course.is_teaching.is_(True))
            .options(selectinload(Course.teacher))
        )
    ).scalars().all()
    counts = dict(
        (
            await db.execute(
                select(Enrollment.course_id, func.count())
                .where(Enrollment.status == "active")
                .group_by(Enrollment.course_id)
            )
        ).all()
    )
    # 人資只同步當天與之後的課（12/08 客戶要求），已上過的課不回傳
    today = datetime.now(TAIPEI_TZ).date()
    sessions = [
        {
            "course_name": course.name,
            "grade": course.grade_level,
            "teacher_name": course.teacher.name if course.teacher else None,
            "session_date": day.isoformat(),
            "start_time": _fmt_hhmm(course.start_time),
            "end_time": _fmt_hhmm(course.end_time),
            "student_count": counts.get(course.id, 0),
        }
        for course in courses
        for day in _session_dates(course)
        if day >= today
    ]
    return {
        "generated_at": datetime.now(TAIPEI_TZ).isoformat(),
        "sessions": sessions,
    }
