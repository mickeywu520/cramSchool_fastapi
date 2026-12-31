"""訂餐系統純邏輯測試：家長 16:00 截止與鎖定判斷。"""

import unittest
from datetime import date, datetime, timedelta, timezone

from app.services.meal_service import is_parent_editable

TAIPEI = timezone(timedelta(hours=8))


class MealServiceTest(unittest.TestCase):
    def test_before_cutoff_same_day_editable(self):
        now = datetime(2026, 12, 31, 15, 59, tzinfo=TAIPEI)
        self.assertTrue(is_parent_editable(now, date(2026, 12, 31), False))

    def test_at_cutoff_same_day_not_editable(self):
        now = datetime(2026, 12, 31, 16, 0, tzinfo=TAIPEI)
        self.assertFalse(is_parent_editable(now, date(2026, 12, 31), False))

    def test_future_day_editable_any_time(self):
        now = datetime(2026, 12, 31, 23, 30, tzinfo=TAIPEI)
        self.assertTrue(is_parent_editable(now, date(2027, 1, 1), False))

    def test_past_day_not_editable(self):
        now = datetime(2026, 12, 31, 9, 0, tzinfo=TAIPEI)
        self.assertFalse(is_parent_editable(now, date(2026, 12, 30), False))

    def test_locked_blocks_even_before_cutoff(self):
        now = datetime(2026, 12, 31, 9, 0, tzinfo=TAIPEI)
        self.assertFalse(is_parent_editable(now, date(2026, 12, 31), True))


if __name__ == "__main__":
    unittest.main()
