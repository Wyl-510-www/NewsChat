# C → B / E / D / A 交接

## 已实现的代码

- `app/services/data_service.py`：保留无参 collect/list_news，新增可选筛选和 get_news。
- `app/services/collection_scheduler.py`、`app/utils/collection_runtime.py`：30 分钟后台采集、完成时间恢复与跨进程互斥。
- `lite_main.py`：按用户追加要求接入 FastAPI lifespan，live 启动调度，snapshot/mock 不启动。
- `app/services/rss_collector.py`：RSS/Atom、来源异常隔离与真实采集。
- `app/services/news_store.py` / `data_schema.sql`：新闻、每源采集日志、按 ID 查询和事务快照。
- `app/services/article_service.py`：原文抽查和显式正文补全。
- `app/utils/news_data.py`：HTML、URL、日期和原子快照写入。
- `c_data.py`、`c_prepare.py`、`c_acceptance.py`：操作工具、交付材料、离线验收。
- `c_checks/`：独立检查，未改 D 管理的 checks。

## 请 B 接入公共文件

公共 contracts、模型和依赖仍由 B 维护，本次没有修改。用户追加要求实现定时采集，因此已修改入口的 lifespan；B 合并时保留自己已有的其他入口改动。

1. 将 `requirements-c.txt` 的三项新增依赖并入公共依赖清单；标准库 sqlite3 不需额外下载数据库，也不依赖 aiosqlite。
2. 目前 API 声明返回基础 `News`，FastAPI 会过滤子类新增字段。因此数据库和数据函数已有完整正文，但网页 `/api/news` 仍只返回基础字段。请在公共 `News` 中添加可选的 `content: str = ''`、`crawled_at: str | None = None`、`content_status: str | None = None`，再由 D 按需显示。
3. `GET /api/news` 如需关键词、来源、时间和 ID 筛选，请把路由参数传给 `list_news`；详情可调用 `await get_news(news_id)`，不存在时返回 404。函数已可用，C 未越权新增共享路由。
4. 入口现已统一接入每 30 分钟自动采集，不要重复注册第二个循环。完成时间持久化，手动/自动共用互斥；评测/演示设置 snapshot，后台不创建采集任务。不要启动上游重型 pipeline。
5. C 已按 source 输出错误与 last_success，现有页面可识别 real/partial/failed；快照冻结时明确失败原因，不更新时间。

## E 核查

默认演示清单为 `[2,39,3]`，第二条为 ID 39；追问“它和第一条”应取 39 和 2。数据库 ID 与显示序号分离。全文和摘要有空值/空串情况，请根据 content_status 处理；无正文不等于可以用标题编造内容。

快照有 141 条，三条演示子快照独立保存。`source` 为统一渠道名：人民网、新华社、Readhub。来源名与原作者并不完全等价：原文抽查中有人民网转载新华社稿件，展示比较时说明。

## D / C 的正式评测

19 项原共同检查需设置 mock；C 的独立检查和新增调度检查均不依赖外网。24 行自拟联调记录不算正式测试。正式 C 01-04 组（单轮/多轮各 12 轮）需要 D 冻结题集及 B/E 最终版本。空表 `c_materials/official_C_pending.csv` 标明未执行，不可放入正式汇总冒充结果。

## 给 A 的材料

`c_materials/C_第1-2页.pptx` 是 C 自己负责的两页，含讲解备注、实际来源数和流程。B 第 4 页、E 第 3 页、D 第 5/6 页尚未提供；收到后再按 1-6 页合并，保留各自数字与正式测试口径。本次未生成假定的其他成员成果。

## 验收状态

详见 `c_materials/manifest.json`、`acceptance.json`、`data_audit.csv` 和 `collection_history.json`。当前已完成真实采集、SQLite、快照、独立测试和自拟联调；正式题集评测、B 公共接口扩展和全组 PPT 合并为协作交接事项。
