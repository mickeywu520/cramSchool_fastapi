"""三項成績指標（高標／均標／低標）計算與分類。"""

import unittest

from app.services.communication_service import calculate_score_standards, classify_score


class ScoreStandardsTest(unittest.TestCase):
    def test_ten_scores_discrete_percentile(self):
        # 客戶範例：PR75 = 90（pos 7.5 → 第 8 位）、PR25 = 68（pos 2.5 → 第 3 位）
        standards = calculate_score_standards([50, 62, 68, 74, 78, 82, 85, 90, 92, 96])
        self.assertEqual(standards, {"high": 90, "average": 77.7, "low": 68})

    def test_even_count_integer_position_averages_pair(self):
        # n=8：pos 6 取 s[5]、s[6] 平均；pos 2 取 s[1]、s[2] 平均
        standards = calculate_score_standards([100, 90, 80, 70, 60, 50, 40, 30])
        self.assertEqual(standards, {"high": 85, "average": 65, "low": 45})

    def test_classify_score(self):
        standards = calculate_score_standards([50, 62, 68, 74, 78, 82, 85, 90, 92, 96])
        self.assertEqual(classify_score(96, standards), ("高標", 90))
        self.assertEqual(classify_score(80, standards), ("均標", 77.7))
        self.assertEqual(classify_score(68, standards), ("低標", 68))
        self.assertEqual(classify_score(None, standards), (None, None))

    def test_empty_and_single_scores(self):
        self.assertIsNone(calculate_score_standards([]))
        standards = calculate_score_standards([70])
        self.assertEqual(standards, {"high": 70, "average": 70, "low": 70})
        self.assertEqual(classify_score(70, standards), ("高標", 70))


if __name__ == "__main__":
    unittest.main()
