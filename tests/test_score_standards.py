"""五項成績指標（頂標／前標／均標／後標／底標）計算與分類。"""

import unittest

from app.services.communication_service import calculate_score_standards, classify_score


class ScoreStandardsTest(unittest.TestCase):
    def test_even_class_example_a(self):
        standards = calculate_score_standards([100, 90, 80, 70, 60, 50, 40, 30])
        self.assertEqual(standards, {
            "top": 95, "front": 85, "average": 65, "rear": 45, "bottom": 35,
        })

    def test_odd_class_example_b(self):
        standards = calculate_score_standards([100, 90, 80, 70, 60, 50, 40])
        self.assertEqual(standards, {
            "top": 95, "front": 85, "average": 70, "rear": 55, "bottom": 45,
        })

    def test_classify_score(self):
        standards = calculate_score_standards([100, 90, 80, 70, 60, 50, 40])
        self.assertEqual(classify_score(100, standards), ("頂標", 95))
        self.assertEqual(classify_score(90, standards), ("前標", 85))
        self.assertEqual(classify_score(70, standards), ("均標", 70))
        self.assertEqual(classify_score(64, standards), ("後標", 55))
        self.assertEqual(classify_score(40, standards), ("底標", 45))
        self.assertEqual(classify_score(None, standards), (None, None))

    def test_empty_and_single_scores(self):
        self.assertIsNone(calculate_score_standards([]))
        standards = calculate_score_standards([70])
        self.assertEqual(standards, {
            "top": 70, "front": 70, "average": 70, "rear": 70, "bottom": 70,
        })
        self.assertEqual(classify_score(70, standards), ("頂標", 70))


if __name__ == "__main__":
    unittest.main()
