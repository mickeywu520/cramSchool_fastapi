import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import PasswordResetToken, RefreshToken, User
from app.routers.admin import delete_admin_user


class AdminUserDeleteTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.mkdtemp()
        db_path = Path(self.directory) / "admin_users.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def asyncTearDown(self):
        await self.engine.dispose()
        shutil.rmtree(self.directory, ignore_errors=True)

    async def test_delete_admin_user_with_tokens(self):
        # 回歸：refresh_tokens.user_id NOT NULL，登入過的帳號直接刪會 500。
        async with self.sessions() as db:
            actor = User(email="boss@example.com", role="admin", is_active=True)
            target = User(email="gone@example.com", role="user", is_active=False)
            db.add_all([actor, target])
            await db.flush()
            expires = datetime.now(timezone.utc) + timedelta(days=30)
            db.add(RefreshToken(user_id=target.id, token="t", expires_at=expires))
            db.add(
                PasswordResetToken(
                    user_id=target.id, token_hash="h", expires_at=expires
                )
            )
            await db.commit()
            actor_id, target_id = actor.id, target.id

        async with self.sessions() as db:
            actor = await db.get(User, actor_id)
            result = await delete_admin_user(target_id, db, actor)
            self.assertTrue(result["success"])

        async with self.sessions() as db:
            self.assertIsNone(await db.get(User, target_id))
            self.assertIsNone(
                (
                    await db.execute(
                        select(RefreshToken).where(RefreshToken.user_id == target_id)
                    )
                ).scalar_one_or_none()
            )
            self.assertIsNone(
                (
                    await db.execute(
                        select(PasswordResetToken).where(
                            PasswordResetToken.user_id == target_id
                        )
                    )
                ).scalar_one_or_none()
            )
