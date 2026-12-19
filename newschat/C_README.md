# C 数据模块：运行、验收与交接

实际代码在小组仓库的 `newschat/`，提交分支为 `feat/c-data`。初始基于 main 的 `643f532`，提交前已同步包含 B 后端更新的 `abc79f7`，保留 B 的接口和模型逻辑，并接入 C 的调度生命周期。提交状态以 GitHub 分支与 PR 为准。旧目录 `output/newschat-c/` 只保留前期设计，不是运行目录。

## 安装与启动

建议 Python 3.11/3.12；从 `newschat/` 操作。依赖仍由 B 统一维护，因此 C 的新增依赖放在独立 `requirements-c.txt`（包含起步版依赖）。

```powershell
python -X utf8 -m venv .venv
.\.venv\Scripts\python.exe -X utf8 -m pip install -r requirements-c.txt

# 真实采集，可从随包快照离线启动；不会自动启动上游全流程定时任务。
$env:NEWSCHAT_DATA_MODE = 'live'
.\.venv\Scripts\python.exe -X utf8 c_data.py collect
.\.venv\Scripts\python.exe -X utf8 -m uvicorn lite_main:app --host 127.0.0.1 --port 8000
```

打开 `http://127.0.0.1:8000`。本机已准备的 Python 环境位于工作区根目录 `.venv-c-data/`，可在当前目录用 `..\..\.venv-c-data\Scripts\python.exe` 替代上述 `.venv` 路径，无需再装一遍。

本机也可以直接双击 `运行C演示.cmd`，它会使用已准备的环境和固定快照；命令窗口保持打开，按 Ctrl+C 停止。压缩包换机使用时先按上述命令安装依赖。

固定演示：启动前设置 `$env:NEWSCHAT_DATA_MODE='snapshot'`。默认使用独立 `data/snapshot.db`，不发网络请求；点击采集返回明确的“快照已冻结”说明，不假报刚刚联网成功。只演示三篇时可加：

```powershell
$env:NEWSCHAT_SNAPSHOT_PATH = "$PWD\data\demo_snapshot.json"
$env:NEWSCHAT_DB_PATH = "$PWD\data\demo.db"
```

切换回全量时删除这两个覆盖值或换用独立数据库，避免不同快照版本混用。

## 命令行与数据函数

```powershell
python -X utf8 c_data.py list --source 新华社 --keyword 人工智能
python -X utf8 c_data.py get 39
python -X utf8 c_data.py list --ids 2 39 3
python -X utf8 c_data.py logs
python -X utf8 c_data.py export data/snapshot-next.json --version c-data-v2
python -X utf8 c_data.py import data/snapshot.json
python -X utf8 c_data.py audit --ids 2 39 3 --out c_materials/new_audit.json --fill-content
python -X utf8 c_data.py backup data/news-delivery.db
```

`--start/--end` 使用固定格式 UTC，例如 `2026-12-19T00:00:00.000000Z`，边界均包含；发布时间未知的新闻不进入日期筛选。所有路径支持 Windows 中文目录。

- `await collect()`：分源状态、HTTP 状态、条数、新增/重复/拒绝数、错误及最近实际成功时间。
- `await list_news(source=..., keyword=..., start=..., end=..., ids=...)`：可选筛选；不传参数兼容 B。
- `await get_news(id)`：完整详情或 None。
- `DataService.export_snapshot(...)` / `NewsStore.import_snapshot(...)`：快照操作。

数据库沿用上游基础字段名；对外映射 `publish_date → published_at`、`crawled_at → collected_at`。同步 B 的公共 News 后，正文和采集时间已能通过 API 返回，`GET /api/news` 支持 B 约定的 `keyword/source/date/id` 查询。内部 `crawled_at/content_status` 仍可从 C 数据函数获取，不修改 B 的共享 contracts。详见 `C_HANDOFF.md`。

## 三种模式和配置

| 环境变量 | 默认值 / 含义 |
|---|---|
| `NEWSCHAT_DATA_MODE` | `live`；另有固定 `snapshot`、共同虚构样本 `mock` |
| `NEWSCHAT_DATA_DIR` | 模块目录下 `data/`，存运行数据库 |
| `NEWSCHAT_DB_PATH` | live 用 `news.db`，snapshot 用 `snapshot.db`；可显式指定独立库 |
| `NEWSCHAT_SOURCES_PATH` | `data/news_sources.json` |
| `NEWSCHAT_SNAPSHOT_PATH` | `data/snapshot.json` |

配置使用人民网、新华社、Readhub 三个 RSS。Readhub 以 backup 标记，本实现每轮也抓取它以积累备用数据。每源请求默认 8 秒，网络错误最多重试 1 次；并发抓取但各源独立事务。

## 每 30 分钟自动采集

按用户追加要求，已在 `lite_main.py` 的 FastAPI lifespan 中接入 `CollectionScheduler`，参考上游 `scheduled_task()` 的后台循环方式：

- 仅 `live` 模式启动；`snapshot` 和 `mock` 模式不创建调度任务。固定快照手动点击更新也不会联网。
- 每 30 秒检查一次，距上次成功或部分成功采集**完成**满 1800 秒才执行。没有历史记录时首次立即采集。
- 完成时间保存在数据库旁的 `news.scheduler_state.json`（自定义数据库使用对应文件名），重启后恢复；升级时没有状态文件则参考已有采集日志。
- 手动采集成功也重置完成时间，避免紧接着再自动更新。全源失败或异常不改成功时间，下一检查周期再重试。
- 手动、自动、命令行以及多个服务实例使用同数据库的系统文件锁，已运行时返回明确的 busy 原因；定时采集取得锁后再次检查到期时间。
- 应用退出时停止发起新一轮并等待正在执行的采集完成。应用关闭时不采集；无需另装定时任务依赖。
- 原来的上游 pipeline 仍不启动；B 后续合并时保留这一处调度入口，不要再注册第二个采集循环。

调度状态和 `news.collection.lock` 为本机文件，已加入 `data/.gitignore`。锁文件可能保留，但进程退出后系统释放锁，不需手动删除。此功能只更新实时数据库，不自动改写已冻结的 snapshot.json。

默认 live 空库会先导入随包快照，因此断网首启仍有材料。后续全源失败保留旧数据。snapshot 导入验证版本、日期、整数 ID、唯一 URL、清洗结果和顺序；任何编号/内容冲突整批回滚。不要删除旧行或重新编号来绕过冲突。

`c_data.py import 指定快照` 是显式导入，不触发默认快照预加载；空目标库只导入指定版本，已有目标库仍严格检查 ID/URL/内容冲突。该初始化顺序已通过独立 CLI 子进程回归验证。

## 验收命令

```powershell
# 原有 19 项共同检查使用原虚构样本，避免真实新闻改变预期。
$env:NEWSCHAT_DATA_MODE = 'mock'
python -X utf8 -m unittest discover -s checks -v

# C 的独立离线检查使用临时库，不碰真实库。
python -X utf8 -m unittest discover -s c_checks -v

# 对已交付真实快照执行二次导入、离线读取及 24 轮自拟联调。
python -X utf8 c_acceptance.py
```

`c_acceptance.py` 不改正式题目或 score 工具。`smoke_24.csv` 为自拟联调，`official_C_pending.csv` 是 24 行未执行空表。正式第 01-04 组需要 D 冻结后发放的题集，以及 B/E 的最终模型与检索版本；不能用本地摘要拼接冒充模型回答或正式成绩。

`c_checks/test_scheduler.py` 用可控时钟验证 1799 秒不采集、1800 秒采集、重启恢复、失败重试、手动更新延后自动采集及互斥。另通过实际 lifespan 启动首次采集，无需点击按钮；没有让测试真实等待三十分钟。

## 实测交付

- 快照 `data/snapshot.json`：141 条，人民网 30、新华社 100、Readhub 11；原 ID 与固定顺序保留。
- `data/demo_snapshot.json` / `c_materials/three_samples.json`：ID 2、39、3。前两篇同为人工智能合作组织主题，渠道不同；人民网稿件原署名新华社，不能当成独立采访观点。
- 原文核查 12 条，10 条标题、渠道域名和发布时间一致并补正文，2 条证书失败保留；详见 `data_audit.csv` 及原始 JSON。
- 固定快照内容：10 条有正文材料、130 条只有摘要、1 条只有标题；12 条发布时间未知。
- 第一次联网新增 141；第二次新增 0、重复 130，Readhub 超时。所有原始采集记录见 `collection_history.json`。
- 曾发现来源摘要多层 HTML 转义未清理彻底；已修复清洗函数、增加回归样例并纠正 ID 26 的本次数据，ID 与采集时间均未改变。
- 两页可编辑 PPT 和生成器在 `c_materials/`；全组 PPT 合并需 B/D/E 各自幻灯片，当前不伪造其内容。

`news.db` 用作本机运行，交付副本用 backup 命令生成；不把数据库、WAL/SHM、虚拟环境和日志提交 Git。仓库根 `.gitignore` 已覆盖这些文件。主要上游来源与 MIT 说明见 `c_materials/THIRD_PARTY_C.md`。
