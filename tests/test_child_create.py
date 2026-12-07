import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Student, User
from app.services import student_service
from app.utils.exceptions import ConflictException, NotFoundException


class ChildCreateTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.mkdtemp()
        db_path = Path(self.directory) / "children.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def asyncTearDown(self):
        await self.engine.dispose()
        shutil.rmtree(self.directory, ignore_errors=True)

    async def _seed_parent(self):
        async with self.sessions() as db:
            parent = User(email="parent@example.com", role="student", auth_provider="email")
            db.add(parent)
            await db.flush()
            db.add(Student(
                parent_user_id=parent.id,
                student_name="老大",
                gender="M",
                birth_date=date(2010, 1, 1),
                school="school",
                grade="5",
                parent_name="禾爸",
                phone="0912345678",
            ))
            await db.commit()
            return parent.id

    async def test_creates_child_and_copies_parent_contact(self):
        parent_id = await self._seed_parent()
        async with self.sessions() as db:
            result = await student_service.create_child(db, parent_id, {
                "student_name": "老二",
                "gender": "F",
                "birth_date": date(2012, 3, 4),
                "id_number": "F123456789",
                "login_password": "secret123",
                "school": "school",
                "grade": "3",
                "class_name": "3A",
            })
            await db.commit()
            self.assertEqual(result["student_name"], "老二")
            self.assertEqual(result["parent_name"], "禾爸")
            self.assertEqual(result["phone"], "0912345678")
            students = (
                await db.execute(select(Student).where(Student.parent_user_id == parent_id))
            ).scalars().all()
            self.assertEqual(len(students), 2)
            child = next(s for s in students if s.student_name == "老二")
            self.assertEqual(child.followup_status, "待聯繫")
            self.assertEqual(child.id_number, "F123456789")

    async def test_rejects_missing_login_credentials(self):
        parent_id = await self._seed_parent()
        async with self.sessions() as db:
            with self.assertRaises(ConflictException):
                await student_service.create_child(db, parent_id, {
                    "student_name": "無帳號",
                    "gender": "M",
                    "birth_date": date(2012, 3, 4),
                    "school": "school",
                    "grade": "3",
                })

    async def test_rejects_more_than_three_children(self):
        parent_id = await self._seed_parent()
        async with self.sessions() as db:
            for i in range(2):
                await student_service.create_child(db, parent_id, {
                    "student_name": f"小孩{i}",
                    "gender": "M",
                    "birth_date": date(2012, 3, 4),
                    "id_number": f"A12345678{i}",
                    "login_password": "secret123",
                    "school": "school",
                    "grade": "3",
                })
            await db.commit()
        async with self.sessions() as db:
            with self.assertRaises(ConflictException):
                await student_service.create_child(db, parent_id, {
                    "student_name": "第四位",
                    "gender": "M",
                    "birth_date": date(2012, 3, 4),
                    "id_number": "A999999999",
                    "login_password": "secret123",
                    "school": "school",
                    "grade": "3",
                })

    async def test_rejects_user_without_parent_student(self):
        async with self.sessions() as db:
            with self.assertRaises(NotFoundException):
                await student_service.create_child(db, 999, {
                    "student_name": "孤兒",
                    "gender": "M",
                    "birth_date": date(2012, 3, 4),
                    "id_number": "A111111111",
                    "login_password": "secret123",
                    "school": "school",
                    "grade": "3",
                })
