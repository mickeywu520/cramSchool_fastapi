"""Admin router - administrative endpoints."""

import json
import logging
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.middleware.auth_middleware import require_admin, require_teacher_or_admin
from app.utils.security import hash_password
from app.models.attendance import ClassAttendance
from app.models.branch import Branch
from app.models.communication_session import (
    CommunicationCourseSession,
    CommunicationSessionStudent,
)
from app.models.course import Course
from app.models.enrollment import Enrollment
from app.models.leave import LeaveApplication
from app.models.makeup import MakeupClass
from app.models.password_reset_token import PasswordResetToken
from app.models.refresh_token import RefreshToken
from app.models.student import Student
from app.models.teacher import Teacher
from app.models.user import User
from app.schemas.account import AccountListItem
from app.schemas.admin_user import (
    AdminUserCreateRequest,
    AdminUserResetPasswordRequest,
    AdminUserResponse,
    AdminUserUpdateRequest,
)
from app.schemas.branch import BranchCreateRequest, BranchResponse, BranchUpdateRequest
from app.schemas.communication import CommunicationListResponse
from app.schemas.communication_session import (
    ExamColumnDef,
    SessionCreateRequest,
    SessionListItem,
    SessionResponse,
    SessionUpdateRequest,
    StudentSessionResponse,
)
from app.schemas.course import (
    BatchCopyEnrollmentsRequest,
    BatchEnrollRequest,
    CourseCreateRequest,
    CourseResponse,
    CourseUpdateRequest,
    EnrollmentCreateRequest,
    EnrollmentResponse,
)
from app.schemas.student import FollowupUpdateRequest, StudentRegistrationResponse, StudentRegistrationUpdateRequest
from app.services import account_service, attendance_service, communication_service
from app.services.communication_service import _fmt_punch_hhmm

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin", tags=["Admin"])


def _format_course(c):
    return {
        "id": c.id, "name": c.name, "category": c.category, "subject": c.subject,
        "teacher_id": c.teacher_id, "teacher_name": c.teacher.name if c.teacher else None,
        "description": c.description, "schedule": c.schedule,
        "grade_level": c.grade_level, "day_of_week": c.day_of_week,
        "days_of_week": c.days_of_week,
        "start_date": str(c.start_date) if c.start_date else None,
        "end_date": str(c.end_date) if c.end_date else None,
        "start_time": c.start_time, "end_time": c.end_time, "location": c.location,
        "tutoring_day_of_week": c.tutoring_day_of_week,
        "tutoring_days_of_week": c.tutoring_days_of_week,
        "tutoring_start_time": c.tutoring_start_time,
        "tutoring_end_time": c.tutoring_end_time,
        "tutoring_location": c.tutoring_location,
        "branch_id": c.branch_id, "branch_name": c.branch.name if c.branch else None,
        "school_year": c.school_year, "semester": c.semester,
        "price": c.price, "max_students": c.max_students,
        "is_early_bird": c.is_early_bird, "early_bird_discount": c.early_bird_discount,
        "is_active": c.is_active, "is_teaching": c.is_teaching, "display_order": c.display_order,
    }


# ── Students ──

@router.get("/students")
async def list_students(
    course_id: int | None = Query(None),
    grade_level: str | None = Query(None, description="年級: 小四/小五/小六/國七/國八/國九/高一/高二/高三"),
    search: str | None = Query(None, description="姓名關鍵字"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    query = select(Student).options(selectinload(Student.user))
    if grade_level:
        query = query.where(Student.grade.like(f"{grade_level}%"))
    if search:
        query = query.where(Student.student_name.contains(search))
    if course_id:
        query = query.join(Enrollment).where(
            Enrollment.course_id == course_id, Enrollment.status == "active"
        )
        # 與選課管理一致：依加入選課時間排序（舊到新）
        query = query.order_by(Enrollment.enrolled_at.asc(), Enrollment.id.asc())
    else:
        query = query.order_by(Student.created_at.asc())
    result = await db.execute(query)
    students = result.scalars().all()
    return [
        {
            "id": s.id,
            "student_name": s.student_name,
            "grade": s.grade,
            "school": s.school,
            "followup_status": s.followup_status,
            "remark": s.remark,
        }
        for s in students
    ]


# ── Student Registrations ──

@router.get("/student-registrations", response_model=list[StudentRegistrationResponse])
async def list_student_registrations(
    search: str | None = Query(None, description="姓名關鍵字"),
    followup_status: str | None = Query(None, description="篩選跟進狀態"),
    grade: str | None = Query(None, description="篩選年級"),
    school: str | None = Query(None, description="篩選學校"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    query = (
        select(Student)
        .options(selectinload(Student.user), selectinload(Student.parent_user))
        .order_by(Student.created_at.desc())
    )
    if search:
        query = query.where(Student.student_name.contains(search))
    if followup_status:
        query = query.where(Student.followup_status == followup_status)
    if grade:
        query = query.where(Student.grade == grade)
    if school:
        query = query.where(Student.school.contains(school))
    result = await db.execute(query)
    students = result.scalars().all()
    return [
        _format_registration(s)
        for s in students
    ]


@router.put("/student-registrations/{student_id}/followup")
async def update_followup_status(
    student_id: int,
    data: FollowupUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    result = await db.execute(select(Student).where(Student.id == student_id))
    student = result.scalar_one_or_none()
    if not student:
        raise HTTPException(status_code=404, detail="找不到此學生")
    student.followup_status = data.followup_status
    if data.followup_status == "在籍" and not student.user_id:
        await _auto_create_student_user(db, student)
    if data.followup_status == "離籍":
        enrollments_result = await db.execute(
            select(Enrollment).where(
                Enrollment.student_id == student_id,
                Enrollment.status == "active",
            )
        )
        for enroll in enrollments_result.scalars().all():
            enroll.status = "dropped"
    await db.commit()
    return {"success": True, "followup_status": data.followup_status}


async def _auto_create_student_user(db: AsyncSession, student: Student) -> None:
    """在籍時自動建立學生帳號（帳號存在 students.id_number）。"""
    # shortcut: 管理端補建的帳號密碼暫等於帳號，家長可在個人資料頁自行更改。
    id_number = (student.id_number or "").strip()
    if not id_number:
        return
    if student.user_id:
        return
    # 先查同身分證的其他學生是否已有專屬帳號，避免重複建立
    same_id = (
        await db.execute(
            select(Student).where(Student.id_number == id_number, Student.user_id.isnot(None)).limit(1)
        )
    ).scalar_one_or_none()
    if same_id and same_id.user_id:
        student.user_id = same_id.user_id
        return
    user = User(
        email=None,
        password_hash=hash_password(id_number),
        role="student",
        auth_provider="id_number",
    )
    db.add(user)
    await db.flush()
    student.user_id = user.id


@router.put("/student-registrations/{student_id}")
async def update_student_registration(
    student_id: int,
    data: StudentRegistrationUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    result = await db.execute(select(Student).where(Student.id == student_id))
    student = result.scalar_one_or_none()
    if not student:
        raise HTTPException(status_code=404, detail="找不到此學生")
    # exclude_unset：前端明確送 null 代表「清除」，不可被當成「沒帶這個欄位」跳過
    update_data = data.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(student, key, value)
    await db.commit()
    return {"success": True, "message": "學生資料已更新"}


def _format_registration(s: Student) -> dict:
    return {
        "id": s.id,
        "student_name": s.student_name,
        "gender": s.gender,
        "birth_date": s.birth_date,
        "school": s.school,
        "grade": s.grade,
        "class_name": s.class_name,
        "parent_name": s.parent_name,
        "parent_title": s.parent_title,
        "phone": s.phone,
        "parent2_name": s.parent2_name,
        "parent2_title": s.parent2_title,
        "parent2_phone": s.parent2_phone,
        "home_phone": s.home_phone,
        "id_number": s.id_number,
        "card_number": s.card_number,
        "followup_status": s.followup_status,
        "remark": s.remark,
        # 學生以身分證登入時 own user 沒有 email，改用家長註冊信箱
        "email": (
            (s.user.email if s.user and s.user.email else None)
            or (s.parent_user.email if s.parent_user else None)
            or s.id_number
            or ""
        ),
        "created_at": s.created_at,
    }


# ── Communication Book Entries ──

@router.get("/entries", response_model=CommunicationListResponse)
async def get_student_entries(
    student_id: int = Query(..., description="學生 ID"),
    date_from: date | None = Query(None),
    date_to: date | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    student_result = await db.execute(select(Student).where(Student.id == student_id))
    student = student_result.scalar_one_or_none()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found")

    entries = await communication_service.get_entries(db, student_id, date_from, date_to)
    items = [communication_service.format_entry_response(e) for e in entries]
    return {
        "student": {
            "id": student.id,
            "student_name": student.student_name,
            "grade": student.grade,
            "student_number": student.student_number,
            "avatar_url": student.avatar_url,
        },
        "entries": items,
    }


# ── Courses CRUD ──

@router.get("/courses", response_model=list[CourseResponse])
async def list_courses(
    category: str | None = Query(None),
    grade_level: str | None = Query(None),
    subject: str | None = Query(None),
    teacher_id: int | None = Query(None),
    branch_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    query = select(Course).options(selectinload(Course.teacher), selectinload(Course.branch))
    if branch_id:
        query = query.where(Course.branch_id == branch_id)
    if category:
        query = query.where(Course.category == category)
    if grade_level:
        query = query.where(Course.grade_level == grade_level)
    if subject:
        query = query.where(Course.subject == subject)
    if teacher_id:
        query = query.where(Course.teacher_id == teacher_id)
    query = query.order_by(Course.created_at.desc())
    result = await db.execute(query)
    courses = result.scalars().all()
    return [_format_course(c) for c in courses]


@router.post("/courses", response_model=CourseResponse, status_code=201)
async def create_course(
    data: CourseCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    course = Course(**data.model_dump())
    db.add(course)
    await db.flush()
    await db.refresh(course)
    # Reload with teacher and branch
    result = await db.execute(
        select(Course).where(Course.id == course.id).options(selectinload(Course.teacher), selectinload(Course.branch))
    )
    return _format_course(result.scalar_one())


@router.put("/courses/{course_id}", response_model=CourseResponse)
async def update_course(
    course_id: int,
    data: CourseUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    result = await db.execute(
        select(Course).where(Course.id == course_id).options(selectinload(Course.teacher), selectinload(Course.branch))
    )
    course = result.scalar_one_or_none()
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    for key, val in data.model_dump(exclude_none=True).items():
        setattr(course, key, val)
    if course.is_teaching is False:
        course.is_active = False
    await db.flush()
    await db.refresh(course)
    return _format_course(course)


@router.delete("/courses/{course_id}")
async def delete_course(
    course_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    result = await db.execute(select(Course).where(Course.id == course_id))
    course = result.scalar_one_or_none()
    if not course:
        raise HTTPException(status_code=404, detail="Course not found")
    # 先刪除相依資料，避免外鍵約束錯誤（enrollments.course_id 為 NOT NULL）
    await db.execute(delete(Enrollment).where(Enrollment.course_id == course_id))
    session_result = await db.execute(
        select(CommunicationCourseSession.id).where(CommunicationCourseSession.course_id == course_id)
    )
    session_ids = session_result.scalars().all()
    if session_ids:
        await db.execute(
            delete(CommunicationSessionStudent).where(CommunicationSessionStudent.session_id.in_(session_ids))
        )
        await db.execute(
            delete(CommunicationCourseSession).where(CommunicationCourseSession.course_id == course_id)
        )
    await db.execute(delete(MakeupClass).where(MakeupClass.course_id == course_id))
    await db.execute(delete(LeaveApplication).where(LeaveApplication.course_id == course_id))
    await db.delete(course)
    await db.commit()
    return {"success": True, "message": "課程已刪除"}


@router.post("/courses/batch-toggle")
async def batch_toggle_courses(
    data: dict,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    course_ids = data.get("course_ids", [])
    is_teaching = data.get("is_teaching", True)
    if not course_ids:
        raise HTTPException(status_code=400, detail="請選擇至少一門課程")
    result = await db.execute(
        select(Course).where(Course.id.in_(course_ids))
    )
    courses = result.scalars().all()
    for c in courses:
        c.is_teaching = is_teaching
        if not is_teaching:
            c.is_active = False
    await db.flush()
    return {"success": True, "message": f"已{'開課' if is_teaching else '停課'} {len(courses)} 門課程"}


# ── Enrollment Management ──

def _fmt_enrolled_at(value: datetime | None) -> str | None:
    """enrolled_at 由 SQLite CURRENT_TIMESTAMP 寫入（UTC），輸出轉台北時間。"""
    if not value:
        return None
    return (value + timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")


@router.get("/enrollments", response_model=list[EnrollmentResponse])
async def list_enrollments(
    course_id: int | None = Query(None),
    student_id: int | None = Query(None),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    query = (
        select(Enrollment)
        .options(selectinload(Enrollment.student), selectinload(Enrollment.course))
    )
    if course_id:
        query = query.where(Enrollment.course_id == course_id)
    if student_id:
        query = query.where(Enrollment.student_id == student_id)
    query = query.order_by(Enrollment.enrolled_at.asc(), Enrollment.id.asc())
    result = await db.execute(query)
    enrollments = result.scalars().all()
    return [
        {
            "id": e.id,
            "student_id": e.student_id,
            "student_name": e.student.student_name if e.student else "",
            "school": e.student.school if e.student else "",
            "remark": e.student.remark if e.student else None,
            "course_id": e.course_id,
            "course_name": e.course.name if e.course else "",
            "status": e.status,
            "enrolled_at": _fmt_enrolled_at(e.enrolled_at),
        }
        for e in enrollments
    ]


@router.get("/export/all-courses")
async def export_all_courses(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    """回傳全課程匯出所需資料（選課 + 每堂課出席），避免前端逐課查詢。"""
    courses = (
        await db.execute(select(Course).where(Course.is_teaching.is_(True)))
    ).scalars().all()
    course_ids = [c.id for c in courses]
    if not course_ids:
        return {"enrollments": [], "attendance": []}

    for course in courses:
        if course.start_date and course.end_date:
            await attendance_service.ensure_class_attendance(
                db, course.start_date, course.end_date, course_id=course.id
            )

    enrollments = (
        await db.execute(
            select(Enrollment, Student)
            .join(Student, Student.id == Enrollment.student_id)
            .where(
                Enrollment.course_id.in_(course_ids),
                Enrollment.status == "active",
            )
        )
    ).all()
    attendance = (
        await db.execute(
            select(
                ClassAttendance.course_id,
                ClassAttendance.attendance_date,
                ClassAttendance.status,
            ).where(ClassAttendance.course_id.in_(course_ids))
        )
    ).all()

    return {
        "enrollments": [
            {
                "course_id": e.course_id,
                "student_name": s.student_name,
                "school": s.school,
                "enrolled_at": _fmt_enrolled_at(e.enrolled_at),
            }
            for e, s in enrollments
        ],
        "attendance": [
            {"course_id": cid, "attendance_date": str(day), "status": status}
            for cid, day, status in attendance
        ],
    }


@router.post("/enrollments", status_code=201)
async def create_enrollment(
    data: EnrollmentCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    existing = await db.execute(
        select(Enrollment).where(
            Enrollment.student_id == data.student_id,
            Enrollment.course_id == data.course_id,
        )
    )
    enrollment = existing.scalar_one_or_none()
    if enrollment:
        if enrollment.status == "active":
            raise HTTPException(status_code=409, detail="該學生已選此課程")
        # 離籍時只把 status 改為 dropped，資料列還在 → 復活避免撞 UNIQUE
        enrollment.status = "active"
    else:
        enrollment = Enrollment(
            student_id=data.student_id,
            course_id=data.course_id,
            status="active",
        )
        db.add(enrollment)
    await db.commit()
    await db.refresh(enrollment)
    return {"success": True, "message": "選課成功", "id": enrollment.id}


@router.delete("/enrollments/{enrollment_id}")
async def delete_enrollment(
    enrollment_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    result = await db.execute(select(Enrollment).where(Enrollment.id == enrollment_id))
    enrollment = result.scalar_one_or_none()
    if not enrollment:
        raise HTTPException(status_code=404, detail="Enrollment not found")
    await db.delete(enrollment)
    await db.commit()
    return {"success": True, "message": "已取消選課"}


@router.post("/enrollments/batch", status_code=201)
async def batch_enroll_students(
    data: BatchEnrollRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    course_result = await db.execute(select(Course).where(Course.id == data.course_id))
    if not course_result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="課程不存在")

    existing_result = await db.execute(
        select(Enrollment).where(Enrollment.course_id == data.course_id)
    )
    existing = {e.student_id: e for e in existing_result.scalars().all()}

    added = 0
    for student_id in data.student_ids:
        row = existing.get(student_id)
        if row:
            if row.status != "active":
                row.status = "active"
                added += 1
            continue
        db.add(Enrollment(
            student_id=student_id,
            course_id=data.course_id,
            status="active",
        ))
        added += 1

    await db.commit()
    return {"success": True, "message": f"已加入 {added} 位學生", "added": added}


@router.post("/enrollments/batch-copy")
async def batch_copy_enrollments(
    data: BatchCopyEnrollmentsRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    source_result = await db.execute(
        select(Enrollment)
        .where(
            Enrollment.course_id == data.source_course_id,
            Enrollment.status == "active",
        )
        .options(selectinload(Enrollment.student))
    )
    source_enrollments = source_result.scalars().all()
    source_course_result = await db.execute(
        select(Course).where(Course.id == data.target_course_id)
    )
    target_course = source_course_result.scalar_one_or_none()
    if not target_course:
        raise HTTPException(status_code=404, detail="目標課程不存在")

    existing_result = await db.execute(
        select(Enrollment).where(Enrollment.course_id == data.target_course_id)
    )
    existing = {e.student_id: e for e in existing_result.scalars().all()}

    added = 0
    for se in source_enrollments:
        row = existing.get(se.student_id)
        if row:
            if row.status != "active":
                row.status = "active"
                added += 1
            continue
        db.add(Enrollment(
            student_id=se.student_id,
            course_id=data.target_course_id,
            status="active",
        ))
        added += 1

    await db.commit()
    return {"success": True, "message": f"已新增 {added} 位學生", "added": added}


# ── Utility endpoints for dropdowns ──

@router.get("/course-filters")
async def get_course_filters(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    result = await db.execute(
        select(Course.grade_level).distinct().where(Course.grade_level.isnot(None)).order_by(Course.grade_level)
    )
    grade_levels = [r[0] for r in result.all()]

    result = await db.execute(
        select(Course.subject).distinct().order_by(Course.subject)
    )
    subjects = [r[0] for r in result.all()]

    result = await db.execute(
        select(Teacher).order_by(Teacher.name)
    )
    teachers = [{"id": t.id, "name": t.name} for t in result.scalars().all()]

    result = await db.execute(
        select(Branch).where(Branch.is_active == True).order_by(Branch.display_order)
    )
    branches = [{"id": b.id, "name": b.name} for b in result.scalars().all()]

    return {
        "grade_levels": grade_levels,
        "subjects": subjects,
        "teachers": teachers,
        "branches": branches,
    }


# ── Branch CRUD ──

@router.get("/branches", response_model=list[BranchResponse])
async def list_branches(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    result = await db.execute(select(Branch).order_by(Branch.display_order))
    return result.scalars().all()


@router.post("/branches", response_model=BranchResponse, status_code=201)
async def create_branch(
    data: BranchCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    branch = Branch(**data.model_dump())
    db.add(branch)
    await db.commit()
    await db.refresh(branch)
    return branch


@router.put("/branches/{branch_id}", response_model=BranchResponse)
async def update_branch(
    branch_id: int,
    data: BranchUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    result = await db.execute(select(Branch).where(Branch.id == branch_id))
    branch = result.scalar_one_or_none()
    if not branch:
        raise HTTPException(status_code=404, detail="Branch not found")
    for key, val in data.model_dump(exclude_none=True).items():
        setattr(branch, key, val)
    await db.commit()
    await db.refresh(branch)
    return branch


@router.delete("/branches/{branch_id}")
async def delete_branch(
    branch_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    result = await db.execute(select(Branch).where(Branch.id == branch_id))
    branch = result.scalar_one_or_none()
    if not branch:
        raise HTTPException(status_code=404, detail="Branch not found")
    await db.delete(branch)
    await db.commit()
    return {"success": True, "message": "分校已刪除"}


# ── Communication Course Sessions ──

def _parse_exam_columns(raw: str | None) -> list[ExamColumnDef]:
    if not raw:
        return []
    try:
        items = json.loads(raw)
        return [ExamColumnDef(name=i["name"], display_order=i.get("display_order", 0)) for i in items]
    except (json.JSONDecodeError, KeyError):
        return []


@router.get("/communication-sessions", response_model=list[SessionListItem])
async def list_sessions(
    course_id: int = Query(..., description="課程 ID"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    result = await db.execute(
        select(CommunicationCourseSession)
        .where(CommunicationCourseSession.course_id == course_id)
        .order_by(CommunicationCourseSession.entry_date.desc())
    )
    sessions = result.scalars().all()
    enrolled_ids = set(
        (
            await db.execute(
                select(Enrollment.student_id).where(
                    Enrollment.course_id == course_id,
                    Enrollment.status == "active",
                )
            )
        ).scalars().all()
    )
    items = []
    for s in sessions:
        if s.draft_payload:
            try:
                draft_students = json.loads(s.draft_payload).get("students")
            except json.JSONDecodeError:
                draft_students = None
        else:
            draft_students = None
        if draft_students is not None:
            student_ids = [sd.get("student_id") for sd in draft_students]
        else:
            cnt_result = await db.execute(
                select(CommunicationSessionStudent.student_id)
                .where(CommunicationSessionStudent.session_id == s.id)
            )
            student_ids = cnt_result.scalars().all()
        student_count = sum(1 for sid in student_ids if sid in enrolled_ids)
        items.append(SessionListItem(
            id=s.id,
            course_id=s.course_id,
            entry_date=s.entry_date,
            tutoring_threshold=s.tutoring_threshold,
            student_count=student_count,
            punch_generated=s.punch_generated,
            created_at=s.created_at,
            updated_at=s.updated_at,
        ))
    return items


def _exam_columns_json(exam_columns) -> str:
    return json.dumps(
        [{"name": c.name, "display_order": c.display_order} for c in exam_columns],
        ensure_ascii=False,
    ) if exam_columns else "[]"


def _add_student_records(db: AsyncSession, session, data) -> None:
    for sd in data.students:
        custom_json = json.dumps(sd.custom_scores, ensure_ascii=False) if sd.custom_scores else "{}"
        db.add(CommunicationSessionStudent(
            session_id=session.id,
            student_id=sd.student_id,
            arrival_time=sd.arrival_time,
            departure_time=sd.departure_time,
            progress=sd.progress,
            homework=sd.homework,
            vocab=sd.vocab,
            exam_scope=sd.exam_scope,
            exam_today=sd.exam_today,
            announcements=sd.announcements,
            handout_status=sd.handout_status,
            homework_material=sd.homework_material,
            homework_workbook=sd.homework_workbook,
            exam_score=sd.exam_score,
            custom_scores=custom_json,
            tutoring_attendance=sd.tutoring_attendance,
            reschedule_date=sd.reschedule_date,
            notes=sd.notes,
        ))


async def _replace_student_records(db: AsyncSession, session, data) -> None:
    """更新/新增名單中的學生，但不刪除未列出的既有紀錄。

    已退選的學生在讀取時會被過濾掉；若照舊「先刪光再重建」，這裡會把
    他們的歷史紀錄一併刪除。改為 upsert，保留既有紀錄（含退選者），
    是否顯示交由讀取端依目前選課狀態決定。
    """
    existing = {
        rec.student_id: rec
        for rec in (
            await db.execute(
                select(CommunicationSessionStudent)
                .where(CommunicationSessionStudent.session_id == session.id)
            )
        ).scalars().all()
    }
    for sd in data.students:
        rec = existing.get(sd.student_id)
        if rec is None:
            rec = CommunicationSessionStudent(
                session_id=session.id, student_id=sd.student_id
            )
            db.add(rec)
        rec.arrival_time = sd.arrival_time
        rec.departure_time = sd.departure_time
        rec.progress = sd.progress
        rec.homework = sd.homework
        rec.vocab = sd.vocab
        rec.exam_scope = sd.exam_scope
        rec.exam_today = sd.exam_today
        rec.announcements = sd.announcements
        rec.handout_status = sd.handout_status
        rec.homework_material = sd.homework_material
        rec.homework_workbook = sd.homework_workbook
        rec.exam_score = sd.exam_score
        rec.custom_scores = (
            json.dumps(sd.custom_scores, ensure_ascii=False) if sd.custom_scores else "{}"
        )
        rec.tutoring_attendance = sd.tutoring_attendance
        rec.reschedule_date = sd.reschedule_date
        rec.notes = sd.notes
    await db.flush()


async def _apply_session_content(db: AsyncSession, session, data) -> None:
    """把老師填寫的課程層內容套用到既有 session（保留 punch_generated 標記）。"""
    for field in (
        "tutoring_threshold", "class_progress", "class_homework",
        "class_exam_scope", "class_exam_today", "class_announcements",
    ):
        value = getattr(data, field, None)
        if value is not None:
            setattr(session, field, value)
    if data.exam_columns is not None:
        session.exam_columns = _exam_columns_json(data.exam_columns)
    if data.students is not None:
        await _replace_student_records(db, session, data)


def _user_account(user) -> str:
    if user is None:
        return "system"
    account = getattr(user, "username", None) or getattr(user, "email", None)
    return account or f"id={getattr(user, 'id', None)}"


def _log_publish(user, session: CommunicationCourseSession, student_count: int) -> None:
    logger.info(
        "[聯絡簿發送] 老師已確認發送 | 帳號=%s | session_id=%s | course_id=%s | entry_date=%s | 學生數=%s",
        _user_account(user), session.id, session.course_id, session.entry_date, student_count,
    )


def _draft_updates(data, exclude_unset: bool = True) -> dict:
    updates = data.model_dump(mode="json", exclude_unset=exclude_unset)
    for key in ("course_id", "entry_date", "publish"):
        updates.pop(key, None)
    return updates


def _save_draft(session: CommunicationCourseSession, updates: dict) -> None:
    """草稿只寫 draft_payload，不動家長可見的正式欄位與學生紀錄。"""
    current = {}
    if session.draft_payload:
        try:
            current = json.loads(session.draft_payload)
        except json.JSONDecodeError:
            current = {}
    current.update(updates)
    session.draft_payload = json.dumps(current, ensure_ascii=False)


@router.post("/communication-sessions", response_model=SessionResponse, status_code=201)
async def create_session(
    data: SessionCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    existing = (
        await db.execute(
            select(CommunicationCourseSession)
            .where(
                CommunicationCourseSession.course_id == data.course_id,
                CommunicationCourseSession.entry_date == data.entry_date,
            )
        )
    ).scalar_one_or_none()

    if existing is not None:
        if not existing.punch_generated:
            raise HTTPException(status_code=409, detail="此課程在此日期已有聯絡簿記錄")
        # 打卡已自動建立此堂課的列：老師填寫內容時直接補上，不覆蓋打卡
        if data.publish:
            await _apply_session_content(db, existing, data)
            existing.is_published = True
            existing.draft_payload = None
            await db.commit()
            _log_publish(current_user, existing, len(data.students or []))
        else:
            _save_draft(existing, _draft_updates(data, exclude_unset=False))
            await db.commit()
        return await _build_session_response(db, existing.id)

    if not data.publish:
        session = CommunicationCourseSession(
            course_id=data.course_id,
            entry_date=data.entry_date,
            is_published=False,
            draft_payload=json.dumps(
                _draft_updates(data, exclude_unset=False), ensure_ascii=False
            ),
        )
        db.add(session)
        await db.commit()
        await db.refresh(session)
        return await _build_session_response(db, session.id)

    session = CommunicationCourseSession(
        course_id=data.course_id,
        entry_date=data.entry_date,
        tutoring_threshold=data.tutoring_threshold,
        class_progress=data.class_progress,
        class_homework=data.class_homework,
        class_exam_scope=data.class_exam_scope,
        class_exam_today=data.class_exam_today,
        class_announcements=data.class_announcements,
        exam_columns=_exam_columns_json(data.exam_columns),
        is_published=True,
    )
    db.add(session)
    await db.flush()
    _add_student_records(db, session, data)
    await db.commit()
    await db.refresh(session)
    _log_publish(current_user, session, len(data.students or []))
    return await _build_session_response(db, session.id)


@router.get("/communication-sessions/{session_id}", response_model=SessionResponse)
async def get_session(
    session_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    return await _build_session_response(db, session_id)


@router.put("/communication-sessions/{session_id}", response_model=SessionResponse)
async def update_session(
    session_id: int,
    data: SessionUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    result = await db.execute(
        select(CommunicationCourseSession)
        .where(CommunicationCourseSession.id == session_id)
    )
    session = result.scalar_one_or_none()
    if not session:
        raise HTTPException(status_code=404, detail="找不到此聯絡簿記錄")

    if data.entry_date is not None:
        session.entry_date = data.entry_date
    if data.publish:
        await _apply_session_content(db, session, data)
        session.is_published = True
        session.draft_payload = None
    else:
        updates = _draft_updates(data)
        if updates:
            _save_draft(session, updates)

    await db.commit()
    if data.publish:
        _log_publish(current_user, session, len(data.students or []))
    return await _build_session_response(db, session_id)


@router.post(
    "/communication-sessions/{session_id}/sync-enrolled",
    response_model=SessionResponse,
)
async def sync_session_enrolled(
    session_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    """補齊打卡自動建立的部分名單（加目前 active 選課學生，不刪既有資料）。"""
    session = await db.get(CommunicationCourseSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="找不到此聯絡簿記錄")

    enrolled_ids = (
        await db.execute(
            select(Enrollment.student_id).where(
                Enrollment.course_id == session.course_id,
                Enrollment.status == "active",
            )
        )
    ).scalars().all()
    existing_ids = set(
        (
            await db.execute(
                select(CommunicationSessionStudent.student_id).where(
                    CommunicationSessionStudent.session_id == session.id
                )
            )
        ).scalars().all()
    )
    added_ids = []
    for student_id in enrolled_ids:
        if student_id not in existing_ids:
            db.add(CommunicationSessionStudent(
                session_id=session.id, student_id=student_id
            ))
            added_ids.append(student_id)
    if added_ids and session.is_published:
        logger.warning(
            "[聯絡簿風險] 已發布聯絡簿同步選課名單，新增學生的空白紀錄可能提前顯示於家長端"
            " | 帳號=%s | session_id=%s | course_id=%s | entry_date=%s | 新增學生=%s | 有待發送草稿=%s",
            _user_account(current_user), session.id, session.course_id,
            session.entry_date, added_ids, bool(session.draft_payload),
        )

    await db.commit()
    return await _build_session_response(db, session_id)


@router.delete("/communication-sessions/{session_id}")
async def delete_session(
    session_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    result = await db.execute(
        select(CommunicationCourseSession)
        .where(CommunicationCourseSession.id == session_id)
    )
    session = result.scalar_one_or_none()
    if not session:
        raise HTTPException(status_code=404, detail="找不到此聯絡簿記錄")
    await db.delete(session)
    await db.commit()
    return {"success": True, "message": "聯絡簿記錄已刪除"}


async def _session_punch_map(
    db: AsyncSession,
    session: CommunicationCourseSession,
    extra_dates: set[date] | None = None,
) -> dict[tuple[int, date], ClassAttendance]:
    """本堂課的逐課打卡索引：(student_id, attendance_date) → 記錄，
    只有存在打卡時間的才納入（打卡值優先）。"""
    dates = {session.entry_date}
    for sr in session.student_records:
        if sr.reschedule_date:
            dates.add(sr.reschedule_date)
    if extra_dates:
        dates.update(extra_dates)
    rows = (
        await db.execute(
            select(ClassAttendance)
            .where(
                ClassAttendance.course_id == session.course_id,
                ClassAttendance.attendance_date.in_(dates),
            )
        )
    ).scalars().all()
    return {
        (ca.student_id, ca.attendance_date): ca
        for ca in rows
        if ca.first_punch is not None or ca.last_punch is not None
    }


def _punch_for_student_record(
    punch_map: dict[tuple[int, date], ClassAttendance],
    sr: CommunicationSessionStudent,
    session: CommunicationCourseSession,
) -> ClassAttendance | None:
    if not punch_map:
        return None
    primary = sr.reschedule_date or session.entry_date
    for day in (primary, session.entry_date):
        found = punch_map.get((sr.student_id, day))
        if found is not None:
            return found
    return None


async def _session_leave_map(
    db: AsyncSession, session
) -> dict[int, tuple[LeaveApplication, MakeupClass | None]]:
    """這堂課（課程 + 上課日期）的請假／補課狀態，key = student_id。

    只算 pending / approved；已駁回視同正常上課。已核准優先於待審核。
    """
    rows = (
        await db.execute(
            select(LeaveApplication, MakeupClass)
            .outerjoin(MakeupClass, MakeupClass.leave_id == LeaveApplication.id)
            .where(
                LeaveApplication.course_id == session.course_id,
                LeaveApplication.leave_date == session.entry_date,
                LeaveApplication.status.in_(("pending", "approved")),
            )
        )
    ).all()
    result: dict[int, tuple[LeaveApplication, MakeupClass | None]] = {}
    for leave, makeup in rows:
        current = result.get(leave.student_id)
        if current and current[0].status == "approved":
            continue
        result[leave.student_id] = (leave, makeup)
    return result


_DRAFT_STUDENT_FIELDS = (
    "arrival_time", "departure_time", "progress", "homework", "vocab",
    "exam_scope", "exam_today", "announcements", "handout_status",
    "homework_material", "homework_workbook", "exam_score", "custom_scores",
    "tutoring_attendance", "reschedule_date", "notes",
)


async def _build_session_response(db: AsyncSession, session_id: int) -> SessionResponse:
    result = await db.execute(
        select(CommunicationCourseSession)
        .where(CommunicationCourseSession.id == session_id)
        .options(
            selectinload(CommunicationCourseSession.student_records)
            .selectinload(CommunicationSessionStudent.student)
        )
    )
    session = result.scalar_one_or_none()
    if not session:
        raise HTTPException(status_code=404, detail="找不到此聯絡簿記錄")

    draft = None
    if session.draft_payload:
        try:
            draft = json.loads(session.draft_payload)
        except json.JSONDecodeError:
            draft = None

    exam_cols = _parse_exam_columns(session.exam_columns)
    if draft is not None and "exam_columns" in draft:
        exam_cols = [
            ExamColumnDef(
                name=c.get("name", ""),
                display_order=c.get("display_order", 0),
            )
            for c in (draft.get("exam_columns") or [])
        ]
    draft_students = draft.get("students") if draft is not None else None
    extra_dates: set[date] = set()
    for sd in draft_students or []:
        raw = sd.get("reschedule_date")
        if raw:
            try:
                extra_dates.add(date.fromisoformat(raw))
            except ValueError:
                pass
    punch_map = await _session_punch_map(db, session, extra_dates)
    leave_map = await _session_leave_map(db, session)
    # 名單規則（12/19 客戶確認）：
    # - 過去日期 → 固定存檔當下的名單，不隨選課管理增減
    # - 今天（含之後）→ 跟著目前 active 選課走（不管家長是否已簽核）
    frozen = session.entry_date < datetime.now(attendance_service.TAIPEI_TZ).date()
    enroll_ids = (
        await db.execute(
            select(Enrollment.student_id)
            .where(
                Enrollment.course_id == session.course_id,
                Enrollment.status == "active",
            )
            .order_by(Enrollment.enrolled_at.asc(), Enrollment.id.asc())
        )
    ).scalars().all()
    enroll_order = {sid: i for i, sid in enumerate(enroll_ids)}
    enrolled_ids = set(enroll_ids) if not frozen else None
    students_by_id: dict[int, dict] = {}
    order: list[int] = []
    # 學生排序跟選課管理一致；已不在名單的舊學生排最後（保留原順序）
    for sr in sorted(
        session.student_records,
        key=lambda r: enroll_order.get(r.student_id, len(enroll_order)),
    ):
        if enrolled_ids is not None and sr.student_id not in enrolled_ids:
            continue
        custom_scores = {}
        if sr.custom_scores:
            try:
                custom_scores = json.loads(sr.custom_scores)
            except json.JSONDecodeError:
                custom_scores = {}
        punch = _punch_for_student_record(punch_map, sr, session)
        leave_entry = leave_map.get(sr.student_id)
        leave = leave_entry[0] if leave_entry else None
        makeup = leave_entry[1] if leave_entry else None
        arrival_time = (
            _fmt_punch_hhmm(punch.first_punch)
            if punch and punch.first_punch is not None
            else sr.arrival_time
        )
        departure_time = (
            _fmt_punch_hhmm(punch.last_punch)
            if punch and punch.last_punch is not None
            else sr.departure_time
        )
        students_by_id[sr.student_id] = {
            "id": sr.id,
            "student_id": sr.student_id,
            "student_name": sr.student.student_name if sr.student else "",
            "remark": sr.student.remark if sr.student else None,
            "arrival_time": arrival_time,
            "departure_time": departure_time,
            "progress": sr.progress,
            "homework": sr.homework,
            "vocab": sr.vocab,
            "exam_scope": sr.exam_scope,
            "exam_today": sr.exam_today,
            "announcements": sr.announcements,
            "handout_status": sr.handout_status,
            "homework_material": sr.homework_material,
            "homework_workbook": sr.homework_workbook,
            "exam_score": sr.exam_score,
            "custom_scores": custom_scores,
            "tutoring_attendance": sr.tutoring_attendance,
            "reschedule_date": sr.reschedule_date,
            "notes": sr.notes,
            "parent_feedback": sr.parent_feedback,
            "parent_signed": sr.parent_signed,
            "parent_signed_at": sr.parent_signed_at,
            "leave_status": leave.status if leave else None,
            "leave_type": leave.leave_type if leave else None,
            "leave_reason": leave.reason if leave else None,
            "makeup_date": makeup.makeup_date if makeup else None,
            "makeup_room": makeup.classroom if makeup else None,
            "makeup_start": (
                makeup.start_time.strftime("%H:%M")
                if makeup and makeup.start_time
                else None
            ),
            "makeup_end": (
                makeup.end_time.strftime("%H:%M") if makeup and makeup.end_time else None
            ),
        }
        order.append(sr.student_id)

    if draft_students is not None:
        missing_ids = [
            sd["student_id"]
            for sd in draft_students
            if sd.get("student_id") is not None
            and sd["student_id"] not in students_by_id
            and (enrolled_ids is None or sd["student_id"] in enrolled_ids)
        ]
        missing_students = {}
        if missing_ids:
            rows = (
                await db.execute(select(Student).where(Student.id.in_(missing_ids)))
            ).scalars().all()
            missing_students = {s.id: s for s in rows}
        for sd in draft_students:
            sid = sd.get("student_id")
            if sid is None:
                continue
            if sid not in students_by_id:
                if enrolled_ids is not None and sid not in enrolled_ids:
                    continue
                student = missing_students.get(sid)
                reschedule = None
                if sd.get("reschedule_date"):
                    try:
                        reschedule = date.fromisoformat(sd["reschedule_date"])
                    except ValueError:
                        reschedule = None
                punch = None
                for day in (reschedule or session.entry_date, session.entry_date):
                    punch = punch_map.get((sid, day))
                    if punch:
                        break
                leave_entry = leave_map.get(sid)
                leave = leave_entry[0] if leave_entry else None
                makeup = leave_entry[1] if leave_entry else None
                students_by_id[sid] = {
                    "id": 0,
                    "student_id": sid,
                    "student_name": student.student_name if student else "",
                    "remark": student.remark if student else None,
                    "arrival_time": (
                        _fmt_punch_hhmm(punch.first_punch)
                        if punch and punch.first_punch is not None
                        else None
                    ),
                    "departure_time": (
                        _fmt_punch_hhmm(punch.last_punch)
                        if punch and punch.last_punch is not None
                        else None
                    ),
                    "parent_feedback": None,
                    "parent_signed": False,
                    "parent_signed_at": None,
                    "leave_status": leave.status if leave else None,
                    "leave_type": leave.leave_type if leave else None,
                    "leave_reason": leave.reason if leave else None,
                    "makeup_date": makeup.makeup_date if makeup else None,
                    "makeup_room": makeup.classroom if makeup else None,
                    "makeup_start": (
                        makeup.start_time.strftime("%H:%M")
                        if makeup and makeup.start_time
                        else None
                    ),
                    "makeup_end": (
                        makeup.end_time.strftime("%H:%M")
                        if makeup and makeup.end_time
                        else None
                    ),
                }
                order.append(sid)
            row = students_by_id[sid]
            for key in _DRAFT_STUDENT_FIELDS:
                if key in sd:
                    row[key] = sd[key]
        order.sort(key=lambda sid: enroll_order.get(sid, len(enroll_order)))

    students = [StudentSessionResponse(**students_by_id[sid]) for sid in order]
    session_fields = {
        "tutoring_threshold": session.tutoring_threshold,
        "class_progress": session.class_progress,
        "class_homework": session.class_homework,
        "class_exam_scope": session.class_exam_scope,
        "class_exam_today": session.class_exam_today,
        "class_announcements": session.class_announcements,
    }
    if draft is not None:
        for key in session_fields:
            if key in draft:
                session_fields[key] = draft[key]

    return SessionResponse(
        id=session.id,
        course_id=session.course_id,
        entry_date=session.entry_date,
        punch_generated=session.punch_generated,
        is_published=session.is_published,
        **session_fields,
        exam_columns=exam_cols,
        students=students,
        enrolled_count=len(enroll_ids),
        created_at=session.created_at,
        updated_at=session.updated_at,
    )


# ── Admin User Management ──

ADMIN_ROLES = {"admin", "maintainer", "user"}


@router.get("/users", response_model=list[AdminUserResponse])
async def list_admin_users(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """List all backend management accounts (admin / maintainer / user)."""
    result = await db.execute(
        select(User).where(User.role.in_(ADMIN_ROLES)).order_by(User.created_at.desc())
    )
    return result.scalars().all()


@router.post("/users", response_model=AdminUserResponse, status_code=201)
async def create_admin_user(
    data: AdminUserCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Create a new backend management account."""
    existing = await db.execute(select(User).where(User.email == data.email))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=409, detail="此 Email 已被使用")

    user = User(
        email=data.email,
        password_hash=hash_password(data.password),
        role=data.role,
        auth_provider="email",
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


@router.put("/users/{user_id}", response_model=AdminUserResponse)
async def update_admin_user(
    user_id: int,
    data: AdminUserUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Update an admin user's role or active status."""
    if user_id == current_user.id:
        raise HTTPException(status_code=400, detail="不能修改自己的帳號")

    result = await db.execute(
        select(User).where(User.id == user_id, User.role.in_(ADMIN_ROLES))
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="找不到此帳號")

    if data.role is not None:
        user.role = data.role
    if data.is_active is not None:
        user.is_active = data.is_active

    await db.commit()
    await db.refresh(user)
    return user


@router.delete("/users/{user_id}")
async def delete_admin_user(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Delete an admin user account."""
    if user_id == current_user.id:
        raise HTTPException(status_code=400, detail="不能刪除自己的帳號")

    result = await db.execute(
        select(User).where(User.id == user_id, User.role.in_(ADMIN_ROLES))
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="找不到此帳號")

    # refresh_tokens.user_id 是 NOT NULL 外鍵，先清 token 再刪帳號，否則 DELETE 會 500。
    await db.execute(delete(RefreshToken).where(RefreshToken.user_id == user_id))
    await db.execute(
        delete(PasswordResetToken).where(PasswordResetToken.user_id == user_id)
    )
    await db.execute(delete(User).where(User.id == user_id))
    await db.commit()
    return {"success": True, "message": "帳號已刪除"}


@router.put("/users/{user_id}/reset-password")
async def reset_admin_user_password(
    user_id: int,
    data: AdminUserResetPasswordRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Reset password for an admin user."""
    result = await db.execute(
        select(User).where(User.id == user_id, User.role.in_(ADMIN_ROLES))
    )
    user = result.scalar_one_or_none()
    if not user:
        raise HTTPException(status_code=404, detail="找不到此帳號")

    user.password_hash = hash_password(data.password)
    await db.commit()
    return {"success": True, "message": "密碼已重設"}


# ── Parent / Student Account Management ──

@router.get("/accounts", response_model=list[AccountListItem])
async def list_parent_student_accounts(
    account_type: str | None = Query(None, description="parent 或 student"),
    search: str | None = Query(None, description="姓名/帳號/身分證關鍵字"),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    """列出家長/學生登入帳號（內部帳號不含在內），附掛依附的學生。"""
    return await account_service.list_accounts(db, account_type=account_type, search=search)


@router.delete("/accounts/{user_id}")
async def delete_parent_student_account(
    user_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_teacher_or_admin),
):
    """永久刪除家長/學生帳號及其依附學生（學生仍在課程中會回 409，附課程清單）。"""
    result = await account_service.delete_account(db, user_id)
    await db.commit()
    return result
