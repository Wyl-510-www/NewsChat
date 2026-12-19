"""按对照实验记录表统计 NewsChat 的多轮/单轮指标。

用法:
    python eval/score.py eval/example_records.csv
    python eval/score.py eval/records/*.csv --out eval/summary.md

只使用标准库，字段含义见 eval/README.md。
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import OrderedDict
from pathlib import Path

REQUIRED_COLUMNS = (
    "group",
    "mode",
    "turn",
    "question",
    "expect",
    "expected_ids",
    "ref_ids",
    "display_ids",
    "answer_ok",
    "citation_ok",
    "citation_total",
    "elapsed_ms",
    "fallback",
)
TRUE_WORDS = {"1", "是", "y", "yes", "true", "对", "正确", "✓"}
FALSE_WORDS = {"0", "否", "n", "no", "false", "错", "错误", "✗"}
MODES = (("single", "单轮"), ("multi", "多轮"))


def parse_ids(text: object) -> list[str]:
    """把 ``83;41;72`` 这类文本拆成 ID 列表，兼容逗号、顿号与空格分隔。"""
    raw = str(text or "").strip()
    for sep in ("，", ",", "、", " "):
        raw = raw.replace(sep, ";")
    return [part.strip() for part in raw.split(";") if part.strip()]


def parse_flag(text: object) -> int | None:
    """把人工判定列转成 1/0；空白表示不适用。"""
    value = str(text or "").strip().lower()
    if not value:
        return None
    if value in TRUE_WORDS:
        return 1
    if value in FALSE_WORDS:
        return 0
    return None


def parse_number(text: object) -> float | None:
    value = str(text or "").strip().replace("ms", "")
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def load_rows(paths: list[str | Path]) -> list[dict[str, str]]:
    """读取一份或多份记录 CSV，校验表头并跳过完全空白行。"""
    rows: list[dict[str, str]] = []
    for raw_path in paths:
        path = Path(raw_path)
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            missing = [name for name in REQUIRED_COLUMNS if name not in (reader.fieldnames or [])]
            if missing:
                raise ValueError(f"{path} 缺少列: {', '.join(missing)}")
            for line in reader:
                if not any(str(value or "").strip() for value in line.values()):
                    continue
                row = {key: str(value or "").strip() for key, value in line.items() if key}
                row["_file"] = path.name
                rows.append(row)
    return rows


def summarize(rows: list[dict[str, str]], mode: str) -> dict[str, object]:
    """统计一种对话模式下的各项指标，返回分子分母方便核对。"""
    chosen = [row for row in rows if row.get("mode", "").strip().lower() == mode]

    hit_num = hit_den = 0
    ref_num = ref_den = 0
    answer_num = answer_den = 0
    cite_num = cite_den = 0
    elapsed: list[float] = []
    fallback = 0
    groups: "OrderedDict[str, list[dict[str, str]]]" = OrderedDict()

    for row in chosen:
        expect = row.get("expect", "").strip().lower()
        expected = parse_ids(row.get("expected_ids"))

        # 检索命中率：只看需要列出清单（检索）且有标准报道的轮次，前三条展示清单命中任一标准 ID 即算命中。
        if expect == "list" and expected:
            hit_den += 1
            if any(item in parse_ids(row.get("display_ids"))[:3] for item in expected):
                hit_num += 1

        # 指代准确率：序号/代词选文类轮次，实际引用集合与标准 ID 集合完全一致才算对。
        if expect in ("select", "compare") and expected:
            ref_den += 1
            if set(parse_ids(row.get("ref_ids"))) == set(expected):
                ref_num += 1

        answer_flag = parse_flag(row.get("answer_ok"))
        if answer_flag is not None:
            answer_den += 1
            answer_num += answer_flag

        total_value = parse_number(row.get("citation_total"))
        if total_value is not None:
            total = int(total_value)
            ok = int(parse_number(row.get("citation_ok")) or 0)
            if total > 0:
                cite_den += total
                cite_num += min(ok, total)

        value = parse_number(row.get("elapsed_ms"))
        if value is not None:
            elapsed.append(value)

        if str(row.get("fallback", "")).strip().lower() in TRUE_WORDS:
            fallback += 1

        group = row.get("group", "").strip()
        if group:
            groups.setdefault(group, []).append(row)

    full_groups = 0
    for turns in groups.values():
        flags = [parse_flag(turn.get("answer_ok")) for turn in turns]
        if len(turns) == 3 and all(flag == 1 for flag in flags):
            full_groups += 1

    return {
        "rows": len(chosen),
        "groups": len(groups),
        "hit3": (hit_num, hit_den),
        "ref": (ref_num, ref_den),
        "answer": (answer_num, answer_den),
        "full": (full_groups, len(groups)),
        "citation": (cite_num, cite_den),
        "elapsed": elapsed,
        "fallback": fallback,
    }


def percent(pair: tuple[int, int]) -> str:
    num, den = pair
    if not den:
        return "—（0/0）"
    return f"{num / den * 100:.1f}%（{num}/{den}）"


def average(values: list[float]) -> str:
    if not values:
        return "—"
    return f"{sum(values) / len(values):.0f}"


def render(rows: list[dict[str, str]]) -> str:
    summary = {mode: summarize(rows, mode) for mode, _ in MODES}
    lines = [
        "| 指标 | 单轮 | 多轮 |",
        "|---|---:|---:|",
        f"| 记录行数 / 组数 | {summary['single']['rows']} / {summary['single']['groups']} | {summary['multi']['rows']} / {summary['multi']['groups']} |",
        f"| 检索命中率 Hit@3 | {percent(summary['single']['hit3'])} | {percent(summary['multi']['hit3'])} |",
        f"| 指代准确率 | {percent(summary['single']['ref'])} | {percent(summary['multi']['ref'])} |",
        f"| 回答正确率 | {percent(summary['single']['answer'])} | {percent(summary['multi']['answer'])} |",
        f"| 多轮任务完成率（三轮全对组数/组数） | {percent(summary['single']['full'])} | {percent(summary['multi']['full'])} |",
        f"| 引用准确率 | {percent(summary['single']['citation'])} | {percent(summary['multi']['citation'])} |",
        f"| 平均耗时（ms） | {average(summary['single']['elapsed'])} | {average(summary['multi']['elapsed'])} |",
        f"| 回退轮次 | {summary['single']['fallback']} | {summary['multi']['fallback']} |",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="统计 NewsChat 单轮/多轮对照实验记录")
    parser.add_argument("records", nargs="+", help="一份或多份 records CSV")
    parser.add_argument("--out", default="", help="把 Markdown 结果另存到文件")
    args = parser.parse_args(argv)

    try:
        rows = load_rows(args.records)
    except (OSError, ValueError) as exc:
        print(f"读取记录失败: {exc}", file=sys.stderr)
        return 1
    if not rows:
        print("记录为空，没有可统计的行。", file=sys.stderr)
        return 1

    table = render(rows)
    print(table)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(table + "\n", encoding="utf-8")
        print(f"\n已写入: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
