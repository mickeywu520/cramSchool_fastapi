"""Communication book service."""

import json
import math
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.attendance import ClassAttendance
from app.models.communication import CommunicationBookEntry
from app.models.communication_session import (
    CommunicationCourseSession,
    CommunicationSessionStudent,
)
from app.models.course import Course
from app.models.enrollment import Enrollment
from app.services.attendance_service import TAIPEI_TZ
from app.models.homework import HomeworkRecord
from app.models.parent_feedback import ParentFeedback
from app.models.reminder import Reminder
from app.models.student import Student
from app.models.teacher import Teacher
from app.utils.exceptions import NotFoundException

# ── New: Course-session based queries ──


async def _active_student_ids(
    db: AsyncSession, course_ids: set[int]
) -> dict[int, set[int]]:
    """回傳各課程目前 active 選課的學生 id（供過濾已退選學生的紀錄）。"""
    if not course_ids:
        return {}
    rows = (
        await db.execute(
            select(Enrollment.course_id, Enrollment.student_id).where(
                Enrollment.course_id.in_(course_ids),
                Enrollment.status == "active",
            )
        )
    ).all()
    result: dict[int, set[int]] = {}
    for course_id, student_id in rows:
        result.setdefault(course_id, set()).add(student_id)
    return result


async def _active_enrollment_dates(
    db: AsyncSession, student_id: int
) -> dict[int, date]:
    """回傳 student 目前 active 選課的 {course_id: 加入日期}。"""
    rows = (
        await db.execute(
            select(Enrollment.course_id, Enrollment.enrolled_at).where(
                Enrollment.student_id == student_id,
                Enrollment.status == "active",
            )
        )
    ).all()
    result: dict[int, date] = {}
    for course_id, enrolled_at in rows:
        day = enrolled_at.date() if isinstance(enrolled_at, datetime) else enrolled_at
        # 舊資料 enrolled_at 為空時視為很久以前，避免把歷史聯絡簿全部藏起來
        result[course_id] = day or date.min
    return result


def _percentile_discrete(sorted_values: list[float], p: float) -> float:
    """離散百分位（1/3 客戶提供算法）：位置為 n*p，整數取相鄰平均，否則取無條件進位該位。"""
    n = len(sorted_values)
    pos = n * p
    if pos.is_integer():
        idx = int(pos) - 1
        if idx + 1 < n:
            return (sorted_values[idx] + sorted_values[idx + 1]) / 2
        return float(sorted_values[idx])
    return float(sorted_values[math.ceil(pos) - 1])


def calculate_score_standards(scores: list[float]) -> dict[str, float] | None:
    """三項成績指標：高標（PR75）／均標（全班平均）／低標（PR25）。"""
    valid = sorted(s for s in scores if s is not None)
    n = len(valid)
    if n == 0:
        return None
    return {
        "high": round(_percentile_discrete(valid, 0.75), 1),
        "average": round(sum(valid) / n, 1),
        "low": round(_percentile_discrete(valid, 0.25), 1),
    }


def classify_score(
    score: float | None, standards: dict[str, float] | None
) -> tuple[str | None, float | None]:
    if score is None or standards is None:
        return None, None
    if score >= standards["high"]:
        return "高標", standards["high"]
    if score >= standards["average"]:
        return "均標", standards["average"]
    return "低標", standards["low"]


async def get_session_entries(
    db: AsyncSession, student_id: int, date_from: date | None = None, date_to: date | None = None
) -> list[dict]:
    query = (
        select(CommunicationSessionStudent)
        .where(CommunicationSessionStudent.student_id == student_id)
        .join(CommunicationSessionStudent.session)
        .join(CommunicationCourseSession.course)
        .where(Course.is_teaching == True, CommunicationCourseSession.is_published == True)
        .options(
            selectinload(CommunicationSessionStudent.session)
            .selectinload(CommunicationCourseSession.course)
            .selectinload(Course.teacher),
            selectinload(CommunicationSessionStudent.session)
            .selectinload(CommunicationCourseSession.course),
        )
        .order_by(CommunicationSessionStudent.id.desc())
    )
    if date_from or date_to:
        conditions = []
        if date_from:
            conditions.append(
                or_(
                    CommunicationCourseSession.entry_date >= date_from,
                    CommunicationSessionStudent.reschedule_date >= date_from,
                )
            )
        if date_to:
            conditions.append(
                or_(
                    CommunicationCourseSession.entry_date <= date_to,
                    CommunicationSessionStudent.reschedule_date <= date_to,
                )
            )
        for condition in conditions:
            query = query.where(condition)

    result = await db.execute(query)
    records = result.scalars().all()
    if not records:
        return []

    # 只顯示目前仍在該課程 active 選課、且加入日期之後的紀錄
    # （退選者隱藏、加入前的舊 session 隱藏；DB 資料保留）
    enrolled_from = await _active_enrollment_dates(db, student_id)
    records = [
        r for r in records
        if r.session
        and r.session.course_id in enrolled_from
        and (_attendance_day(r) or r.session.entry_date) >= enrolled_from[r.session.course_id]
    ]
    if not records:
        return []

    session_ids = sorted({r.session_id for r in records if r.session_id})
    course_by_session = {r.session_id: r.session.course_id for r in records if r.session}
    active_by_course = await _active_student_ids(db, set(course_by_session.values()))
    class_avgs: dict[int, float | None] = {}
    standards_by_session: dict[int, dict[str, float] | None] = {}
    if session_ids:
        rows = (
            await db.execute(
                select(
                    CommunicationSessionStudent.session_id,
                    CommunicationSessionStudent.student_id,
                    CommunicationSessionStudent.exam_score,
                ).where(CommunicationSessionStudent.session_id.in_(session_ids))
            )
        ).all()
        by_session: dict[int, list[float]] = {}
        for sid, st_id, score in rows:
            if score is None:
                continue
            if st_id not in active_by_course.get(course_by_session.get(sid, -1), set()):
                continue
            by_session.setdefault(sid, []).append(score)
        for sid, scores in by_session.items():
            standards = calculate_score_standards(scores)
            standards_by_session[sid] = standards
            class_avgs[sid] = standards["average"] if standards else None

    punch_map = await _load_punch_map(db, records)
    return [
        _format_student_entry(
            r, class_avgs.get(r.session_id), punch_map,
            standards_by_session.get(r.session_id),
        )
        for r in records
    ]


async def get_session_weekly(
    db: AsyncSession, student_id: int, week_start: date | None = None
) -> list[dict]:
    if week_start is None:
        today = datetime.now(TAIPEI_TZ).date()
        week_start = today - timedelta(days=today.weekday())
    week_end = week_start + timedelta(days=6)

    query = (
        select(CommunicationSessionStudent)
        .where(CommunicationSessionStudent.student_id == student_id)
        .options(selectinload(CommunicationSessionStudent.session))
        .join(CommunicationCourseSession)
        .join(CommunicationCourseSession.course)
        .where(
            or_(
                CommunicationCourseSession.entry_date.between(week_start, week_end),
                CommunicationSessionStudent.reschedule_date.between(week_start, week_end),
            ),
            Course.is_teaching == True,
            CommunicationCourseSession.is_published == True,
        )
        .order_by(CommunicationCourseSession.entry_date)
    )
    result = await db.execute(query)
    records = result.scalars().all()
    enrolled_from = await _active_enrollment_dates(db, student_id)
    return [
        {
            "id": r.id,
            "entry_date": r.session.entry_date if r.session else None,
            "is_signed": r.parent_signed,
        }
        for r in records
        if r.session
        and r.session.course_id in enrolled_from
        and (r.reschedule_date or r.session.entry_date) >= enrolled_from[r.session.course_id]
    ]


async def _fill_today_enrolled(db: AsyncSession, record: CommunicationSessionStudent) -> None:
    """簽核會凍結名單；今天（含之後）的紀錄先補齊目前 active 選課學生，
    避免打卡自動建立、只含已刷卡學生的名單被凍結（12/19 客戶回報人數只有 20 多人）。"""
    session = record.session
    if session is None or session.entry_date < datetime.now(TAIPEI_TZ).date():
        return
    existing = set(
        (
            await db.execute(
                select(CommunicationSessionStudent.student_id).where(
                    CommunicationSessionStudent.session_id == session.id
                )
            )
        ).scalars().all()
    )
    enrolled = (
        await db.execute(
            select(Enrollment.student_id).where(
                Enrollment.course_id == session.course_id,
                Enrollment.status == "active",
            )
        )
    ).scalars().all()
    for student_id in enrolled:
        if student_id not in existing:
            db.add(CommunicationSessionStudent(
                session_id=session.id, student_id=student_id
            ))
    await db.flush()


async def submit_session_feedback(
    db: AsyncSession, entry_id: int, student_id: int, is_signed: bool
) -> CommunicationSessionStudent:
    result = await db.execute(
        select(CommunicationSessionStudent)
        .where(
            CommunicationSessionStudent.id == entry_id,
            CommunicationSessionStudent.student_id == student_id,
        )
        .options(selectinload(CommunicationSessionStudent.session))
    )
    record = result.scalar_one_or_none()
    if not record or (record.session and not record.session.is_published):
        raise NotFoundException("Communication entry")

    if record.parent_signed:
        from app.utils.exceptions import ForbiddenException
        raise ForbiddenException("此聯絡簿已簽署，無法再修改")

    record.parent_signed = is_signed
    if is_signed:
        record.parent_signed_at = datetime.now(timezone.utc)
        await _fill_today_enrolled(db, record)

    await db.flush()
    return record


def _attendance_day(r: CommunicationSessionStudent) -> date | None:
    """實際出席日：有調課則為 reschedule_date，否則為 session 當日。"""
    if r.reschedule_date:
        return r.reschedule_date
    return r.session.entry_date if r.session else None


def _punch_match_days(r: CommunicationSessionStudent) -> list[date]:
    days: list[date] = []
    day = _attendance_day(r)
    if day is not None:
        days.append(day)
    if r.session and r.session.entry_date and r.session.entry_date != day:
        days.append(r.session.entry_date)
    return days


async def _load_punch_map(
    db: AsyncSession, records: list[CommunicationSessionStudent]
) -> dict[tuple[int, int, date], ClassAttendance]:
    """逐課打卡（ClassAttendance）索引：(student_id, course_id, attendance_date) → 記錄，
    只有實際上存在打卡時間的才納入（打卡值優先）。"""
    days: set[date] = set()
    for r in records:
        for day in _punch_match_days(r):
            days.add(day)
    if not days:
        return {}
    rows = (
        await db.execute(
            select(ClassAttendance).where(ClassAttendance.attendance_date.in_(days))
        )
    ).scalars().all()
    return {
        (ca.student_id, ca.course_id, ca.attendance_date): ca
        for ca in rows
        if ca.first_punch is not None or ca.last_punch is not None
    }


def _fmt_punch_hhmm(value) -> str | None:
    """打卡 datetime → 'HH:MM'（台北時區）。"""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=TAIPEI_TZ)
    return value.astimezone(TAIPEI_TZ).strftime("%H:%M")


def _format_student_entry(
    r: CommunicationSessionStudent,
    class_average: float | None = None,
    punch_map: dict[tuple[int, int, date], ClassAttendance] | None = None,
    score_standards: dict[str, float] | None = None,
) -> dict:
    session = r.session
    course = session.course if session else None
    teacher = course.teacher if course else None

    arrival_time = r.arrival_time
    departure_time = r.departure_time
    if punch_map and course is not None:
        punch = None
        for day in _punch_match_days(r):
            candidate = punch_map.get((r.student_id, course.id, day))
            if candidate is not None:
                punch = candidate
                break
        if punch is not None:
            arrival_time = _fmt_punch_hhmm(punch.first_punch) or r.arrival_time
            departure_time = _fmt_punch_hhmm(punch.last_punch) or r.departure_time

    custom_scores = {}
    if r.custom_scores:
        try:
            custom_scores = json.loads(r.custom_scores)
        except (json.JSONDecodeError, TypeError):
            custom_scores = {}
    score_level, score_level_value = classify_score(r.exam_score, score_standards)

    return {
        "id": r.id,
        "session_id": session.id if session else 0,
        "entry_date": r.reschedule_date if r.reschedule_date else (session.entry_date if session else None),
        "course_name": f"{course.grade_level} {course.name}" if course else None,
        "tutor_name": teacher.name if teacher else None,
        "class_progress": session.class_progress if session else None,
        "class_homework": session.class_homework if session else None,
        "class_exam_scope": session.class_exam_scope if session else None,
        "class_exam_today": session.class_exam_today if session else None,
        "class_announcements": session.class_announcements if session else None,
        "progress": r.progress,
        "homework": r.homework,
        "exam_scope": r.exam_scope,
        "exam_today": r.exam_today,
        "announcements": r.announcements,
        "arrival_time": arrival_time,
        "departure_time": departure_time,
        "handout_status": r.handout_status,
        "homework_material": r.homework_material,
        "homework_workbook": r.homework_workbook,
        "exam_score": r.exam_score,
        "custom_scores": custom_scores,
        "class_average": class_average,
        "score_level": score_level,
        "score_level_value": score_level_value,
        "tutoring_attendance": r.tutoring_attendance,
        "notes": r.notes,
        "parent_signed": r.parent_signed,
        "parent_signed_at": r.parent_signed_at,
    }


# ── Old: per-student entry queries (kept for compatibility) ──


async def get_entries(
    db: AsyncSession, student_id: int, date_from: date | None = None, date_to: date | None = None
) -> list[CommunicationBookEntry]:
    query = (
        select(CommunicationBookEntry)
        .where(CommunicationBookEntry.student_id == student_id)
        .options(
            selectinload(CommunicationBookEntry.teacher),
            selectinload(CommunicationBookEntry.homework_records),
            selectinload(CommunicationBookEntry.reminders),
            selectinload(CommunicationBookEntry.parent_feedback),
        )
        .order_by(CommunicationBookEntry.entry_date.desc())
    )
    if date_from:
        query = query.where(CommunicationBookEntry.entry_date >= date_from)
    if date_to:
        query = query.where(CommunicationBookEntry.entry_date <= date_to)
    result = await db.execute(query)
    return result.scalars().all()


async def get_entry_by_id(db: AsyncSession, entry_id: int, student_id: int) -> CommunicationBookEntry:
    result = await db.execute(
        select(CommunicationBookEntry)
        .where(CommunicationBookEntry.id == entry_id, CommunicationBookEntry.student_id == student_id)
        .options(
            selectinload(CommunicationBookEntry.teacher),
            selectinload(CommunicationBookEntry.homework_records),
            selectinload(CommunicationBookEntry.reminders),
            selectinload(CommunicationBookEntry.parent_feedback),
        )
    )
    entry = result.scalar_one_or_none()
    if not entry:
        raise NotFoundException("Communication book entry")
    return entry


async def get_weekly_entries(
    db: AsyncSession, student_id: int, week_start: date | None = None
) -> list[CommunicationBookEntry]:
    if week_start is None:
        today = datetime.now(TAIPEI_TZ).date()
        week_start = today - timedelta(days=today.weekday())
    week_end = week_start + timedelta(days=6)

    result = await db.execute(
        select(CommunicationBookEntry)
        .where(
            CommunicationBookEntry.student_id == student_id,
            CommunicationBookEntry.entry_date >= week_start,
            CommunicationBookEntry.entry_date <= week_end,
        )
        .options(selectinload(CommunicationBookEntry.parent_feedback))
        .order_by(CommunicationBookEntry.entry_date)
    )
    return result.scalars().all()


async def submit_feedback(
    db: AsyncSession, entry_id: int, student_id: int, feedback: str | None, is_signed: bool
) -> ParentFeedback:
    entry = await get_entry_by_id(db, entry_id, student_id)

    if entry.parent_feedback and entry.parent_feedback.is_signed:
        from app.utils.exceptions import ForbiddenException
        raise ForbiddenException("此聯絡簿已簽署，無法再修改")

    if entry.parent_feedback:
        pf = entry.parent_feedback
        pf.feedback = feedback
        pf.is_signed = is_signed
        if is_signed:
            pf.signed_at = datetime.now(timezone.utc)
    else:
        pf = ParentFeedback(
            communication_book_id=entry.id,
            feedback=feedback,
            is_signed=is_signed,
            signed_at=datetime.now(timezone.utc) if is_signed else None,
        )
        db.add(pf)

    await db.flush()
    return pf


async def create_entry(db: AsyncSession, data: dict) -> CommunicationBookEntry:
    raw_date = data["entry_date"]
    if isinstance(raw_date, str):
        raw_date = date.fromisoformat(raw_date) if raw_date else date.today()
    entry = CommunicationBookEntry(
        student_id=data["student_id"],
        teacher_id=data["teacher_id"],
        entry_date=raw_date,
        focus_score=data.get("focus_score"),
        interaction_score=data.get("interaction_score"),
        homework_completion=data.get("homework_completion"),
        teacher_comment=data.get("teacher_comment"),
    )
    db.add(entry)
    await db.flush()

    for hw in data.get("homework", []):
        raw_due = hw.get("due_date")
        if isinstance(raw_due, str):
            raw_due = date.fromisoformat(raw_due) if raw_due else None
        db.add(HomeworkRecord(
            communication_book_id=entry.id,
            subject=hw.get("subject", ""),
            content=hw.get("content", ""),
            due_date=raw_due,
        ))

    for rem in data.get("reminders", []):
        db.add(Reminder(
            communication_book_id=entry.id,
            content=rem.get("content", ""),
            priority=rem.get("priority", "normal"),
        ))

    await db.flush()
    return entry


def format_entry_response(entry: CommunicationBookEntry) -> dict:
    return {
        "id": entry.id,
        "entry_date": entry.entry_date,
        "focus_score": entry.focus_score,
        "interaction_score": entry.interaction_score,
        "homework_completion": entry.homework_completion,
        "teacher_comment": entry.teacher_comment,
        "teacher_name": entry.teacher.name if entry.teacher else None,
        "homework": [
            {"id": h.id, "subject": h.subject, "content": h.content, "due_date": h.due_date, "is_completed": h.is_completed}
            for h in (entry.homework_records or [])
        ],
        "reminders": [
            {"id": r.id, "content": r.content, "priority": r.priority}
            for r in (entry.reminders or [])
        ],
        "parent_feedback": {
            "feedback": entry.parent_feedback.feedback,
            "is_signed": entry.parent_feedback.is_signed,
            "signed_at": entry.parent_feedback.signed_at,
        } if entry.parent_feedback else None,
    }
