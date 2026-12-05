"""7/1 年級自動升級：只升非離籍、高三不動、一年一次。"""

import shutil
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base
from app.models import SiteSetting, Student
from app.services.attendance_service import TAIPEI_TZ
from app.services.grade_service import ROLLOVER_SETTING_KEY, rollover_grades_if_due


class GradeRolloverTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.mkdtemp()
        db_path = Path(self.directory) / "grade.db"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with self.sessions() as db:
            db.add_all([
                self._student("小六在籍", "小六", "在籍"),
                self._student("高三在籍", "高三", "在籍"),
                self._student("國七離籍", "國七", "離籍"),
                self._student("舊格式", "國二", "在籍"),
            ])
            # 模擬去年已升級過（首次安裝基準由 test_first_install 驗證）
            db.add(SiteSetting(key=ROLLOVER_SETTING_KEY, value="2026"))
            await db.commit()

    def _student(self, name: str, grade: str, status: str) -> Student:
        return Student(
            student_name=name,
            gender="M",
            birth_date=date(2010, 1, 1),
            school="school",
            grade=grade,
            parent_name="parent",
            phone="0912345678",
            followup_status=status,
        )

    async def asyncTearDown(self):
        await self.engine.dispose()
        shutil.rmtree(self.directory, ignore_errors=True)

    async def _grades(self) -> dict[str, str]:
        async with self.sessions() as db:
            rows = (await db.execute(select(Student))).scalars().all()
            return {s.student_name: s.grade for s in rows}

    async def test_before_july_first_does_nothing(self):
        updated = await rollover_grades_if_due(
            self.sessions, datetime(2027, 6, 30, 23, 59, tzinfo=TAIPEI_TZ)
        )
        self.assertEqual(updated, 0)
        self.assertEqual((await self._grades())["小六在籍"], "小六")

    async def test_rollover_skips_left_and_senior(self):
        updated = await rollover_grades_if_due(
            self.sessions, datetime(2027, 7, 1, 0, 1, tzinfo=TAIPEI_TZ)
        )
        self.assertEqual(updated, 1)
        grades = await self._grades()
        self.assertEqual(grades["小六在籍"], "國七")
        self.assertEqual(grades["高三在籍"], "高三")
        self.assertEqual(grades["國七離籍"], "國七")
        self.assertEqual(grades["舊格式"], "國二")

        async with self.sessions() as db:
            setting = await db.get(SiteSetting, ROLLOVER_SETTING_KEY)
            self.assertEqual(setting.value, "2027")

    async def test_first_install_records_baseline_without_upgrading(self):
        """部署當下不是 7/1，不可把全校年級多升一級；只記錄基準年度。"""
        async with self.sessions() as db:
            setting = await db.get(SiteSetting, ROLLOVER_SETTING_KEY)
            await db.delete(setting)
            await db.commit()

        updated = await rollover_grades_if_due(
            self.sessions, datetime(2027, 7, 1, 0, 1, tzinfo=TAIPEI_TZ)
        )
        self.assertEqual(updated, 0)
        self.assertEqual((await self._grades())["小六在籍"], "小六")
        async with self.sessions() as db:
            setting = await db.get(SiteSetting, ROLLOVER_SETTING_KEY)
            self.assertEqual(setting.value, "2027")

    async def test_runs_only_once_per_year(self):
        now = datetime(2027, 7, 1, 0, 1, tzinfo=TAIPEI_TZ)
        await rollover_grades_if_due(self.sessions, now)
        updated = await rollover_grades_if_due(self.sessions, now)
        self.assertEqual(updated, 0)
        self.assertEqual((await self._grades())["小六在籍"], "國七")


if __name__ == "__main__":
    unittest.main()
