# 闻讯 NewsChat · 课程联调版

配有 data/snapshot.json 时，启动脚本默认使用固定快照。mock 模式的三条新闻为虚构样本，只用于验证接口、编号与会话。本分支未配置模型密钥时只拼接摘要，不能作为模型输出或正式评测成绩。

仓库根目录保留 [ACE 的 TrendSonar v0.2.8](https://github.com/aicezam/trendsonar/commit/63026167cc9c76f6720dc6da7fe64ea3c1a377db) 与 [MIT 许可证](../LICENSE)。课程版使用自己的 `app/`。从本目录启动，不会加载上游定时任务。

## B 联调包快速启动

解压后进入 newschat，Windows 运行 `start.cmd`，macOS 运行 `sh start.command`。首次安装需要联网。打开 http://127.0.0.1:8000 ，Ctrl+C 停止。详见 [部署](docs/B/07-部署与打包说明.md)、[接口](docs/B/03-API接口联调规范.md)、[进度](docs/B/08-B岗位开发进度.md)。模型总超时 DEEPSEEK_TIMEOUT_SECONDS 默认 20 秒。

## 从小组仓库开始

```sh
git clone https://github.com/Wyl-510-www/NewsChat.git
cd NewsChat
git switch main
git pull --ff-only origin main
```

C、D、E 各自从 main 新建下表中的一个分支，例如 C 执行 `git switch -c feat/c-data`。已建分支直接切换。提交前回到仓库根目录，仅暂存自己负责的文件。推送后向 main 提交合并请求，写明测试、依赖和接口变动。B 的改动由 D 复核。

|成员|分支|本目录内的工作范围|
|---|---|---|
|B|feat/b-api|lite_main.py、app/core/contracts.py、app/services/llm.py、依赖、配置与打包|
|C|feat/c-data|app/services/data_service.py、采集、SQLite 和 data/snapshot.json|
|D|feat/d-ui|web/、checks/ 和评测记录|
|E|feat/e-search|app/services/retrieval.py、分词和排序|

## 数据模式

接入 C 后，启动脚本默认使用 snapshot，直接运行 Uvicorn 默认使用 live。启动前在终端设置 NEWSCHAT_DATA_MODE 可指定 snapshot（固定新闻，禁止采集）、live（定时采集）或 mock（虚构样本）。该变量不从 .env 读取。快照仅冻结新闻数据，已配置的模型仍可能联网。离线演示请禁用模型密钥。

## 启动和验收

建议 Python 3.11 或 3.12。第一次从仓库根目录执行。使用单进程，服务重启即清空内存会话。

**Windows PowerShell**

```powershell
cd newschat
$env:NEWSCHAT_DATA_MODE="mock"
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lite.txt
.\.venv\Scripts\python.exe -m unittest discover -s checks -v
.\.venv\Scripts\python.exe -m uvicorn lite_main:app --host 127.0.0.1 --port 8000
```

**macOS / Linux**

```sh
cd newschat
export NEWSCHAT_DATA_MODE=mock
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-lite.txt
.venv/bin/python -m unittest discover -s checks -v
.venv/bin/python -m uvicorn lite_main:app --host 127.0.0.1 --port 8000
```

打开 [页面](http://127.0.0.1:8000) 或 [接口文档](http://127.0.0.1:8000/docs)。依次提问，检查引用顺序。用 Ctrl+C 停止。

|操作|应引用的新闻 ID|
|---|---|
|列出三条新闻|83、41、72|
|第二条说了什么|41|
|它和第一条有什么不同|41、83|
|点击新对话，再问第二条说了什么|无引用，提示先列出新闻|

## 固定接口样例

- `POST /api/collect` 无需参数，模拟重复导入返回 `{"mode":"mock","added":0,"duplicates":3,"sources":[],"reason":null}`。
- `GET /api/news` 返回 `{"items":[...]}`，三条按 83、41、72 排列。元素结构与下方 references 一致。
- `POST /api/chat` 首轮发送 `{"message":"列出三条新闻"}`。后续使用服务返回的 conversation_id。只有主动选文才传 selected_ids，例如 `[41]`。
- `POST /api/chat/reset` 发送 `{"conversation_id":"66b0b2da-4257-42fa-96ef-2b68ff87a292"}`，返回带新 UUID 的对象，例如 `{"conversation_id":"1ccb228e-95cd-4e91-81cd-c4d5d3a7400b"}`。

第二轮请求和响应示例（UUID 仅作示意）

```json
{"conversation_id":"66b0b2da-4257-42fa-96ef-2b68ff87a292","message":"第二条说了什么"}
```

```json
{
  "conversation_id":"66b0b2da-4257-42fa-96ef-2b68ff87a292",
  "answer":"[41] 夜班公交增加高校站点：夜班公交新增三处高校站点，周五和周六加密班次。",
  "mode":"local",
  "fallback_reason":"未配置模型密钥",
  "references":[{"id":41,"title":"夜班公交增加高校站点","source":"湖畔周刊","url":"https://example.org/41","summary":"夜班公交新增三处高校站点，周五和周六加密班次。","published_at":null,"content":null,"collected_at":null}],
  "display_ids":[83,41,72]
}
```

display_ids 记录上次列出的顺序，references 只表示本轮引用。mode 中 local 表示本地材料，clarify 表示等待澄清，insufficient 表示材料不足，model 表示模型回答。勿提交密钥、虚拟环境、数据库和日志。

## B 接口联调版

解压独立包后在包含 LICENSE 的目录执行前面的启动步骤，跳过克隆和切换分支。包内只有课程版和许可证。首次安装依赖需要联网，装好后可断网演示三条虚构新闻。以下示例均使用 mock 模式。

- `GET /api/news?keyword=公交` 应返回 83、41。可以组合使用 keyword、source、date（YYYY-MM-DD）和 id，指定日期时排除未知时间。按 ID 查询也返回 items 列表。
- 聊天请求可加 `"single_turn":true`。单轮模式忽略旧清单和历史，不改写其他轮次。多轮模式最多传递最近三轮有材料的问答及本轮三篇材料。
- 默认无需密钥。需要调用模型时，在启动服务的终端中设置后端环境变量 DEEPSEEK_API_KEY。可用 DEEPSEEK_MODEL 指定模型，默认 deepseek-flash。配置名见 [.env.example](.env.example)，复制为同目录的 .env，填写后保存并重启即可自动读取。终端已有变量优先。请勿把密钥写入代码、前端或提交记录。
- 启用后，提问、最近三轮问答和所选新闻的 ID、标题、来源及摘要会发往 [DeepSeek 聊天接口](https://api-docs.deepseek.com/zh-cn/)，可能产生费用。只使用可提交给该服务的材料。
- 缺密钥、请求超时、接口错误、空回答或引用不匹配时，返回 local 和 fallback_reason。链接来自本地新闻记录。引用编号通过检查只说明编号与材料一致，仍需人工核对回答内容。
- D 可先无密钥完成三问，再在单独窗口测试清空。真实联调时请切换至 snapshot 模式，检查 model 模式、引用与原文。当前服务只用于本机单进程演示。
