"""離籍後重新加入課程：舊 enrollment 列還在（status=dropped），需復活不可新增。"""

import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Course, Enrollment, Student
from app.routers.admin import batch_enroll_students, create_enrollment
from app.schemas.course import BatchEnrollRequest, EnrollmentCreateRequest
from app.services.course_service import enroll_course
from app.utils.exceptions import ConflictException


class EnrollmentReactivateTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.mkdtemp()
        db_path = Path(self.directory) / "enroll.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with self.sessions() as db:
            course = Course(name="math", category="subject", subject="math", is_active=True)
            students = [
                Student(
                    student_name=name,
                    gender="M",
                    birth_date=date(2010, 1, 1),
                    school="school",
                    grade="5",
                    parent_name="parent",
                    phone="0912345678",
                    id_number=id_number,
                    followup_status="在籍",
                )
                for name, id_number in (("甲", "A111111111"), ("乙", "B222222222"))
            ]
            db.add(course)
            db.add_all(students)
            await db.flush()
            self.course_id = course.id
            self.student_ids = [s.id for s in students]
            await db.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()
        shutil.rmtree(self.directory, ignore_errors=True)

    async def _rows(self, db):
        return (
            await db.execute(select(Enrollment).where(Enrollment.course_id == self.course_id))
        ).scalars().all()

    async def test_create_enrollment_reactivates_dropped_row(self):
        async with self.sessions() as db:
            db.add(Enrollment(
                student_id=self.student_ids[0], course_id=self.course_id, status="dropped"
            ))
            await db.commit()

            result = await create_enrollment(
                EnrollmentCreateRequest(student_id=self.student_ids[0], course_id=self.course_id),
                db,
                None,
            )
            self.assertTrue(result["success"])

            rows = await self._rows(db)
            self.assertEqual(len(rows), 1, "不應新增第二列（會撞 UNIQUE）")
            self.assertEqual(rows[0].status, "active")

    async def test_create_enrollment_still_rejects_duplicate_active(self):
        async with self.sessions() as db:
            db.add(Enrollment(
                student_id=self.student_ids[0], course_id=self.course_id, status="active"
            ))
            await db.commit()
            with self.assertRaises(HTTPException) as ctx:
                await create_enrollment(
                    EnrollmentCreateRequest(student_id=self.student_ids[0], course_id=self.course_id),
                    db,
                    None,
                )
            self.assertEqual(ctx.exception.status_code, 409)

    async def test_batch_reactivates_dropped_and_adds_new(self):
        async with self.sessions() as db:
            db.add(Enrollment(
                student_id=self.student_ids[0], course_id=self.course_id, status="dropped"
            ))
            await db.commit()

            result = await batch_enroll_students(
                BatchEnrollRequest(student_ids=self.student_ids, course_id=self.course_id),
                db,
                None,
            )
            self.assertEqual(result["added"], 2)

            rows = await self._rows(db)
            self.assertEqual(len(rows), 2)
            self.assertTrue(all(row.status == "active" for row in rows))
            self.assertEqual(
                await db.scalar(select(func.count()).select_from(Enrollment)), 2
            )

    async def test_student_self_enroll_reactivates_dropped(self):
        async with self.sessions() as db:
            db.add(Enrollment(
                student_id=self.student_ids[0], course_id=self.course_id, status="dropped"
            ))
            await db.commit()

            enrollment = await enroll_course(db, self.student_ids[0], self.course_id)
            await db.commit()
            self.assertEqual(enrollment.status, "active")
            self.assertEqual(len(await self._rows(db)), 1)

            # 已 active 時仍回「已報名此課程」
            with self.assertRaises(ConflictException):
                await enroll_course(db, self.student_ids[0], self.course_id)
