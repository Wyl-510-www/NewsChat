# 统计脚本的自检：用合成示例记录核对各项指标的分子分母。
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("eval_score", ROOT / "eval" / "score.py")
score = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(score)


class EvalScoreTests(unittest.TestCase):
    # 示例记录：单轮组答对基础轮但指代失败，多轮组全对。
    def setUp(self) -> None:
        self.rows = score.load_rows([ROOT / "eval" / "example_records.csv"])

    def test_single_metrics(self) -> None:
        summary = score.summarize(self.rows, "single")
        self.assertEqual(summary["rows"], 6)
        self.assertEqual(summary["groups"], 2)
        self.assertEqual(summary["hit3"], (2, 2))
        self.assertEqual(summary["ref"], (0, 3))
        self.assertEqual(summary["answer"], (3, 6))
        self.assertEqual(summary["full"], (0, 2))
        self.assertEqual(summary["citation"], (2, 2))

    def test_multi_metrics(self) -> None:
        summary = score.summarize(self.rows, "multi")
        self.assertEqual(summary["hit3"], (2, 2))
        self.assertEqual(summary["ref"], (3, 3))
        self.assertEqual(summary["answer"], (6, 6))
        self.assertEqual(summary["full"], (2, 2))
        self.assertEqual(summary["citation"], (6, 6))
        self.assertEqual(summary["fallback"], 0)

    def test_render_table(self) -> None:
        table = score.render(self.rows)
        self.assertIn("检索命中率 Hit@3", table)
        self.assertIn("100.0%（2/2）", table)
        self.assertIn("0.0%（0/3）", table)


if __name__ == "__main__":
    unittest.main()
