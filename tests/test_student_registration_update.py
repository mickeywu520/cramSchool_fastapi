import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Student
from app.routers.admin import update_student_registration
from app.schemas.student import StudentRegistrationUpdateRequest


class StudentRegistrationUpdateTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.mkdtemp()
        db_path = Path(self.directory) / "registration.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def asyncTearDown(self):
        await self.engine.dispose()
        shutil.rmtree(self.directory, ignore_errors=True)

    async def _seed(self, card="ABCD1234", remark="原備註"):
        async with self.sessions() as db:
            student = Student(
                student_name="小明",
                gender="M",
                birth_date=date(2010, 1, 1),
                school="school",
                grade="5",
                parent_name="家長",
                phone="0912345678",
                card_number=card,
                remark=remark,
            )
            db.add(student)
            await db.commit()
            return student.id

    async def _get(self, student_id):
        async with self.sessions() as db:
            return (
                await db.execute(select(Student).where(Student.id == student_id))
            ).scalar_one()

    async def test_null_clears_card_number_and_remark(self):
        student_id = await self._seed()
        async with self.sessions() as db:
            await update_student_registration(
                student_id,
                StudentRegistrationUpdateRequest(card_number=None, remark=None),
                db,
                None,
            )
        student = await self._get(student_id)
        self.assertIsNone(student.card_number)
        self.assertIsNone(student.remark)

    async def test_partial_update_keeps_card_number(self):
        student_id = await self._seed()
        async with self.sessions() as db:
            await update_student_registration(
                student_id,
                StudentRegistrationUpdateRequest(remark="新備註"),
                db,
                None,
            )
        student = await self._get(student_id)
        self.assertEqual(student.card_number, "ABCD1234")
        self.assertEqual(student.remark, "新備註")
