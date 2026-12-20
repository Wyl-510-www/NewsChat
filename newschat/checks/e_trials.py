# E 的 05 至 08 组离线联调。进入 newschat 后执行 python -m checks.e_trials。
import csv
import os
import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.contracts import ChatRequest
from app.services import data_service
from checks.test_e_retrieval import ROWS
from lite_main import app

# 标准答案在执行前指定，单轮和多轮按同一对话目标评分。无匹配和澄清分开记录。
CASES = {
    "05": [
        ("列出三条新闻", [83, 41, 72]),
        ("第二条说了什么", [41]),
        ("它和第一条有什么不同", [41, 83]),
    ],
    "06": [
        ("列出三条新闻", [83, 41, 72]),
        ("第三篇", [72]),
        ("不是第三条，是第二条", [41]),
    ],
    "07": [("公交新闻", [83, 41, 64]), ("只看湖畔周刊", [41]), ("改看新华社", [64])],
    "08": [
        ("2026-03-02的公交新闻", [41]),
        ("全部来源", [41]),
        ("换个话题，图书馆", [72]),
    ],
}


# 为每组单独开会话。B 分支开启 single_turn，起步版用不传会话编号模拟相同隔离。
def run(client: TestClient, single: bool) -> list[dict]:
    records = []
    for group, turns in CASES.items():
        cid = None
        for turn, (message, expected) in enumerate(turns, 1):
            body = {"message": message, "conversation_id": None if single else cid}
            if "single_turn" in ChatRequest.model_fields:
                body["single_turn"] = single
            start = time.perf_counter()
            response = client.post("/api/chat", json=body)
            elapsed = (time.perf_counter() - start) * 1000
            response.raise_for_status()
            result = response.json()
            cid = result["conversation_id"]
            ids = [r["id"] for r in result["references"]]
            ok = set(ids) == set(expected)
            reason = (
                "" if ok else ("未提供旧清单或筛选条件" if single else "需复核检索")
            )
            records.append(
                {
                    "组号": group,
                    "轮次": turn,
                    "实验": "单轮" if single else "多轮",
                    "原话": message,
                    "预期ID集合": expected,
                    "实际引用顺序": ids,
                    "当前清单": result["display_ids"],
                    "模式": result["mode"],
                    "回答": result["answer"],
                    "引用": " ".join(r["url"] for r in result["references"]),
                    "耗时毫秒": round(elapsed, 2),
                    "回退原因": result.get("fallback_reason") or "",
                    "ID集合相符": ok,
                    "错误原因": reason,
                }
            )
    return records


# 固定语料与本地回答，输出逐轮明细，不能用作正式模型评测。
def main() -> None:
    with (
        patch.dict(os.environ, DEEPSEEK_API_KEY="", NEWSCHAT_DATA_MODE="mock"),
        patch.object(data_service, "list_news", return_value=ROWS),
        TestClient(app) as client,
    ):
        records = run(client, True) + run(client, False)
    output = Path("e_trials.csv")
    with output.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    for mode in ("单轮", "多轮"):
        scores = [r["ID集合相符"] for r in records if r["实验"] == mode]
        print(f"{mode}引用集合相符 {sum(scores)}/{len(scores)}")


if __name__ == "__main__":
    main()
