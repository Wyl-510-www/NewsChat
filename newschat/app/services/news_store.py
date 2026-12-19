"""实现课程版 SQLite 存储、采集日志和快照；沿用上游 News 的基础字段及 URL 唯一规则。"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from app.services.rss_collector import FetchResult
from app.utils.news_data import clean_html_tags, normalize_url, utc_now, valid_utc, write_json

FIELDS = ("id", "title", "source", "url", "summary", "content", "publish_date", "crawled_at", "content_status")
SCHEMA = Path(__file__).with_name("data_schema.sql")


class SnapshotError(ValueError):
    """表示快照格式或编号冲突；调用者不得通过重新编号绕过冲突。"""


def validate_snapshot(payload: Any) -> dict[str, Any]:
    """输入快照对象，完整验证版本、字段、时间、唯一 ID/URL 及顺序后返回对象。"""
    if not isinstance(payload, dict) or type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        raise SnapshotError("不支持的快照格式版本")
    if not isinstance(payload.get("snapshot_version"), str) or not payload["snapshot_version"].strip():
        raise SnapshotError("快照缺少版本号")
    if not valid_utc(payload.get("exported_at")):
        raise SnapshotError("快照生成时间格式无效")
    rows, order = payload.get("news"), payload.get("ordered_ids")
    if not isinstance(rows, list) or not isinstance(order, list) or not isinstance(payload.get("sources"), list):
        raise SnapshotError("news、ordered_ids 和 sources 必须是列表")
    if type(payload.get("count")) is not int or payload["count"] != len(rows):
        raise SnapshotError("快照条数不匹配")
    ids: set[int] = set()
    urls: set[str] = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != set(FIELDS):
            raise SnapshotError("新闻字段与快照格式不一致")
        if type(row["id"]) is not int or not 0 < row["id"] <= 9223372036854775806 or row["id"] in ids:
            raise SnapshotError("新闻 ID 必须是唯一的正整数")
        for field in ("title", "source", "url", "summary", "content", "content_status"):
            if not isinstance(row[field], str):
                raise SnapshotError(f"字段 {field} 必须为文本")
        if not row["title"].strip() or not row["source"].strip():
            raise SnapshotError("标题与来源不能为空")
        if any(clean_html_tags(row[field]) != row[field] for field in ("title", "summary", "content")):
            raise SnapshotError("新闻文本没有完成 HTML/空白清洗")
        try:
            normalized = normalize_url(row["url"])
        except ValueError as exc:
            raise SnapshotError(str(exc)) from exc
        if normalized != row["url"] or normalized in urls:
            raise SnapshotError("新闻 URL 必须规范化且唯一")
        if not valid_utc(row["crawled_at"]) or (row["publish_date"] is not None and not valid_utc(row["publish_date"])):
            raise SnapshotError("新闻时间格式无效")
        expected = "body_available" if row["content"] else "summary_only" if row["summary"] else "title_only"
        if row["content_status"] != expected:
            raise SnapshotError("内容状态与摘要/正文不一致")
        ids.add(row["id"])
        urls.add(row["url"])
    if any(type(value) is not int for value in order) or len(order) != len(ids) or set(order) != ids:
        raise SnapshotError("ordered_ids 必须无重复地覆盖所有新闻 ID")
    return payload


class NewsStore:
    """输入独立数据库文件路径，通过短连接及每源事务提供可重复使用的数据服务。"""

    def __init__(self, path: Path) -> None:
        """输入路径并初始化；不加载上游 ORM、模型密钥或定时任务。"""
        self.path = path.resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA.read_text(encoding="utf-8"))

    def connect(self) -> sqlite3.Connection:
        """返回带行字典、忙等待与外键约束的连接；调用方负责关闭。"""
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def list_records(self, *, source: str | None = None, keyword: str | None = None,
                     start: str | None = None, end: str | None = None,
                     ids: list[int] | None = None) -> list[dict[str, Any]]:
        """输入可选来源、关键词、UTC 时间和 ID，返回稳定排序；显式 ID 列表保持输入顺序。"""
        clauses: list[str] = []
        values: list[Any] = []
        if source:
            clauses.append("source = ?")
            values.append(source)
        if keyword:
            clauses.append("(instr(title, ?) > 0 OR instr(summary, ?) > 0 OR instr(content, ?) > 0)")
            values.extend([keyword] * 3)
        for value, operator in ((start, ">="), (end, "<=")):
            if value is not None:
                if not valid_utc(value):
                    raise ValueError("时间筛选必须为固定格式 UTC")
                clauses.append(f"publish_date {operator} ?")
                values.append(value)
        if ids is not None:
            if not ids:
                return []
            if any(type(value) is not int or value <= 0 for value in ids):
                raise ValueError("查询 ID 必须是正整数")
            clauses.append("id IN (" + ",".join("?" for _ in ids) + ")")
            values.extend(ids)
        query = "SELECT " + ",".join(FIELDS) + " FROM news"
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY publish_date DESC, id DESC"
        from contextlib import closing
        with closing(self.connect()) as db:
            rows = [dict(row) for row in db.execute(query, values)]
        if ids is not None:
            by_id = {row["id"]: row for row in rows}
            return [by_id[value] for value in dict.fromkeys(ids) if value in by_id]
        return rows

    def get_record(self, news_id: int) -> dict[str, Any] | None:
        """输入新闻 ID，返回完整新闻或空值，不使用列表序号替代 ID。"""
        rows = self.list_records(ids=[news_id])
        return rows[0] if rows else None

    def fill_content(self, news_id: int, content: str) -> bool:
        """输入经原文核查的正文，仅补全空正文并保留 ID/URL/原采集时间；不覆盖已有正文。"""
        cleaned = clean_html_tags(content)
        if not cleaned:
            return False
        with closing(self.connect()) as db:
            cursor = db.execute("UPDATE news SET content=?,content_status='body_available' WHERE id=? AND content=''",
                                (cleaned, news_id))
            db.commit()
            return cursor.rowcount > 0

    def save_batch(self, batch_id: str, result: FetchResult) -> dict[str, Any]:
        """输入批次和单源结果，原子保存有效新闻与日志；单源失败不回滚其他来源。"""
        from contextlib import closing
        with closing(self.connect()) as db:
            inserted = duplicates = 0
            rejected = result.rejected_count
            errors = result.errors.copy()
            try:
                db.execute("BEGIN IMMEDIATE")
                for row in result.rows:
                    cursor = db.execute(
                        "INSERT INTO news (title,source,url,summary,content,publish_date,crawled_at,content_status) "
                        "VALUES (:title,:source,:url,:summary,:content,:publish_date,:crawled_at,:content_status) "
                        "ON CONFLICT(url) DO NOTHING", row)
                    if cursor.rowcount:
                        inserted += 1
                    else:
                        duplicates += 1
                status = "failed" if result.failed else "partial" if errors or rejected else "success"
                self._insert_log(db, batch_id, result, status, inserted, duplicates, rejected, errors)
                db.commit()
            except sqlite3.Error as exc:
                db.rollback()
                inserted = duplicates = 0
                rejected = result.received_count
                status = "failed"
                errors.append(f"数据库事务失败: {type(exc).__name__}: {exc}")
                self._insert_log(db, batch_id, result, status, 0, 0, rejected, errors)
                db.commit()
        return {"source_key": result.source.key, "source": result.source.name, "role": result.source.role,
                "feed_url": result.source.address, "ok": status != "failed", "status": status,
                "received": result.received_count, "added": inserted, "duplicates": duplicates,
                "rejected": rejected, "http_status": result.http_status,
                "started_at": result.started_at, "finished_at": result.finished_at,
                "reason": "; ".join(errors) or None}

    @staticmethod
    def _insert_log(db: sqlite3.Connection, batch_id: str, result: FetchResult, status: str,
                    inserted: int, duplicates: int, rejected: int, errors: list[str]) -> None:
        """输入事务连接和单源统计，写入日志；计数一致性由 SQL 约束二次核查。"""
        db.execute("INSERT INTO collection_logs (batch_id,source_key,source,feed_url,started_at,finished_at,"
                   "status,http_status,received_count,inserted_count,duplicate_count,rejected_count,error_message) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (batch_id, result.source.key, result.source.name, result.source.address,
                    result.started_at, result.finished_at, status, result.http_status,
                    result.received_count, inserted, duplicates, rejected,
                    "; ".join(errors) if errors else ("未取得有效条目" if status == "failed" else None)))

    def logs(self, limit: int = 100) -> list[dict[str, Any]]:
        """输入条数上限，返回最近各源日志供核查和统计；不暴露密钥。"""
        from contextlib import closing
        with closing(self.connect()) as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM collection_logs ORDER BY finished_at DESC,id DESC LIMIT ?", (limit,))]

    def last_success(self) -> str | None:
        """无输入；返回最近实际取得可用新闻的时间，失败和快照导入不产生成功时间。"""
        from contextlib import closing
        with closing(self.connect()) as db:
            row = db.execute("SELECT max(finished_at) FROM collection_logs WHERE status IN ('success','partial') "
                             "AND inserted_count + duplicate_count > 0").fetchone()
        return row[0]

    def import_snapshot(self, path: Path) -> dict[str, Any]:
        """输入快照路径，验证后保留原 ID 原子导入；任何冲突回滚，完全相同则跳过。"""
        payload = validate_snapshot(json.loads(path.read_text(encoding="utf-8-sig")))
        from contextlib import closing
        added = 0
        with closing(self.connect()) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                for row in payload["news"]:
                    existing = db.execute("SELECT " + ",".join(FIELDS) + " FROM news WHERE id=? OR url=?",
                                          (row["id"], row["url"])).fetchall()
                    if existing:
                        if len(existing) != 1 or dict(existing[0]) != row:
                            raise SnapshotError(f"ID/URL/内容冲突: ID {row['id']}，请使用独立演示库")
                        continue
                    db.execute("INSERT INTO news (" + ",".join(FIELDS) + ") VALUES (" +
                               ",".join("?" for _ in FIELDS) + ")", [row[field] for field in FIELDS])
                    added += 1
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"mode": "snapshot", "added": added, "duplicates": payload["count"] - added,
                "snapshot_version": payload["snapshot_version"], "ordered_ids": payload["ordered_ids"]}

    def export_snapshot(self, path: Path, version: str, sources: list[dict[str, Any]],
                        ordered_ids: list[int] | None = None) -> dict[str, Any]:
        """输入输出路径、版本及来源元数据；新闻和展示顺序来自同一次一致读取。"""
        rows = self.list_records()
        actual_ids = [row["id"] for row in rows]
        order = actual_ids if ordered_ids is None else ordered_ids
        payload = {"schema_version": 1, "snapshot_version": version, "exported_at": utc_now(),
                   "sources": sources, "count": len(rows), "ordered_ids": order, "news": rows}
        validate_snapshot(payload)
        write_json(path, payload)
        return payload
