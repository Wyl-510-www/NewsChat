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
2. 提交前已同步 B 的公共 News；C 已映射 `content` 和 `collected_at`，API 可返回正文和采集时间。内部 `content_status/crawled_at` 不在 B 的公开类型里，若需前端展示状态，再由 B 统一扩展。C 未修改公共 contracts。
3. 提交前已保留 B 的 `GET /api/news?keyword=...&source=...&date=...&id=...` 筛选；按 ID 详情沿用 B 的 `?id=39` 列表结构，不要求另建 REST 路由。C 的 `await get_news(news_id)` 仍可供内部使用。
4. 入口现已统一接入每 30 分钟自动采集，不要重复注册第二个循环。完成时间持久化，手动/自动共用互斥；评测/演示设置 snapshot，后台不创建采集任务。不要启动上游重型 pipeline。
5. C 函数按 source 输出错误与 last_success，现有页面可识别 real/partial/failed；快照冻结时明确失败原因，不更新时间。B 的 Collection 当前会过滤 last_success 等额外字段，如需跨页面恢复服务端最近成功时间，请由 B 增加可选字段。

## E 核查

默认演示清单为 `[2,39,3]`，第二条为 ID 39；追问“它和第一条”应取 39 和 2。数据库 ID 与显示序号分离。全文和摘要有空值/空串情况，请根据 content_status 处理；无正文不等于可以用标题编造内容。

快照有 141 条，三条演示子快照独立保存。`source` 为统一渠道名：人民网、新华社、Readhub。来源名与原作者并不完全等价：原文抽查中有人民网转载新华社稿件，展示比较时说明。

## D / C 的正式评测

19 项原共同检查需设置 mock；C 的独立检查和新增调度检查均不依赖外网。24 行自拟联调记录不算正式测试。正式 C 01-04 组（单轮/多轮各 12 轮）需要 D 冻结题集及 B/E 最终版本。空表 `c_materials/official_C_pending.csv` 标明未执行，不可放入正式汇总冒充结果。

## 给 A 的材料

`c_materials/C_第1-2页.pptx` 是 C 自己负责的两页，含讲解备注、实际来源数和流程。B 第 4 页、E 第 3 页、D 第 5/6 页尚未提供；收到后再按 1-6 页合并，保留各自数字与正式测试口径。本次未生成假定的其他成员成果。

## 验收状态

详见 `c_materials/manifest.json`、`acceptance.json`、`data_audit.csv` 和 `collection_history.json`。当前已完成真实采集、SQLite、快照、独立测试和自拟联调，并同步 B 的公共后端接口；正式题集评测、可选元数据扩展和全组 PPT 合并仍为协作交接事项。提交前复测见 `c_materials/提交前联调复测.md`。
