"""退選學生在數位聯絡簿的顯示規則（過去固定名單，當天跟著選課走）。"""

import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import (
    CommunicationCourseSession,
    CommunicationSessionStudent,
    Course,
    Enrollment,
    Student,
)
from app.routers.admin import _apply_session_content, _build_session_response, list_enrollments, list_students, sync_session_enrolled
from app.schemas.communication import StudentSessionEntry
from app.schemas.communication_session import SessionCreateRequest, StudentSessionData
from app.services import communication_service
from app.services.attendance_service import TAIPEI_TZ


class CommunicationVisibilityTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.mkdtemp()
        database_path = Path(self.directory) / "comm.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{database_path.as_posix()}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.day = datetime.now(TAIPEI_TZ).date() - timedelta(days=3)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def asyncTearDown(self):
        await self.engine.dispose()
        shutil.rmtree(self.directory, ignore_errors=True)

    async def seed(self):
        async with self.sessions() as db:
            student = Student(
                student_name="kid",
                gender="M",
                birth_date=date(2010, 1, 1),
                school="school",
                grade="5",
                parent_name="parent",
                phone="0912345678",
                card_number="A1111111",
                followup_status="在籍",
            )
            course = Course(
                name="math",
                category="subject",
                subject="math",
                days_of_week=str(self.day.isoweekday()),
                start_date=self.day - timedelta(days=30),
                end_date=self.day + timedelta(days=30),
                start_time="1830",
                end_time="1930",
                is_active=True,
                is_teaching=True,
            )
            db.add_all([student, course])
            await db.flush()
            db.add(Enrollment(
                student_id=student.id,
                course_id=course.id,
                enrolled_at=datetime.combine(self.day - timedelta(days=30), datetime.min.time()),
            ))
            await db.commit()
            return student.id, course.id

    async def create_session(self, student_id: int, course_id: int) -> int:
        async with self.sessions() as db:
            session = CommunicationCourseSession(course_id=course_id, entry_date=self.day)
            db.add(session)
            await db.flush()
            await _apply_session_content(db, session, SessionCreateRequest(
                course_id=course_id,
                entry_date=self.day,
                class_progress="prog",
                students=[StudentSessionData(student_id=student_id, exam_score=80)],
            ))
            await db.commit()
            return session.id

    async def remove_enrollment(self, student_id: int, course_id: int) -> None:
        """對應「選課管理」的移除（直接刪除選課列）。"""
        async with self.sessions() as db:
            enrollment = (await db.execute(
                select(Enrollment).where(
                    Enrollment.student_id == student_id,
                    Enrollment.course_id == course_id,
                )
            )).scalar_one()
            await db.delete(enrollment)
            await db.commit()

    async def set_enrollment_status(self, student_id: int, course_id: int, status: str) -> None:
        async with self.sessions() as db:
            enrollment = (await db.execute(
                select(Enrollment).where(
                    Enrollment.student_id == student_id,
                    Enrollment.course_id == course_id,
                )
            )).scalar_one()
            enrollment.status = status
            await db.commit()

    async def test_past_session_keeps_removed_student(self):
        """日期已過的聯絡簿凍結名單，退選學生仍保留（12/07 客戶回報人數被改動）。"""
        student_id, course_id = await self.seed()
        session_id = await self.create_session(student_id, course_id)
        await self.remove_enrollment(student_id, course_id)

        async with self.sessions() as db:
            response = await _build_session_response(db, session_id)
            self.assertEqual([s.student_id for s in response.students], [student_id])
            # 資料仍在 DB
            records = (await db.execute(
                select(CommunicationSessionStudent).where(
                    CommunicationSessionStudent.session_id == session_id
                )
            )).scalars().all()
            self.assertEqual(len(records), 1)

    async def test_today_session_follows_enrollment(self):
        """當天的聯絡簿跟著目前選課走：刪掉選課後該生就不顯示（12/08 客戶確認）。"""
        student_id, course_id = await self.seed()
        session_id = await self.create_session(student_id, course_id)
        async with self.sessions() as db:
            session = await db.get(CommunicationCourseSession, session_id)
            session.entry_date = datetime.now(TAIPEI_TZ).date()
            await db.commit()
        await self.remove_enrollment(student_id, course_id)

        async with self.sessions() as db:
            response = await _build_session_response(db, session_id)
            self.assertEqual(response.students, [])

    async def test_signed_today_session_still_follows_enrollment(self):
        """12/19 客戶確認：家長簽核不再凍結名單，只有日期已過才凍結。"""
        student_id, course_id = await self.seed()
        session_id = await self.create_session(student_id, course_id)
        async with self.sessions() as db:
            session = await db.get(CommunicationCourseSession, session_id)
            session.entry_date = datetime.now(TAIPEI_TZ).date()
            record = (await db.execute(
                select(CommunicationSessionStudent).where(
                    CommunicationSessionStudent.session_id == session_id
                )
            )).scalar_one()
            record.parent_signed = True
            await db.commit()
        await self.remove_enrollment(student_id, course_id)

        async with self.sessions() as db:
            response = await _build_session_response(db, session_id)
            self.assertEqual(response.students, [])
            self.assertEqual(response.enrolled_count, 0)

    async def test_sync_enrolled_fills_past_punch_session(self):
        """過去日期打卡建立的部分名單，可按同步補齊目前 active 選課；既有內容與退選者不受影響。"""
        student_id, course_id = await self.seed()
        async with self.sessions() as db:
            added = Student(
                student_name="kid2",
                gender="M",
                birth_date=date(2010, 1, 1),
                school="school",
                grade="5",
                parent_name="parent",
                phone="0912345678",
                followup_status="在籍",
            )
            dropped = Student(
                student_name="kid3",
                gender="F",
                birth_date=date(2010, 1, 1),
                school="school",
                grade="5",
                parent_name="parent",
                phone="0912345678",
                followup_status="在籍",
            )
            db.add_all([added, dropped])
            await db.flush()
            db.add_all([
                Enrollment(
                    student_id=added.id,
                    course_id=course_id,
                    enrolled_at=datetime.combine(self.day + timedelta(days=1), datetime.min.time()),
                ),
                Enrollment(
                    student_id=dropped.id,
                    course_id=course_id,
                    status="dropped",
                    enrolled_at=datetime.combine(self.day - timedelta(days=30), datetime.min.time()),
                ),
            ])
            session = CommunicationCourseSession(
                course_id=course_id, entry_date=self.day, punch_generated=True
            )
            db.add(session)
            await db.flush()
            db.add(CommunicationSessionStudent(
                session_id=session.id, student_id=student_id, progress="既有內容"
            ))
            await db.commit()
            session_id, added_id, dropped_id = session.id, added.id, dropped.id

        async with self.sessions() as db:
            response = await sync_session_enrolled(session_id, db=db, current_user=None)
            ids = {s.student_id for s in response.students}
            self.assertEqual(ids, {student_id, added_id})
            self.assertNotIn(dropped_id, ids)
            kept = next(s for s in response.students if s.student_id == student_id)
            self.assertEqual(kept.progress, "既有內容")

    async def test_save_does_not_delete_hidden_records(self):
        student_id, course_id = await self.seed()
        session_id = await self.create_session(student_id, course_id)
        await self.set_enrollment_status(student_id, course_id, "dropped")

        # 模擬老師再存一次檔（畫面已看不到該生）→ 不可刪掉既有紀錄
        async with self.sessions() as db:
            session = (await db.execute(
                select(CommunicationCourseSession).where(
                    CommunicationCourseSession.id == session_id
                )
            )).scalar_one()
            await _apply_session_content(db, session, SessionCreateRequest(
                course_id=course_id,
                entry_date=self.day,
                students=[],
            ))
            await db.commit()

        async with self.sessions() as db:
            records = (await db.execute(
                select(CommunicationSessionStudent).where(
                    CommunicationSessionStudent.session_id == session_id
                )
            )).scalars().all()
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].exam_score, 80)

        # 重新恢復選課後又會出現，證明資料沒被破壞
        await self.set_enrollment_status(student_id, course_id, "active")
        async with self.sessions() as db:
            response = await _build_session_response(db, session_id)
            self.assertEqual([s.student_id for s in response.students], [student_id])

    async def test_students_sorted_by_enrollment_time(self):
        """聯絡簿學生排序要跟選課管理一致：依加入選課時間（舊到新）。"""
        async with self.sessions() as db:
            students = [
                Student(
                    student_name=f"kid{i}",
                    gender="M",
                    birth_date=date(2010, 1, 1),
                    school="school",
                    grade="5",
                    parent_name="parent",
                    phone="0912345678",
                )
                for i in range(3)
            ]
            course = Course(
                name="math",
                category="subject",
                subject="math",
                days_of_week=str(self.day.isoweekday()),
                start_date=self.day - timedelta(days=30),
                end_date=self.day + timedelta(days=30),
                start_time="1830",
                end_time="1930",
                is_active=True,
                is_teaching=True,
            )
            db.add_all([*students, course])
            await db.flush()
            # 加入順序：2 → 0 → 1
            for offset, idx in enumerate([2, 0, 1]):
                db.add(Enrollment(
                    student_id=students[idx].id,
                    course_id=course.id,
                    enrolled_at=datetime.combine(
                        self.day - timedelta(days=30 - offset), datetime.min.time()
                    ),
                ))
            session = CommunicationCourseSession(course_id=course.id, entry_date=self.day)
            db.add(session)
            await db.flush()
            # 存檔順序故意相反
            await _apply_session_content(db, session, SessionCreateRequest(
                course_id=course.id,
                entry_date=self.day,
                students=[
                    StudentSessionData(student_id=s.id)
                    for s in [students[1], students[0], students[2]]
                ],
            ))
            await db.commit()
            session_id = session.id
            expected = [students[2].id, students[0].id, students[1].id]

            response = await _build_session_response(db, session_id)
            self.assertEqual([s.student_id for s in response.students], expected)

            listed = await list_students(
                course_id=course.id,
                grade_level=None,
                search=None,
                db=db,
                current_user=None,
            )
            self.assertEqual([s["id"] for s in listed], expected)

            enrollments = await list_enrollments(
                course_id=course.id,
                student_id=None,
                db=db,
                current_user=None,
            )
            self.assertEqual([e["student_id"] for e in enrollments], expected)

    async def test_parent_entry_keeps_per_student_fields(self):
        """家長端 schema 不可把逐生欄位吃掉（Pydantic 預設忽略多餘欄位）。"""
        student_id, course_id = await self.seed()
        async with self.sessions() as db:
            session = CommunicationCourseSession(course_id=course_id, entry_date=self.day)
            db.add(session)
            await db.flush()
            await _apply_session_content(db, session, SessionCreateRequest(
                course_id=course_id,
                entry_date=self.day,
                class_exam_scope="class next",
                class_exam_today="class today",
                students=[StudentSessionData(
                    student_id=student_id,
                    progress="p",
                    homework="h",
                    exam_scope="next",
                    exam_today="today",
                    announcements="a",
                )],
            ))
            await db.commit()

        async with self.sessions() as db:
            entries = await communication_service.get_session_entries(db, student_id)
            self.assertEqual(len(entries), 1)
            entry = StudentSessionEntry(**entries[0])
            self.assertEqual(entry.progress, "p")
            self.assertEqual(entry.homework, "h")
            self.assertEqual(entry.exam_scope, "next")
            self.assertEqual(entry.exam_today, "today")
            self.assertEqual(entry.announcements, "a")
            self.assertEqual(entry.class_exam_today, "class today")

    async def test_parent_view_hides_dropped_course(self):
        student_id, course_id = await self.seed()
        await self.create_session(student_id, course_id)

        async with self.sessions() as db:
            entries = await communication_service.get_session_entries(db, student_id)
            self.assertEqual(len(entries), 1)

        await self.set_enrollment_status(student_id, course_id, "dropped")

        async with self.sessions() as db:
            entries = await communication_service.get_session_entries(db, student_id)
            self.assertEqual(entries, [])

    async def test_entries_before_enrollment_date_hidden(self):
        """12/5 才加入的學生，不應看到 12/5 之前的聯絡簿（前端 bug 回報）。"""
        student_id, course_id = await self.seed()
        await self.create_session(student_id, course_id)

        async with self.sessions() as db:
            enrollment = (await db.execute(
                select(Enrollment).where(
                    Enrollment.student_id == student_id,
                    Enrollment.course_id == course_id,
                )
            )).scalar_one()
            enrollment.enrolled_at = datetime.combine(
                self.day + timedelta(days=1), datetime.min.time()
            )
            await db.commit()

        week_start = self.day - timedelta(days=self.day.weekday())
        async with self.sessions() as db:
            entries = await communication_service.get_session_entries(db, student_id)
            weekly = await communication_service.get_session_weekly(
                db, student_id, week_start=week_start
            )
            self.assertEqual(entries, [])
            self.assertEqual(weekly, [])


    async def test_signing_today_punch_session_fills_enrolled_students(self):
        """12/19 客戶回報：打卡自動建立只含已刷卡學生的名單，家長一簽核就凍結；
        簽核當下要先補齊目前 active 選課學生，今天人數才不會少。"""
        student_id, course_id = await self.seed()
        async with self.sessions() as db:
            other = Student(
                student_name="kid2",
                gender="M",
                birth_date=date(2010, 1, 1),
                school="school",
                grade="5",
                parent_name="parent",
                phone="0912345678",
                followup_status="在籍",
            )
            db.add(other)
            await db.flush()
            db.add(Enrollment(
                student_id=other.id,
                course_id=course_id,
                enrolled_at=datetime.combine(self.day - timedelta(days=30), datetime.min.time()),
            ))
            session = CommunicationCourseSession(
                course_id=course_id,
                entry_date=datetime.now(TAIPEI_TZ).date(),
                punch_generated=True,
            )
            db.add(session)
            await db.flush()
            record = CommunicationSessionStudent(session_id=session.id, student_id=student_id)
            db.add(record)
            await db.commit()
            session_id, record_id, other_id = session.id, record.id, other.id

        async with self.sessions() as db:
            await communication_service.submit_session_feedback(db, record_id, student_id, True)
            await db.commit()

        async with self.sessions() as db:
            response = await _build_session_response(db, session_id)
            self.assertEqual(
                {s.student_id for s in response.students}, {student_id, other_id}
            )
            self.assertEqual(response.enrolled_count, 2)


if __name__ == "__main__":
    unittest.main()
