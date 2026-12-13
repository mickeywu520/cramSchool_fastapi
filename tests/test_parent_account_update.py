import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Student, User
from app.services import student_service
from app.utils.exceptions import ConflictException


class ParentAccountUpdateTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.mkdtemp()
        db_path = Path(self.directory) / "parent_update.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def asyncTearDown(self):
        await self.engine.dispose()
        shutil.rmtree(self.directory, ignore_errors=True)

    async def _seed(self):
        async with self.sessions() as db:
            parent = User(email="old@example.com", username="oldname", role="student")
            other = User(email="taken@example.com", username="takenname", role="student")
            db.add_all([parent, other])
            await db.flush()
            db.add(Student(
                parent_user_id=parent.id,
                student_name="小明",
                gender="M",
                birth_date=date(2010, 1, 1),
                school="school",
                grade="5",
                parent_name="家長",
                phone="0912345678",
            ))
            await db.commit()
            return parent.id

    async def test_parent_can_change_username_and_email(self):
        parent_id = await self._seed()
        async with self.sessions() as db:
            result = await student_service.update_student(db, parent_id, {
                "parent_username": "newname",
                "parent_email": "new@example.com",
            })
            await db.commit()
            self.assertEqual(result["parent_username"], "newname")
            self.assertEqual(result["parent_email"], "new@example.com")

    async def test_rejects_duplicate_email(self):
        parent_id = await self._seed()
        async with self.sessions() as db:
            with self.assertRaises(ConflictException):
                await student_service.update_student(db, parent_id, {
                    "parent_email": "taken@example.com",
                })
