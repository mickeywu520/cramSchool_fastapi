"""Student service - profile, progress, courses, exams, homework."""

import json

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.communication import CommunicationBookEntry
from app.models.communication_session import CommunicationCourseSession
from app.models.course import Course
from app.models.enrollment import Enrollment
from app.models.exam_score import ExamScore
from app.models.homework import HomeworkRecord
from app.models.student import Student
from app.models.teacher import Teacher
from app.models.user import User
from app.utils.exceptions import ConflictException, NotFoundException, ValidationException
from app.utils.security import hash_password, verify_password


async def ensure_login_account_available(
    db: AsyncSession, account: str, exclude_student_id: int | None = None
) -> None:
    """學生登入帳號存在 students.id_number；不可與其他學生或任何使用者帳號重複。"""
    student_query = select(Student.id).where(Student.id_number == account)
    if exclude_student_id is not None:
        student_query = student_query.where(Student.id != exclude_student_id)
    if (await db.execute(student_query.limit(1))).scalar_one_or_none() is not None:
        raise ConflictException("此學生登入帳號已被使用")
    user_query = select(User.id).where(
        (User.email == account) | (User.username == account)
    )
    if (await db.execute(user_query.limit(1))).scalar_one_or_none() is not None:
        raise ConflictException("此學生登入帳號已被使用")


async def get_student_by_user_id(
    db: AsyncSession, user_id: int, student_id: int | None = None
) -> Student:
    if student_id is not None:
        result = await db.execute(
            select(Student).where(Student.id == student_id).options(selectinload(Student.user))
        )
        student = result.scalar_one_or_none()
        if not student:
            raise NotFoundException("Student")
        # 僅限本人帳號或其家長帳號可存取
        if student.user_id != user_id and student.parent_user_id != user_id:
            raise NotFoundException("Student")
        return student
    result = await db.execute(
        select(Student).where(Student.user_id == user_id).options(selectinload(Student.user))
    )
    student = result.scalar_one_or_none()
    if not student:
        # 家長帳號：回傳第一位小孩資料
        result = await db.execute(
            select(Student)
            .where(Student.parent_user_id == user_id)
            .order_by(Student.id.asc())
            .limit(1)
            .options(selectinload(Student.user))
        )
        student = result.scalar_one_or_none()
    if not student:
        raise NotFoundException("Student")
    return student


async def get_students_for_user(db: AsyncSession, user_id: int) -> list[Student]:
    """回傳目前使用者（本人或家長）可存取的全部學生。"""
    result = await db.execute(
        select(Student)
        .where(
            (Student.user_id == user_id) | (Student.parent_user_id == user_id)
        )
        .order_by(Student.id.asc())
        .options(selectinload(Student.user))
    )
    return list(result.scalars().all())


async def get_student_response(
    db: AsyncSession, user_id: int, student_id: int | None = None
) -> dict:
    student = await get_student_by_user_id(db, user_id, student_id)
    subjects = json.loads(student.interested_subjects) if student.interested_subjects else []
    parent = await db.get(User, student.parent_user_id) if student.parent_user_id else None
    return {
        "id": student.id,
        "student_name": student.student_name,
        "gender": student.gender,
        "birth_date": student.birth_date,
        "school": student.school,
        "grade": student.grade,
        "class_name": student.class_name,
        "parent_name": student.parent_name,
        "parent_title": student.parent_title,
        "phone": student.phone,
        "parent2_name": student.parent2_name,
        "parent2_title": student.parent2_title,
        "parent2_phone": student.parent2_phone,
        "home_phone": student.home_phone,
        "id_number": student.id_number,
        "interested_subjects": subjects,
        "avatar_url": student.avatar_url,
        "student_number": student.student_number,
        "email": (student.user.email or student.id_number or "") if student.user else (student.id_number or ""),
        "parent_username": (parent.username or "") if parent else "",
        "parent_email": (parent.email or "") if parent else "",
    }


async def update_student(
    db: AsyncSession, user_id: int, data: dict, student_id: int | None = None
) -> dict:
    student = await get_student_by_user_id(db, user_id, student_id)
    for field in ["student_name", "gender", "birth_date", "school", "grade", "class_name", "parent_name", "parent_title", "phone", "parent2_name", "parent2_title", "parent2_phone", "home_phone"]:
        if data.get(field) is not None:
            setattr(student, field, data[field])

    # 學生登入帳號沿用 students.id_number；密碼存在對應的 users 列
    old_account = (student.id_number or "").strip()
    account = (data.get("id_number") or "").strip()
    account_changed = bool(account) and account != old_account
    if account_changed:
        await ensure_login_account_available(db, account, exclude_student_id=student.id)

    new_password = data.get("login_password") or ""
    if new_password and new_password == (account or old_account):
        raise ConflictException("學生登入密碼不可與帳號相同")

    if account_changed:
        # 舊帳號（密碼仍等於舊帳號）換帳號時必須一起改密碼
        if student.user_id and not new_password:
            user = await db.get(User, student.user_id)
            if user and verify_password(old_account, user.password_hash):
                raise ConflictException("請同時設定新的學生登入密碼")
        student.id_number = account

    if new_password:
        user = await db.get(User, student.user_id) if student.user_id else None
        if user is None and student.id_number:
            user = User(
                email=None,
                password_hash=hash_password(new_password),
                role="student",
                auth_provider="id_number",
            )
            db.add(user)
            await db.flush()
            student.user_id = user.id
        elif user is not None:
            user.password_hash = hash_password(new_password)
        else:
            raise ConflictException("請先設定學生登入帳號")
    elif account_changed and not student.user_id:
        raise ConflictException("請設定學生登入密碼")

    # 家長可修改自己的登入帳號名稱與信箱（12/14 客戶需求）
    parent_username = (data.get("parent_username") or "").strip()
    parent_email = (data.get("parent_email") or "").strip()
    if (parent_username or parent_email) and student.parent_user_id:
        parent = await db.get(User, student.parent_user_id)
        if parent:
            if parent_username and parent_username != parent.username:
                taken = (
                    await db.execute(
                        select(User.id).where(
                            User.username == parent_username, User.id != parent.id
                        ).limit(1)
                    )
                ).scalar_one_or_none()
                if taken is not None:
                    raise ConflictException("此帳號名稱已被使用")
                parent.username = parent_username
            if parent_email and parent_email != parent.email:
                if "@" not in parent_email:
                    raise ValidationException("家長信箱格式不正確")
                taken = (
                    await db.execute(
                        select(User.id).where(
                            User.email == parent_email, User.id != parent.id
                        ).limit(1)
                    )
                ).scalar_one_or_none()
                if taken is not None:
                    raise ConflictException("此信箱已被註冊")
                parent.email = parent_email

    if data.get("interested_subjects") is not None:
        student.interested_subjects = json.dumps(data["interested_subjects"], ensure_ascii=False)
    await db.flush()
    return await get_student_response(db, user_id, student.id)


async def create_child(db: AsyncSession, user_id: int, data: dict) -> dict:
    """家長新增第二個小孩：建立 Student 並綁定目前家長帳號（最多 3 位）。"""
    existing = (
        await db.execute(
            select(Student)
            .where(Student.parent_user_id == user_id)
            .order_by(Student.id.asc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing is None:
        raise NotFoundException("找不到家長資料")
    count = (
        await db.execute(
            select(func.count()).select_from(Student).where(Student.parent_user_id == user_id)
        )
    ).scalar_one()
    if count >= 3:
        raise ConflictException("每個家長帳號最多 3 位學生")
    account = (data.get("id_number") or "").strip()
    login_password = data.get("login_password") or ""
    if not account or not login_password:
        raise ConflictException("學生登入帳號與密碼為必填")
    if login_password == account:
        raise ConflictException("學生登入密碼不可與帳號相同")
    await ensure_login_account_available(db, account)
    student = Student(
        parent_user_id=user_id,
        student_name=data["student_name"],
        gender=data["gender"],
        birth_date=data["birth_date"],
        id_number=account,
        school=data["school"],
        grade=data["grade"],
        class_name=data.get("class_name"),
        parent_name=existing.parent_name,
        parent_title=existing.parent_title,
        phone=existing.phone,
        parent2_name=existing.parent2_name,
        parent2_title=existing.parent2_title,
        parent2_phone=existing.parent2_phone,
        home_phone=existing.home_phone,
        followup_status="待聯繫",
    )
    user = User(
        email=None,
        password_hash=hash_password(login_password),
        role="student",
        auth_provider="id_number",
    )
    db.add(user)
    await db.flush()
    student.user_id = user.id
    db.add(student)
    await db.flush()
    return await get_student_response(db, user_id, student.id)


async def get_progress(db: AsyncSession, user_id: int, student_id: int | None = None) -> dict:
    student = await get_student_by_user_id(db, user_id, student_id)
    # Get enrolled courses
    result = await db.execute(
        select(Enrollment)
        .where(Enrollment.student_id == student.id, Enrollment.status == "active")
        .options(selectinload(Enrollment.course))
    )
    enrollments = result.scalars().all()

    subjects_progress = []
    total_progress = 0
    for enrollment in enrollments:
        course = enrollment.course
        # Count communication entries for this course as completed lessons
        entry_result = await db.execute(
            select(CommunicationBookEntry).where(
                CommunicationBookEntry.student_id == student.id,
                CommunicationBookEntry.teacher_id == course.teacher_id,
            )
        )
        completed = len(entry_result.scalars().all())
        total_lessons = 20  # default estimate
        progress = min(round((completed / total_lessons) * 100, 1), 100) if total_lessons > 0 else 0
        subjects_progress.append({
            "subject": course.subject,
            "progress": progress,
            "total_lessons": total_lessons,
            "completed_lessons": completed,
        })
        total_progress += progress

    overall = round(total_progress / len(subjects_progress), 1) if subjects_progress else 0
    return {"overall_progress": overall, "subjects": subjects_progress}


async def get_my_courses(db: AsyncSession, user_id: int, student_id: int | None = None) -> list[dict]:
    student = await get_student_by_user_id(db, user_id, student_id)
    result = await db.execute(
        select(Enrollment)
        .where(Enrollment.student_id == student.id, Enrollment.status == "active")
        .options(selectinload(Enrollment.course).selectinload(Course.teacher), selectinload(Enrollment.course).selectinload(Course.branch))
    )
    enrollments = result.scalars().all()
    courses = []
    for enrollment in enrollments:
        course = enrollment.course
        courses.append({
            "id": course.id,
            "name": course.name,              # NOTE: key is "name", NOT "course_name"
            "subject": course.subject,
            "category": course.category,       # 學部
            "schedule": course.schedule,
            "teacher_name": course.teacher.name if course.teacher else None,
            "grade_level": course.grade_level,
            "location": course.location,
            "branch_name": course.branch.name if course.branch else None,
            "start_date": course.start_date,
            "end_date": course.end_date,
            "days_of_week": course.days_of_week,
            "start_time": course.start_time,
            "end_time": course.end_time,
        })
    return courses


async def get_my_exams(db: AsyncSession, user_id: int, student_id: int | None = None) -> list[dict]:
    student = await get_student_by_user_id(db, user_id, student_id)
    result = await db.execute(
        select(ExamScore)
        .where(ExamScore.student_id == student.id)
        .order_by(ExamScore.exam_date.desc())
    )
    exams = result.scalars().all()
    return [
        {
            "id": e.id,
            "exam_name": e.exam_name,
            "subject": e.subject,
            "score": float(e.score),
            "full_score": e.full_score,
            "exam_date": e.exam_date,
        }
        for e in exams
    ]


async def get_my_homework(db: AsyncSession, user_id: int, student_id: int | None = None) -> list[dict]:
    student = await get_student_by_user_id(db, user_id, student_id)
    result = await db.execute(
        select(HomeworkRecord)
        .join(CommunicationBookEntry)
        .where(CommunicationBookEntry.student_id == student.id)
        .order_by(HomeworkRecord.due_date.desc())
        .limit(20)
    )
    records = result.scalars().all()
    return [
        {
            "id": r.id,
            "subject": r.subject,
            "content": r.content,
            "due_date": r.due_date,
            "is_completed": r.is_completed,
        }
        for r in records
    ]


async def get_my_score_history(db: AsyncSession, user_id: int, student_id: int | None = None) -> list[dict]:
    """各課程聯絡簿成績歷史，供折線圖使用（來源：聯絡簿 exam_score + custom_scores）。"""
    student = await get_student_by_user_id(db, user_id, student_id)
    result = await db.execute(
        select(Enrollment)
        .where(Enrollment.student_id == student.id, Enrollment.status == "active")
        .options(selectinload(Enrollment.course).selectinload(Course.teacher))
    )
    enrollments = result.scalars().all()

    history = []
    for enrollment in enrollments:
        course = enrollment.course
        active_ids = set(
            (
                await db.execute(
                    select(Enrollment.student_id).where(
                        Enrollment.course_id == course.id,
                        Enrollment.status == "active",
                    )
                )
            ).scalars().all()
        )
        session_result = await db.execute(
            select(CommunicationCourseSession)
            .where(
                CommunicationCourseSession.course_id == course.id,
                CommunicationCourseSession.is_published == True,
            )
            .options(selectinload(CommunicationCourseSession.student_records))
            .order_by(CommunicationCourseSession.entry_date.asc())
        )
        sessions = session_result.scalars().all()

        points = []
        all_scores: list[int] = []
        for session in sessions:
            record = next(
                (r for r in session.student_records if r.student_id == student.id),
                None,
            )
            if not record:
                continue
            class_scores = [
                r.exam_score
                for r in session.student_records
                if r.exam_score is not None and r.student_id in active_ids
            ]
            class_average = (
                round(sum(class_scores) / len(class_scores), 1) if class_scores else None
            )
            scores: dict[str, int] = {}
            custom = {}
            if record.custom_scores:
                try:
                    custom = json.loads(record.custom_scores)
                except (json.JSONDecodeError, TypeError):
                    custom = {}
            for name, val in custom.items():
                if val is not None:
                    try:
                        scores[str(name)] = int(val)
                    except (ValueError, TypeError):
                        continue
            # 分數改由老師自建欄位後，exam_score 只是第一欄的副本，不再重複顯示；
            # 只有舊資料完全沒有自訂欄位時才退回顯示「分數」
            if not scores and record.exam_score is not None:
                scores["分數"] = record.exam_score
            if not scores:
                continue
            avg = round(sum(scores.values()) / len(scores), 1)
            all_scores.extend(scores.values())
            points.append({
                "date": str(session.entry_date),
                "scores": scores,
                "average": avg,
                "class_average": class_average,
            })

        if points:
            history.append({
                "course_id": course.id,
                "course_name": course.name,
                "subject": course.subject,
                "points": points,
                "average": round(sum(all_scores) / len(all_scores), 1) if all_scores else None,
            })
    return history