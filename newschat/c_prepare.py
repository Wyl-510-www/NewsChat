"""根据真实数据库生成 C 交接材料：版本快照、三条样本、分源统计和原文核查表。"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
from collections import Counter
from pathlib import Path
from typing import Any

from app.services.data_service import configured_service
from app.utils.news_data import write_json


def write_csv(path: Path, fields: list[str], rows: list[dict[str, Any]]) -> None:
    """输入路径、表头和行列表，写带 BOM 的 UTF-8 CSV，便于 Windows Excel 打开。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    """输入版本号和三条演示 ID；从真实库导出，任何 ID 不存在即停止。"""
    parser = argparse.ArgumentParser(description="生成 C 的真实数据交接材料")
    parser.add_argument("--version", required=True)
    parser.add_argument("--demo-ids", type=int, nargs=3, required=True)
    args = parser.parse_args()
    service = configured_service()
    if service.mode != "live":
        parser.error("请在 live 模式完成核查后导出材料")
    samples = service.store.list_records(ids=args.demo_ids)
    if len(samples) != 3 or len({row["source"] for row in samples}) < 2:
        parser.error("需要三条存在且至少覆盖两个渠道的新闻")
    directory = Path(__file__).resolve().parent
    output = directory / "c_materials"
    output.mkdir(exist_ok=True)
    payload = asyncio.run(service.export_snapshot(directory / "data" / "snapshot.json", args.version))
    payload["ordered_ids"] = args.demo_ids + [value for value in payload["ordered_ids"] if value not in args.demo_ids]
    write_json(directory / "data" / "snapshot.json", payload)
    demo = {**payload, "snapshot_version": args.version + "-demo", "count": 3,
            "ordered_ids": args.demo_ids, "news": samples}
    write_json(directory / "data" / "demo_snapshot.json", demo)
    write_json(output / "three_samples.json", samples)
    logs = service.store.logs(1000)
    write_json(output / "collection_history.json", list(reversed(logs)))
    rows = service.store.list_records()
    stats = []
    for source in payload["sources"]:
        matching = [row for row in rows if row["source"] == source["name"]]
        latest = next((row for row in logs if row["source_key"] == source["key"]), {})
        stats.append({"source": source["name"], "role": source["role"], "count": len(matching),
                      "body_available": sum(row["content_status"] == "body_available" for row in matching),
                      "title_only": sum(row["content_status"] == "title_only" for row in matching),
                      "missing_publish_time": sum(row["publish_date"] is None for row in matching),
                      "last_status": latest.get("status"), "last_collected_at": latest.get("finished_at"),
                      "last_error": latest.get("error_message"), "feed_url": source["address"]})
    write_csv(output / "source_statistics.csv", list(stats[0]), stats)
    audit = []
    for name in ("article_audit.json", "article_audit_extra.json"):
        path = output / name
        if path.exists():
            audit.extend(json.loads(path.read_text(encoding="utf-8")))
    audit_fields = ["id", "source", "title", "url", "crawled_at", "feed_published_at", "checked_at",
                    "checked_url", "http_status", "page_title", "page_publisher", "channel_domain_matches",
                    "title_matches", "page_published_raw", "page_published_at", "time_matches",
                    "time_difference_seconds", "ok", "content_filled", "reason", "time_note"]
    write_csv(output / "data_audit.csv", audit_fields, audit)
    manifest = {"snapshot_version": payload["snapshot_version"], "exported_at": payload["exported_at"],
                "count": len(rows), "source_counts": dict(Counter(row["source"] for row in rows)),
                "content_status_counts": dict(Counter(row["content_status"] for row in rows)),
                "missing_publish_time": sum(row["publish_date"] is None for row in rows),
                "demo_ids": args.demo_ids, "audit_attempts": len(audit),
                "audit_matched_title_domain_time": sum(row["ok"] and row.get("time_matches") is True for row in audit),
                "official_evaluation": "pending_D_frozen_questions",
                "slide_merge": "pending_B_D_E_slides"}
    write_json(output / "manifest.json", manifest)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
