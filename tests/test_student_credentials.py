import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Student, User
from app.services import auth_service, student_service
from app.utils.exceptions import ConflictException, UnauthorizedException
from app.utils.security import hash_password


class StudentCredentialsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.mkdtemp()
        db_path = Path(self.directory) / "credentials.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self._seq = 0

    async def asyncTearDown(self):
        await self.engine.dispose()
        shutil.rmtree(self.directory, ignore_errors=True)

    async def _register(self, account: str | None = "hs001", password: str = "kidpass123"):
        self._seq += 1
        async with self.sessions() as db:
            parent, student = await auth_service.register_user(db, {
                "email": f"parent{self._seq}@example.com",
                "password": "parent123",
                "parent_name": "禾爸",
                "phone": "0912345678",
                "students": [{
                    "student_name": "小禾",
                    "gender": "M",
                    "birth_date": date(2010, 1, 1),
                    "school": "school",
                    "grade": "5",
                    "id_number": account,
                    "login_password": password if account else None,
                }],
            })
            await db.commit()
            return parent.id, student.id

    async def test_register_with_account_and_password_can_login(self):
        await self._register()
        async with self.sessions() as db:
            result = await auth_service.login_user(db, "hs001", "kidpass123")
            await db.commit()
        self.assertTrue(result["access_token"])

    async def test_register_without_account_creates_no_login_user(self):
        _, student_id = await self._register(account=None)
        async with self.sessions() as db:
            student = await db.get(Student, student_id)
            self.assertIsNone(student.user_id)

    async def test_duplicate_account_is_rejected(self):
        await self._register()
        with self.assertRaises(ConflictException):
            await self._register()

    async def test_new_account_password_is_not_the_account(self):
        # 新註冊帳號的密碼是家長自訂的，不能再用「帳號＝密碼」登入
        await self._register(password="kidpass123")
        async with self.sessions() as db:
            with self.assertRaises(UnauthorizedException):
                await auth_service.login_user(db, "hs001", "hs001")

    async def test_student_response_includes_parent_account(self):
        parent_id, student_id = await self._register()
        async with self.sessions() as db:
            data = await student_service.get_student_response(db, parent_id, student_id)
        self.assertEqual(data["parent_email"], "parent1@example.com")
        self.assertEqual(data["parent_username"], "")

    async def test_update_student_changes_password(self):
        parent_id, student_id = await self._register()
        async with self.sessions() as db:
            await student_service.update_student(
                db, parent_id, {"login_password": "newpass456"}, student_id
            )
            await db.commit()
        async with self.sessions() as db:
            result = await auth_service.login_user(db, "hs001", "newpass456")
            self.assertTrue(result["access_token"])
        async with self.sessions() as db:
            with self.assertRaises(UnauthorizedException):
                await auth_service.login_user(db, "hs001", "kidpass123")

    async def test_legacy_account_with_id_as_password_is_blocked(self):
        # 舊註冊資料（帳號＝密碼＝身分證字號）不能再登入，需家長先設定新密碼
        async with self.sessions() as db:
            user = User(
                email=None,
                password_hash=hash_password("A123456789"),
                role="student",
                auth_provider="id_number",
            )
            db.add(user)
            await db.flush()
            db.add(Student(
                user_id=user.id,
                student_name="舊生",
                gender="M",
                birth_date=date(2009, 1, 1),
                school="school",
                grade="6",
                parent_name="禾爸",
                phone="0912345678",
                id_number="A123456789",
            ))
            await db.commit()
        async with self.sessions() as db:
            with self.assertRaises(UnauthorizedException):
                await auth_service.login_user(db, "A123456789", "A123456789")

    async def test_legacy_account_works_after_parent_sets_password(self):
        async with self.sessions() as db:
            parent = User(email="p@example.com", password_hash=hash_password("parent123"), role="student", auth_provider="email")
            user = User(email=None, password_hash=hash_password("A123456789"), role="student", auth_provider="id_number")
            db.add_all([parent, user])
            await db.flush()
            student = Student(
                user_id=user.id,
                parent_user_id=parent.id,
                student_name="舊生",
                gender="M",
                birth_date=date(2009, 1, 1),
                school="school",
                grade="6",
                parent_name="禾爸",
                phone="0912345678",
                id_number="A123456789",
            )
            db.add(student)
            await db.commit()
            parent_id, student_id = parent.id, student.id
        async with self.sessions() as db:
            await student_service.update_student(
                db, parent_id, {"login_password": "newpass456"}, student_id
            )
            await db.commit()
        async with self.sessions() as db:
            result = await auth_service.login_user(db, "A123456789", "newpass456")
            self.assertTrue(result["access_token"])
