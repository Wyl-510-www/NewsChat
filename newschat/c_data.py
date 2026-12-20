"""C 命令行：采集、查询、快照、日志及数据库一致备份，不加载上游应用。"""
from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from app.services.data_service import configured_service
from app.services.article_service import audit_articles
from app.utils.news_data import write_json


def main() -> None:
    """输入命令行参数，执行数据操作并输出 JSON；错误以非零退出，便于复现。"""
    parser = argparse.ArgumentParser(description="NewsChat C 数据工具")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("collect")
    query = sub.add_parser("list")
    query.add_argument("--source")
    query.add_argument("--keyword")
    query.add_argument("--start")
    query.add_argument("--end")
    query.add_argument("--ids", type=int, nargs="+")
    detail = sub.add_parser("get")
    detail.add_argument("id", type=int)
    export = sub.add_parser("export")
    export.add_argument("path", type=Path)
    export.add_argument("--version", required=True)
    restore = sub.add_parser("import")
    restore.add_argument("path", type=Path)
    sub.add_parser("logs")
    audit = sub.add_parser("audit")
    audit.add_argument("--ids", type=int, nargs="+", required=True)
    audit.add_argument("--out", type=Path, required=True)
    audit.add_argument("--fill-content", action="store_true")
    backup = sub.add_parser("backup")
    backup.add_argument("path", type=Path)
    args = parser.parse_args()
    try:
        # 显式导入应以用户指定的快照为准，不能先向空库自动塞入另一个默认版本。
        service = configured_service(bootstrap_snapshot=args.command != "import")
        output: Any
        if args.command == "collect":
            output = asyncio.run(service.collect())
        elif args.command == "list":
            output = [row.model_dump() for row in asyncio.run(service.list_news(
                source=args.source, keyword=args.keyword, start=args.start, end=args.end, ids=args.ids))]
        elif args.command == "get":
            row = asyncio.run(service.get_news(args.id))
            output = row.model_dump() if row else None
        elif args.command == "export":
            payload = asyncio.run(service.export_snapshot(args.path, args.version))
            output = {"path": str(args.path.resolve()), "count": payload["count"],
                      "version": payload["snapshot_version"]}
        elif args.command == "import":
            if service.mode == "snapshot":
                raise ValueError("固定快照模式禁止导入其他版本；请使用独立 live 数据库")
            output = service.store.import_snapshot(args.path)
        elif args.command == "audit":
            if args.fill_content and service.mode == "snapshot":
                raise ValueError("固定快照模式不能补正文；请在 live 库补全后重新导出版本")
            rows = service.store.list_records(ids=args.ids)
            if len(rows) != len(set(args.ids)):
                raise ValueError("抽查 ID 中包含不存在的新闻")
            reports = asyncio.run(audit_articles(rows))
            for report in reports:
                report["content_filled"] = False
                if args.fill_content and report["ok"] and report.get("content"):
                    report["content_filled"] = service.store.fill_content(report["id"], report["content"])
                report["extracted_content_length"] = len(report.pop("content", ""))
            write_json(args.out, reports)
            output = {"path": str(args.out.resolve()), "checked": len(reports),
                      "matched_title_and_domain": sum(row["ok"] for row in reports),
                      "time_compared": sum(row.get("time_matches") is not None for row in reports),
                      "filled": sum(row["content_filled"] for row in reports)}
        elif args.command == "backup":
            if args.path.resolve() == service.store.path:
                raise ValueError("备份目标不能是运行中的数据库")
            if args.path.exists():
                raise ValueError("备份目标已存在；请换用新文件名")
            args.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(service.store.connect()) as src, closing(sqlite3.connect(args.path)) as dst:
                src.backup(dst)
            output = {"path": str(args.path.resolve()), "backup": "ok"}
        else:
            output = service.store.logs()
        print(json.dumps(output, ensure_ascii=False, indent=2))
        if args.command == "collect" and output["mode"] == "failed":
            raise SystemExit(2)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(2, f"数据操作失败: {exc}\n")


if __name__ == "__main__":
    main()
