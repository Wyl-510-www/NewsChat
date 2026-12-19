-- NewsChat C 模块数据库设计；适用于独立的课程数据库，不是上游数据库迁移脚本。
-- 时间由应用写入 UTC ISO 8601 文本，例如 2026-12-19T08:30:00.000000Z。
-- 调用方需在事务外执行此脚本；初始化失败时应回滚。
PRAGMA foreign_keys = ON;

BEGIN;

-- 新闻表：保留来源独立报道，以规范化后的 URL 作为唯一标识。
CREATE TABLE IF NOT EXISTS news (
    id INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    title TEXT NOT NULL CHECK (length(trim(title)) > 0),
    source TEXT NOT NULL CHECK (length(trim(source)) > 0),
    url TEXT NOT NULL UNIQUE CHECK (length(trim(url)) > 0),
    summary TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    publish_date TEXT,
    crawled_at TEXT NOT NULL CHECK (length(trim(crawled_at)) > 0),
    content_status TEXT NOT NULL DEFAULT 'title_only'
        CHECK (content_status IN ('title_only', 'summary_only', 'body_available')),
    CHECK (
        (content_status = 'title_only' AND length(trim(summary)) = 0 AND length(trim(content)) = 0)
        OR (content_status = 'summary_only' AND length(trim(summary)) > 0 AND length(trim(content)) = 0)
        OR (content_status = 'body_available' AND length(trim(content)) > 0)
    )
);

-- 来源筛选、时间筛选；ID 作为时间相同时的稳定排序依据。
CREATE INDEX IF NOT EXISTS ix_news_source_publish_date_id
    ON news (source, publish_date DESC, id DESC);
CREATE INDEX IF NOT EXISTS ix_news_publish_date_id
    ON news (publish_date DESC, id DESC);

-- 采集日志表：一轮中每个渠道一条；失败记录也必须保存。
-- received_count 为解析出的原始条目数，不是 HTTP 请求数。
-- 每条原始条目只能计入 inserted/duplicate/rejected 中的一项。
CREATE TABLE IF NOT EXISTS collection_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT CHECK (id > 0),
    batch_id TEXT NOT NULL CHECK (length(trim(batch_id)) > 0),
    source_key TEXT NOT NULL CHECK (length(trim(source_key)) > 0),
    source TEXT NOT NULL CHECK (length(trim(source)) > 0),
    feed_url TEXT NOT NULL CHECK (length(trim(feed_url)) > 0),
    started_at TEXT NOT NULL CHECK (length(trim(started_at)) > 0),
    finished_at TEXT NOT NULL CHECK (length(trim(finished_at)) > 0),
    status TEXT NOT NULL CHECK (status IN ('success', 'partial', 'failed')),
    http_status INTEGER CHECK (http_status IS NULL OR http_status BETWEEN 100 AND 599),
    received_count INTEGER NOT NULL DEFAULT 0 CHECK (received_count >= 0),
    inserted_count INTEGER NOT NULL DEFAULT 0 CHECK (inserted_count >= 0),
    duplicate_count INTEGER NOT NULL DEFAULT 0 CHECK (duplicate_count >= 0),
    rejected_count INTEGER NOT NULL DEFAULT 0 CHECK (rejected_count >= 0),
    error_message TEXT,
    UNIQUE (batch_id, source_key),
    CHECK (received_count = inserted_count + duplicate_count + rejected_count),
    CHECK (status = 'success' OR length(trim(coalesce(error_message, ''))) > 0),
    CHECK (status <> 'success' OR error_message IS NULL)
);

CREATE INDEX IF NOT EXISTS ix_collection_logs_source_finished
    ON collection_logs (source_key, finished_at DESC, id DESC);

COMMIT;
