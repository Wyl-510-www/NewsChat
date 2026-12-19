# 统计脚本与正式校验的自检：用合成示例核对指标、list_updated 判定与 --strict 完整性校验。
import contextlib
import csv
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("eval_score", ROOT / "eval" / "score.py")
score = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(score)

FIELDS = [
    "group", "type", "owner", "mode", "turn", "question", "expect", "expected_ids", "ref_ids", "ref_links",
    "display_ids", "list_updated", "actual_mode", "answer", "answer_ok", "citation_ok", "citation_total",
    "elapsed_ms", "fallback", "fail_reason", "note",
]


def make_official_rows() -> list[dict[str, str]]:
    """构造单轮/多轮各 15 组、每组 3 轮、全部答对的正式记录。"""
    rows: list[dict[str, str]] = []
    for mode in ("single", "multi"):
        for index in range(1, 16):
            group = f"{index:02d}"
            base = {key: "" for key in FIELDS}
            rows.append({
                **base, "group": group, "type": "基础查询", "owner": "C", "mode": mode, "turn": "1",
                "question": f"列出第 {index} 组新闻", "expect": "list", "expected_ids": "83;41;72",
                "display_ids": "83;41;72", "list_updated": "是", "actual_mode": "local",
                "answer": "示例回答", "answer_ok": "1", "elapsed_ms": "800", "fallback": "否",
            })
            rows.append({
                **base, "group": group, "type": "基础查询", "owner": "C", "mode": mode, "turn": "2",
                "question": "帮我总结第二条", "expect": "select", "expected_ids": "41", "ref_ids": "41",
                "display_ids": "83;41;72", "list_updated": "否", "actual_mode": "local",
                "answer": "示例回答", "answer_ok": "1", "citation_ok": "1", "citation_total": "1",
                "elapsed_ms": "900", "fallback": "否",
            })
            rows.append({
                **base, "group": group, "type": "基础查询", "owner": "C", "mode": mode, "turn": "3",
                "question": "它和第一条有什么不同", "expect": "compare", "expected_ids": "41;83",
                "ref_ids": "83;41", "display_ids": "83;41;72", "list_updated": "否", "actual_mode": "local",
                "answer": "示例回答", "answer_ok": "1", "citation_ok": "2", "citation_total": "2",
                "elapsed_ms": "1000", "fallback": "否",
            })
    return rows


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
        self.assertIn("调试统计", table)
        self.assertIn("检索命中率 Hit@3", table)
        self.assertIn("100.0%（2/2）", table)
        self.assertIn("0.0%（0/3）", table)

    # 本轮没有替换清单（list_updated=否）时，即使旧清单含标准 ID 也不算命中。
    def test_hit_requires_this_turn_list_updated(self) -> None:
        rows = [dict(row) for row in self.rows]
        for row in rows:
            if row["group"] == "01" and row["turn"] == "1" and row["mode"] == "multi":
                row["list_updated"] = "否"
        self.assertEqual(score.summarize(rows, "multi")["hit3"], (1, 2))

    # 正式校验：示例只有 01、13 两组，必须报出缺失组与缺失轮次；重复行也要报出。
    def test_validate_flags_missing_and_duplicate(self) -> None:
        errors = score.validate(self.rows)
        self.assertTrue(any("缺第" in item for item in errors))
        self.assertTrue(any("第 02 组" in item for item in errors))
        duplicated = self.rows + [self.rows[0]]
        self.assertTrue(any("重复记录" in item for item in score.validate(duplicated)))
        # list 轮次的 list_updated 留空也要在正式校验里报出来。
        blank = [dict(row) for row in self.rows]
        blank[0]["list_updated"] = ""
        self.assertTrue(any("list_updated" in item for item in score.validate(blank)))

    # mode/expect/actual_mode 写错要在校验里报出，不能被静默忽略后仍算正式成绩。
    def test_validate_flags_invalid_values(self) -> None:
        rows = [dict(row) for row in make_official_rows()]
        rows[0]["mode"] = "singel"
        rows[1]["expect"] = "selec"
        rows[2]["actual_mode"] = "模型回答"
        errors = score.validate(rows)
        self.assertTrue(any("mode「singel」" in item for item in errors))
        self.assertTrue(any("expect「selec」" in item for item in errors))
        self.assertTrue(any("actual_mode「模型回答」" in item for item in errors))

    # 调试统计的表头不能写 15 组（分母其实是已记录组数）；正式汇总才按 15 组；行名不能写成“多轮任务完成率”。
    def test_completion_label_matches_denominator(self) -> None:
        debug_table = score.render(self.rows)
        self.assertIn("已记录组数", debug_table)
        self.assertNotIn("三轮全对组数/15 组", debug_table)
        official_table = score.render(make_official_rows(), official=True)
        self.assertIn("三轮全对组数/15 组", official_table)
        for table in (debug_table, official_table):
            self.assertIn("| 任务完成率（", table)
            self.assertNotIn("多轮任务完成率", table)

    # answer_ok / fallback 填了无法识别的值、引用数或耗时不是非负数字、引用数大于总数，都要在正式校验里报出。
    def test_validate_flags_unreadable_judgements_and_numbers(self) -> None:
        rows = [dict(row) for row in make_official_rows()]
        rows[0]["answer_ok"] = "待定"
        rows[0]["fallback"] = "不确定"
        rows[1]["citation_total"] = "两个"
        rows[1]["citation_ok"] = "1"
        rows[2]["citation_ok"] = "3"  # citation_total 为 2
        rows[3]["elapsed_ms"] = "很快"
        rows[4]["citation_ok"] = ""  # citation_total 为 1，应同时填写
        errors = score.validate(rows)
        self.assertTrue(any("answer_ok「待定」" in item for item in errors))
        self.assertTrue(any("fallback「不确定」" in item for item in errors))
        self.assertTrue(any("citation_total「两个」" in item for item in errors))
        self.assertTrue(any("citation_ok 3 大于 citation_total 2" in item for item in errors))
        self.assertTrue(any("elapsed_ms「很快」" in item for item in errors))
        self.assertTrue(any("citation_ok 与 citation_total 应同时填写" in item for item in errors))
        # 合法记录不应被误报。
        self.assertEqual(score.validate(make_official_rows()), [])

    # 引用数填写异常时分子不应被算成负数。
    def test_citation_clamped(self) -> None:
        rows = [dict(row) for row in self.rows]
        rows[0]["citation_ok"] = "-2"
        self.assertEqual(score.summarize(rows, "single")["citation"], (1, 2))

    # 通配路径（Windows cmd 不展开 *）由脚本自行展开；没有匹配时报错。
    def test_glob_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("a.csv", "b.csv"):
                Path(tmp, name).write_text(
                    (ROOT / "eval" / "example_records.csv").read_text(encoding="utf-8-sig"),
                    encoding="utf-8-sig")
            rows = score.load_rows([str(Path(tmp) / "*.csv")])
            self.assertEqual(len(rows), len(self.rows) * 2)
            with self.assertRaises(ValueError):
                score.load_rows([str(Path(tmp) / "*.none")])

    # 15 组齐全时校验通过，整组完成率按 15 组作分母。
    def test_official_full_groups(self) -> None:
        rows = make_official_rows()
        self.assertEqual(score.validate(rows), [])
        summary = score.summarize(rows, "multi", official=True)
        self.assertEqual(summary["full"], (15, 15))
        self.assertEqual(summary["hit3"], (15, 15))
        self.assertEqual(summary["answer"], (45, 45))
        table = score.render(rows, official=True)
        self.assertIn("正式汇总", table)
        self.assertIn("100.0%（15/15）", table)

        for row in rows:
            if row["mode"] == "multi" and row["group"] == "02" and row["turn"] == "1":
                row["answer_ok"] = "0"  # 让第 02 组多轮第 1 轮错
        partial = score.summarize(rows, "multi", official=True)
        self.assertEqual(partial["full"], (14, 15))

    # 命令行：默认调试统计允许不完整；加 --strict 必须报错退出且不写结果；完整记录可正式汇总。
    def test_cli_strict(self) -> None:
        example = str(ROOT / "eval" / "example_records.csv")
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(score.main([example]), 0)
            self.assertEqual(score.main(["--strict", example]), 2)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "records.csv"
            with path.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=FIELDS)
                writer.writeheader()
                writer.writerows(make_official_rows())
            out = Path(tmp) / "summary.md"
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(score.main(["--strict", str(path), "--out", str(out)]), 0)
            body = out.read_text(encoding="utf-8")
            self.assertIn("正式汇总", body)
            self.assertIn("100.0%（45/45）", body)


if __name__ == "__main__":
    unittest.main()
