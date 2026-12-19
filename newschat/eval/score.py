"""按对照实验记录表统计 NewsChat 的多轮/单轮指标。

用法:
    python eval/score.py eval/example_records.csv                    # 调试统计（不校验 15 组完整性）
    python eval/score.py eval/records/*.csv --strict --out eval/summary.md   # 正式汇总（逐模式校验 01–15 组）

只使用标准库，字段含义见 eval/README.md。
"""

from __future__ import annotations

import argparse
import csv
import glob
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
    "list_updated",
    "answer_ok",
    "citation_ok",
    "citation_total",
    "elapsed_ms",
    "fallback",
)
TRUE_WORDS = {"1", "是", "y", "yes", "true", "对", "正确", "✓"}
FALSE_WORDS = {"0", "否", "n", "no", "false", "错", "错误", "✗"}
MODES = (("single", "单轮"), ("multi", "多轮"))
OFFICIAL_GROUPS = tuple(f"{index:02d}" for index in range(1, 16))
OFFICIAL_TURNS = ("1", "2", "3")
ALLOWED_EXPECTS = ("list", "select", "compare", "clarify", "insufficient", "answer")
ALLOWED_ACTUAL_MODES = ("model", "local", "clarify", "insufficient")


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
    """读取一份或多份记录 CSV，校验表头并跳过完全空白行；路径支持 * 通配（Windows cmd 不会自动展开）。"""
    rows: list[dict[str, str]] = []
    expanded: list[str] = []
    for raw_path in paths:
        text = str(raw_path)
        if any(char in text for char in "*?["):
            matches = sorted(glob.glob(text))
            if not matches:
                raise ValueError(f"没有匹配的记录文件: {text}")
            expanded.extend(matches)
        else:
            expanded.append(text)
    for raw_path in expanded:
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


def validate(rows: list[dict[str, str]]) -> list[str]:
    """正式汇总前的完整性校验：逐模式覆盖 01–15 组、每组轮次 1/2/3 各一条，取值合法，list 轮次须填 list_updated。"""
    errors: list[str] = []
    for row in rows:
        mode_value = row.get("mode", "").strip().lower()
        source = row.get("_file", "?")
        where = f"{source} 组 {row.get('group', '') or '空'} 第 {row.get('turn', '') or '空'} 轮"
        if mode_value not in ("single", "multi"):
            errors.append(f"mode「{row.get('mode', '')}」不是 single/multi（{source}）")
        expect = row.get("expect", "").strip().lower()
        if expect not in ALLOWED_EXPECTS:
            errors.append(f"expect「{row.get('expect', '')}」不在 {'、'.join(ALLOWED_EXPECTS)} 中（{where}）")
        actual = row.get("actual_mode", "").strip().lower()
        if actual and actual not in ALLOWED_ACTUAL_MODES:
            errors.append(f"actual_mode「{row.get('actual_mode', '')}」不在 {'、'.join(ALLOWED_ACTUAL_MODES)} 中（{where}）")
        # 人工判定列填了无法识别的值会被统计静默跳过，正式校验要报出来。
        for column in ("answer_ok", "fallback"):
            raw = row.get(column, "").strip()
            if raw and parse_flag(raw) is None:
                errors.append(f"{where} 的 {column}「{raw}」无法识别，请填 1/0 或 是/否")
        numbers: dict[str, float | None] = {}
        for column in ("citation_ok", "citation_total", "elapsed_ms"):
            raw = row.get(column, "").strip()
            value = parse_number(raw) if raw else None
            numbers[column] = value
            if raw and (value is None or value < 0):
                errors.append(f"{where} 的 {column}「{raw}」不是非负数字")
        ok_value, total_value = numbers["citation_ok"], numbers["citation_total"]
        if (ok_value is None) != (total_value is None):
            errors.append(f"{where} 的 citation_ok 与 citation_total 应同时填写或同时留空")
        elif ok_value is not None and total_value is not None and ok_value > total_value:
            errors.append(f"{where} 的 citation_ok {ok_value:g} 大于 citation_total {total_value:g}")
    for mode, label in MODES:
        chosen = [row for row in rows if row.get("mode", "").strip().lower() == mode]
        if not chosen:
            errors.append(f"{label}（{mode}）没有任何记录")
            continue
        seen: dict[tuple[str, str], str] = {}
        for row in chosen:
            group = row.get("group", "").strip()
            turn = row.get("turn", "").strip()
            source = row.get("_file", "?")
            where = f"{label} 组 {group or '空'} 第 {turn or '空'} 轮（{source}）"
            if group not in OFFICIAL_GROUPS:
                errors.append(f"{label} 组号 {group or '空'} 不在 01–15 范围内（{source}）")
                continue
            if turn not in OFFICIAL_TURNS:
                errors.append(f"{where} 的轮次不是 1/2/3")
            key = (group, turn)
            if key in seen:
                errors.append(f"{where} 重复记录，首次出现在 {seen[key]}")
            else:
                seen[key] = source
            expect_value = row.get("expect", "").strip().lower()
            if expect_value == "list" and parse_ids(row.get("expected_ids")):
                if parse_flag(row.get("list_updated")) is None:
                    errors.append(f"{where} 为 list 轮次但 list_updated 未填 是/否")
        for group in OFFICIAL_GROUPS:
            missing = [turn for turn in OFFICIAL_TURNS if (group, turn) not in seen]
            if missing:
                errors.append(f"{label} 第 {group} 组缺第 {'、'.join(missing)} 轮")
    return errors


def summarize(rows: list[dict[str, str]], mode: str, official: bool = False) -> dict[str, object]:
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

        # 检索命中率：只看需要列出清单（检索）且有标准报道的轮次；必须本轮确实替换了清单（list_updated=是），
        # 且新清单前三条含任一标准 ID，旧清单里碰巧含标准 ID 不算命中。
        if expect == "list" and expected:
            hit_den += 1
            updated = parse_flag(row.get("list_updated")) == 1
            if updated and any(item in parse_ids(row.get("display_ids"))[:3] for item in expected):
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
                cite_num += max(0, min(ok, total))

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
    group_total = len(OFFICIAL_GROUPS) if official else len(groups)

    return {
        "rows": len(chosen),
        "groups": len(groups),
        "group_total": group_total,
        "hit3": (hit_num, hit_den),
        "ref": (ref_num, ref_den),
        "answer": (answer_num, answer_den),
        "full": (full_groups, group_total),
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


def render(rows: list[dict[str, str]], official: bool = False) -> str:
    summary = {mode: summarize(rows, mode, official=official) for mode, _ in MODES}
    header = (
        "**正式汇总**：已按单轮/多轮逐模式校验 01–15 组、每组第 1–3 轮；整组完成率按 15 组计算。"
        if official
        else "**调试统计**：未校验 01–15 组完整性，不能作为正式成绩；正式汇总请加 `--strict`。"
    )
    lines = [
        header,
        "",
        "| 指标 | 单轮 | 多轮 |",
        "|---|---:|---:|",
        f"| 记录行数 / 组数 | {summary['single']['rows']} / {summary['single']['groups']} | {summary['multi']['rows']} / {summary['multi']['groups']} |",
        f"| 检索命中率 Hit@3 | {percent(summary['single']['hit3'])} | {percent(summary['multi']['hit3'])} |",
        f"| 指代准确率 | {percent(summary['single']['ref'])} | {percent(summary['multi']['ref'])} |",
        f"| 回答正确率 | {percent(summary['single']['answer'])} | {percent(summary['multi']['answer'])} |",
        f"| 任务完成率（三轮全对组数/{'15 组' if official else '已记录组数'}） | {percent(summary['single']['full'])} | {percent(summary['multi']['full'])} |",
        f"| 引用准确率 | {percent(summary['single']['citation'])} | {percent(summary['multi']['citation'])} |",
        f"| 平均耗时（ms） | {average(summary['single']['elapsed'])} | {average(summary['multi']['elapsed'])} |",
        f"| 回退轮次 | {summary['single']['fallback']} | {summary['multi']['fallback']} |",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="统计 NewsChat 单轮/多轮对照实验记录")
    parser.add_argument("records", nargs="+", help="一份或多份 records CSV")
    parser.add_argument("--strict", action="store_true",
                        help="正式汇总：逐模式校验 01–15 组、每组 1/2/3 轮，缺行或重复时报错退出")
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

    errors = validate(rows)
    if errors:
        print(f"完整性问题（{len(errors)} 项）：", file=sys.stderr)
        for item in errors:
            print(f"- {item}", file=sys.stderr)
        if args.strict:
            print("正式汇总未生成：请先补齐或修正记录表，再重新运行 --strict。", file=sys.stderr)
            return 2
        print("当前只输出调试统计，不能作为正式成绩。", file=sys.stderr)

    table = render(rows, official=args.strict)
    print(table)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(table + "\n", encoding="utf-8")
        print(f"\n已写入: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
