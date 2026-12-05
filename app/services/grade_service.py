"""每年 7/1 自動升級學生年級（非離籍）。

升級結果寫回 students.grade；家長手動修改功能不受影響。
以 site_settings.last_grade_rollover_year 記錄年度，容器重啟不會重複升級。
"""

import asyncio
import logging
from datetime import datetime

from sqlalchemy import select

from app.database import async_session
from app.models.site_setting import SiteSetting
from app.models.student import Student
from app.services.attendance_service import TAIPEI_TZ

logger = logging.getLogger(__name__)

ROLLOVER_MONTH_DAY = (7, 1)
ROLLOVER_SETTING_KEY = "last_grade_rollover_year"

# 高三不升級（畢業）；舊格式年級（如「國二」「高中三年級」）不在表內，維持原值。
GRADE_NEXT = {
    "小一": "小二",
    "小二": "小三",
    "小三": "小四",
    "小四": "小五",
    "小五": "小六",
    "小六": "國七",
    "國七": "國八",
    "國八": "國九",
    "國九": "高一",
    "高一": "高二",
    "高二": "高三",
}


async def rollover_grades_if_due(
    session_factory=async_session, now: datetime | None = None
) -> int:
    """若今年 7/1 之後還沒升級過，升級所有非離籍學生。回傳更新筆數。"""
    now = now or datetime.now(TAIPEI_TZ)
    if (now.month, now.day) < ROLLOVER_MONTH_DAY:
        return 0
    year = str(now.year)
    async with session_factory() as db:
        setting = await db.get(SiteSetting, ROLLOVER_SETTING_KEY)
        if setting is None:
            # 首次安裝只記錄年度、不升級，避免部署當下（非 7/1）把全校年級多升一級
            db.add(SiteSetting(key=ROLLOVER_SETTING_KEY, value=year))
            await db.commit()
            logger.info("[GRADE] 首次安裝，記錄升級基準年度 %s，本次不升級", year)
            return 0
        if setting.value == year:
            return 0
        students = (
            await db.execute(select(Student).where(Student.followup_status != "離籍"))
        ).scalars().all()
        updated = 0
        for student in students:
            next_grade = GRADE_NEXT.get(student.grade)
            if next_grade:
                student.grade = next_grade
                updated += 1
        setting.value = year
        await db.commit()
        logger.info("[GRADE] %s 年升級完成，更新 %s 筆", year, updated)
        return updated


async def grade_rollover_loop(interval_seconds: int = 3600) -> None:
    """啟動後立刻檢查一次，之後每小時檢查（7/1 00:00 後一小時內升級）。"""
    while True:
        try:
            await rollover_grades_if_due()
        except Exception:
            logger.exception("[GRADE] 自動升級失敗")
        await asyncio.sleep(interval_seconds)
