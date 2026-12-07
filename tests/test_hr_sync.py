"""人資同步端點：每堂課日期展開與選課人數（12/07 新增、12/08 只回傳當天與之後）。"""

import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import Course, Enrollment, Student, Teacher
from app.routers.hr import _session_dates, course_headcounts
from app.services.attendance_service import TAIPEI_TZ


class HrSyncTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.mkdtemp()
        db_path = Path(self.directory) / "hr.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def asyncTearDown(self):
        await self.engine.dispose()
        shutil.rmtree(self.directory, ignore_errors=True)

    async def _seed(self):
        # 課程從上週排到本週，驗證只回傳今天與之後的課
        start = datetime.now(TAIPEI_TZ).date() - timedelta(days=7)
        async with self.sessions() as db:
            teacher = Teacher(name="王老師", subject="英文")
            db.add(teacher)
            await db.flush()
            course = Course(
                name="115上 國八英文",
                category="subject",
                subject="english",
                grade_level="國八",
                teacher_id=teacher.id,
                days_of_week="1,3",
                start_date=start,
                end_date=start + timedelta(days=13),
                start_time="1830",
                end_time="2130",
                is_active=True,
                is_teaching=True,
            )
            active = Student(
                student_name="小明", gender="M", birth_date=date(2010, 1, 1),
                school="school", grade="8", parent_name="爸爸", phone="0912345678",
            )
            dropped = Student(
                student_name="小華", gender="F", birth_date=date(2010, 1, 1),
                school="school", grade="8", parent_name="媽媽", phone="0912345678",
            )
            db.add_all([course, active, dropped])
            await db.flush()
            db.add_all([
                Enrollment(student_id=active.id, course_id=course.id, status="active"),
                Enrollment(student_id=dropped.id, course_id=course.id, status="dropped"),
            ])
            await db.commit()
            return course.id

    async def test_returns_today_and_future_only_with_active_count(self):
        await self._seed()
        async with self.sessions() as db:
            result = await course_headcounts(db, True)

        today = datetime.now(TAIPEI_TZ).date()
        expected = [
            (today + timedelta(days=i)).isoformat()
            for i in range(7)
            if (today + timedelta(days=i)).isoweekday() in (1, 3)
        ]
        self.assertTrue(expected)
        self.assertEqual(
            [row["session_date"] for row in result["sessions"]], expected
        )
        first = result["sessions"][0]
        self.assertEqual(first["course_name"], "115上 國八英文")
        self.assertEqual(first["teacher_name"], "王老師")
        self.assertEqual(first["start_time"], "18:30")
        self.assertEqual(first["end_time"], "21:30")
        self.assertEqual(first["student_count"], 1)

    async def test_course_without_period_has_no_sessions(self):
        course = Course(name="未設定", category="subject", subject="math")
        self.assertEqual(_session_dates(course), [])


if __name__ == "__main__":
    unittest.main()
