"""忘記密碼 30 分鐘重發限制與彈窗文案測試。"""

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
from app.utils.exceptions import ValidationException

SENT_MESSAGE = "我們已發送重設密碼連結至信箱mickey@example.com。"
COOLDOWN_MESSAGE = (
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
                result = await auth_service.request_password_reset(db, identifier)
                await db.commit()
        return result, send.await_count

    async def _forgot(self, identifier: str):
        with patch.object(auth_service.mail_service, "send_email_async", new=AsyncMock()):
            async with self.sessions() as db:
                result = await forgot_password(ForgotPasswordRequest(email=identifier), db)
                await db.commit()
        return result

    async def _token_count(self) -> int:
        async with self.sessions() as db:
            rows = (await db.execute(select(PasswordResetToken))).scalars().all()
        return len(rows)

    async def test_second_request_within_cooldown_skips_mail(self):
        self.assertEqual(await self._request(), (("sent", "mickey@example.com"), 1))
        self.assertEqual(await self._request(), (("cooldown", "mickey@example.com"), 0))
        self.assertEqual(await self._token_count(), 1)

    async def test_request_after_cooldown_sends_again(self):
        await self._request()
        async with self.sessions() as db:
            record = (await db.execute(select(PasswordResetToken))).scalars().first()
            record.created_at = datetime.now(timezone.utc).replace(
                tzinfo=None
            ) - timedelta(minutes=31)
            await db.commit()

        self.assertEqual(await self._request(), (("sent", "mickey@example.com"), 1))
        self.assertEqual(await self._token_count(), 2)

    async def test_unknown_account_sends_nothing(self):
        self.assertEqual(await self._request("nobody@example.com"), (("not_found", None), 0))
        self.assertEqual(await self._token_count(), 0)

    async def test_router_messages(self):
        self.assertEqual((await self._forgot("mickey@example.com"))["message"], SENT_MESSAGE)
        self.assertEqual((await self._forgot("mickey@example.com"))["message"], COOLDOWN_MESSAGE)

    async def test_router_unknown_account_raises(self):
        with self.assertRaises(ValidationException) as ctx:
            await self._forgot("nobody@example.com")
        self.assertEqual(ctx.exception.detail["message"], "您輸入的信箱或使用者名稱有誤")


if __name__ == "__main__":
    unittest.main()
