"""忘記密碼 30 分鐘重發限制測試。"""

import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import PasswordResetToken, User
from app.routers.auth import forgot_password
from app.schemas.auth import ForgotPasswordRequest
from app.services import auth_service

EXPECTED_MESSAGE = (
    "我們已將信件發送至您的信箱 mickey@example.com。"
    "若未收到，請先檢查垃圾郵件匣，或於 30 分鐘後 再次申請重發。"
)


class PasswordResetCooldownTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.mkdtemp()
        db_path = Path(self.directory) / "password_reset.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with self.sessions() as db:
            db.add(
                User(
                    email="mickey@example.com",
                    username="mickey",
                    role="student",
                    is_active=True,
                    password_hash="x",
                )
            )
            await db.commit()

    async def asyncTearDown(self):
        await self.engine.dispose()
        shutil.rmtree(self.directory, ignore_errors=True)

    async def _request(self, identifier: str = "mickey@example.com"):
        with patch.object(
            auth_service.mail_service, "send_email_async", new=AsyncMock()
        ) as send:
            async with self.sessions() as db:
                email = await auth_service.request_password_reset(db, identifier)
                await db.commit()
        return email, send.await_count

    async def _token_count(self) -> int:
        async with self.sessions() as db:
            rows = (await db.execute(select(PasswordResetToken))).scalars().all()
        return len(rows)

    async def test_second_request_within_cooldown_skips_mail(self):
        self.assertEqual(await self._request(), ("mickey@example.com", 1))
        self.assertEqual(await self._request(), ("mickey@example.com", 0))
        self.assertEqual(await self._token_count(), 1)

    async def test_request_after_cooldown_sends_again(self):
        await self._request()
        async with self.sessions() as db:
            record = (await db.execute(select(PasswordResetToken))).scalars().first()
            record.created_at = datetime.now(timezone.utc).replace(
                tzinfo=None
            ) - timedelta(minutes=31)
            await db.commit()

        self.assertEqual(await self._request(), ("mickey@example.com", 1))
        self.assertEqual(await self._token_count(), 2)

    async def test_unknown_account_sends_nothing(self):
        self.assertEqual(await self._request("nobody@example.com"), (None, 0))
        self.assertEqual(await self._token_count(), 0)

    async def test_router_message_contains_email_and_cooldown_hint(self):
        with patch.object(auth_service.mail_service, "send_email_async", new=AsyncMock()):
            async with self.sessions() as db:
                result = await forgot_password(
                    ForgotPasswordRequest(email="mickey@example.com"), db
                )
                await db.commit()
        self.assertEqual(result["message"], EXPECTED_MESSAGE)

    async def test_router_message_for_unknown_email_uses_typed_value(self):
        with patch.object(
            auth_service.mail_service, "send_email_async", new=AsyncMock()
        ) as send:
            async with self.sessions() as db:
                result = await forgot_password(
                    ForgotPasswordRequest(email="nobody@example.com"), db
                )
                await db.commit()
        self.assertEqual(
            result["message"],
            "我們已將信件發送至您的信箱 nobody@example.com。"
            "若未收到，請先檢查垃圾郵件匣，或於 30 分鐘後 再次申請重發。",
        )
        self.assertEqual(send.await_count, 0)


if __name__ == "__main__":
    unittest.main()
