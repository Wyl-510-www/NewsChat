"""离线验收交付快照及 24 轮自拟联调；不代替 D 冻结后发放的正式评测。"""
from __future__ import annotations

import csv
import json
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.services.news_store import NewsStore
from app.utils.news_data import utc_now, write_json
from c_prepare import write_csv


def main() -> None:
    """读取随包快照，在临时数据库复现导入、断网查询与原 HTTP 多轮引用流程。"""
    root = Path(__file__).resolve().parent
    snapshot = root / "data" / "snapshot.json"
    payload = json.loads(snapshot.read_text(encoding="utf-8"))
    output = root / "c_materials"
    with tempfile.TemporaryDirectory() as temporary:
        store = NewsStore(Path(temporary) / "restored.db")
        first, second = store.import_snapshot(snapshot), store.import_snapshot(snapshot)
        assert first["added"] == payload["count"] and second["added"] == 0
        assert store.list_records(ids=payload["ordered_ids"]) == [
            {row["id"]: row for row in payload["news"]}[value] for value in payload["ordered_ids"]]
        from lite_main import app, sessions
        records = []
        order = payload["ordered_ids"][:3]
        cases = [
            [("列出三条新闻", order), ("第二条说了什么", [order[1]]), ("它和第一条有什么不同", [order[1], order[0]])],
            [("列出新闻", order), ("第一条说了什么", [order[0]]), ("第三条说了什么", [order[2]])],
            [("列出新闻", order), ("第三条说了什么", [order[2]]), ("它和第二条有什么不同", [order[2], order[1]])],
            [("列出新闻", order), ("第四条说了什么", []), ("第二条说了什么", [order[1]])],
        ]
        env = {"NEWSCHAT_DATA_MODE": "snapshot", "NEWSCHAT_DB_PATH": str(store.path),
               "NEWSCHAT_SNAPSHOT_PATH": str(snapshot), "DEEPSEEK_API_KEY": ""}
        # 网络采集一旦被意外触发就报错，证明快照路径不依赖 RSS 网络。
        with patch.dict(os.environ, env), patch("app.services.rss_collector.RSSCollector.fetch_all", side_effect=AssertionError("离线验收禁止网络")), TestClient(app) as client:
            assert client.get("/api/news").status_code == 200
            assert [row["id"] for row in client.get("/api/news").json()["items"]][:3] == order
            blocked = client.post("/api/collect").json()
            assert blocked["mode"] == "failed" and "固定快照" in blocked["reason"]
            for mode in ("single", "multi"):
                for group, questions in enumerate(cases, 1):
                    sessions.clear()
                    cid = None
                    for turn, (question, expected) in enumerate(questions, 1):
                        started = time.perf_counter()
                        response = client.post("/api/chat", json={"message": question,
                            "conversation_id": cid if mode == "multi" else None})
                        response.raise_for_status()
                        body = response.json()
                        cid = body["conversation_id"]
                        actual = [row["id"] for row in body["references"]]
                        records.append({"dataset": "自拟联调，非正式评测", "group": f"C-debug-{group:02}",
                            "mode": mode, "turn": turn, "question": question,
                            "intended_ids": ";".join(map(str, expected)), "ref_ids": ";".join(map(str, actual)),
                            "ref_links": ";".join(row["url"] for row in body["references"]),
                            "display_ids": ";".join(map(str, body["display_ids"])),
                            "actual_mode": body["mode"], "answer": body["answer"],
                            "ids_match_intent": actual == expected,
                            "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                            "snapshot_version": payload["snapshot_version"]})
            # 双窗口的重置隔离由现有共同检查覆盖，本脚本只针对实际交付数据。
        write_csv(output / "smoke_24.csv", list(records[0]), records)
        multi = [row for row in records if row["mode"] == "multi"]
        assert len(records) == 24 and all(row["ids_match_intent"] for row in multi)
        result = {"checked_at": utc_now(), "snapshot_version": payload["snapshot_version"],
                  "first_import_added": first["added"], "second_import_added": second["added"],
                  "ids_and_order_preserved": True, "offline_news_and_chat": True,
                  "demo_ids": order, "self_authored_smoke_rows": len(records),
                  "multi_smoke_ids_correct": sum(row["ids_match_intent"] for row in multi),
                  "multi_smoke_rows": len(multi), "formal_evaluation": "待 D 发正式题集，未执行"}
        write_json(output / "acceptance.json", result)
        # 只准备正式记录空表，不填问题、答案或成绩，避免将联调结果冒充正式评测。
        fields = next(csv.reader((root / "eval" / "records_template.csv").open(encoding="utf-8-sig")))
        pending = [{"group": f"{group:02}", "owner": "C", "mode": mode, "turn": turn,
                    "note": "未执行：等待 D 冻结后发放的正式题集及模型配置"}
                   for mode in ("single", "multi") for group in range(1, 5) for turn in range(1, 4)]
        write_csv(output / "official_C_pending.csv", fields, pending)
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
