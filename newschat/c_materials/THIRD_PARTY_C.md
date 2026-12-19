# C 模块上游来源和修改范围

原项目：[TrendSonar](https://github.com/aicezam/trendsonar)，作者 ACE，MIT License，版权声明见仓库根目录 `LICENSE`。

主要参考小组仓库已有上游副本，并对照参考副本提交 `5caf3a32c6dfdd68f6023059e0edbef58fa5bc11`：

- `app/services/crawler_service.py`：新闻源 JSON、aiohttp 并发、RSS/Atom 标签读取、URL 去重与轻量正文选择器。
- `app/utils/tools.py:clean_html_tags`：HTML、Markdown、实体与空白清洗。
- `app/models/news.py`：新闻基础字段及整数主键、URL 唯一。
- `app/core/database.py`：独立 SQLite、事务及 WAL 思路。

课程版调整：去掉 AI 解析、向量过滤、事件聚类、报告与原定时任务依赖；未知发布时间为 NULL；来源摘要与正文分开；使用 Python 标准库 sqlite3 并放入 asyncio.to_thread；增加每源采集历史、快照原 ID 导入与冲突回滚、固定顺序和原文抽查工具。

新闻内容来自配置中列出的第三方 RSS 聚合服务及各媒体原文，权利归原发布者；快照用于本小组课程演示，不表示原创新闻。`source` 表示分发渠道，`article_audit*.json` 的 `page_publisher` 记录原文署名信息；人民网转载新华社稿件不等于独立采访或不同观点。
