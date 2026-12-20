# 评测记录与统计（D 维护）

本目录放对照实验的记录表和统计脚本。**正式题集在版本冻结后才发给各位执行人，不提前提交到仓库**，避免开发调试照着题目写死答案。这里只放格式与工具。

## 人员与轮次

| 执行人 | 组号 | 重点场景 | 两种模式合计 |
|---|---|---|---|
| C | 01–04 | 基础查询、序号追问 | 24 轮 |
| E | 05–08 | 指代、比较、条件修改 | 24 轮 |
| B | 09–12 | 条件继承、纠正与澄清 | 24 轮 |
| D | 13–15 | 越界、缺少证据、恢复 | 18 轮 |

每组三轮，**单轮与多轮各跑一次**（共 90 轮）：单轮 = 页面右上角勾选「单轮对照」；多轮 = 不勾选。同一批快照、同一模型配置、同一问题顺序；**每组开始前先点「新对话」清空会话**。

## 怎么记

1. 从 `records_template.csv` 复制一份到 `eval/records/<你的代号>.csv`（如 `eval/records/C.csv`）。
2. 每问一轮记一行；**缺失、超时、失败的行也要保留**，在 `answer`、`actual_mode`、`fail_reason` 里写明现场情况。
3. 跑完后执行 `python eval/score.py eval/records/*.csv --out eval/summary.md` 得调试统计；
   **正式汇总必须加 `--strict`**：`python eval/score.py eval/records/*.csv --strict --out eval/summary.md`，脚本会逐模式校验 01–15 组、每组第 1/2/3 轮各一条，缺行、重复或组号越界直接报错退出（退出码 2），不会生成正式成绩。
4. `eval/example_records.csv` 只是格式示例（两条虚构样本的合成数据），**不是真实成绩**。

## 字段说明

| 列 | 填什么 |
|---|---|
| `group` | 组号，两位数，如 `01`、`13` |
| `type` / `owner` | 场景类型与执行人，照题集填 |
| `mode` | `single`（单轮）或 `multi`（多轮） |
| `turn` | 第几轮，1–3 |
| `question` | 用户原话，照抄，不改写 |
| `expect` | 这一轮应执行的动作：`list`（列出/检索清单）、`select`（按序号或指代选文）、`compare`（比较两篇）、`clarify`（应澄清或拒答越界）、`insufficient`（应说明材料不足）、`answer`（基于已选直接回答） |
| `expected_ids` | 标准新闻 ID，多个用 `;` 分隔；`clarify`/`insufficient` 留空 |
| `ref_ids` | 页面实际引用的新闻 ID（回答下方「引用 [ID]」那几个），多个用 `;` |
| `ref_links` | 引用对应的原文链接，多个用 `;`，与 `ref_ids` 顺序一致，便于逐条核对引用是否支持陈述 |
| `display_ids` | 接口返回的当前清单 ID（页面顶部「当前清单 · 1. ID …」），按展示顺序填 |
| `list_updated` | **本轮是否真的替换了当前清单**：`是` / `否`，以回答下方显示的“本轮清单：已更新/未更新”为准（对应接口 `list_updated` 字段），不要按 ID 是否变化推断。`list` 轮次的每行必填；旧清单没换新时填 `否`（此时即使旧清单里含标准 ID 也不算检索命中） |
| `actual_mode` | 本轮实际运行模式，填英文值：`model`（模型回答）/ `local`（本地材料）/ `clarify`（等待澄清）/ `insufficient`（证据不足），照页面标签对应填写 |
| `answer` | 回答正文，照抄（用于人工复核与失败案例分析） |
| `answer_ok` | 人工判定：回答/澄清是否符合原文与提问，`1` 对、`0` 错（也可填 `是`/`否`）；留空表示未判定，填了其他值会在正式校验里报错 |
| `citation_ok` / `citation_total` | 人工核查引用：实际支持对应陈述的引用数 / 核查的引用总数；没有引用则留空 |
| `elapsed_ms` | 该轮从发送到回答的耗时（毫秒），可从浏览器开发者工具或自己计时 |
| `fallback` | 是否回退本地材料：`是` / `否`（或 `1` / `0`），填了其他值会在正式校验里报错 |
| `fail_reason` | 该轮失败/回退原因（如模型请求超时、引用与材料不符、序号澄清、单轮无旧清单等），成功可留空 |
| `note` | 其他备注（如演示环境、异常说明） |

## 指标定义（同任务单）

- **检索命中率 Hit@3**：只看 `expect=list` 且填了 `expected_ids` 的轮次；必须本轮 `list_updated=是`（确实换了新清单），且新 `display_ids` 前三条含任一标准 ID 才记命中；`list_updated=否` 或未填一律记未命中。
- **指代准确率**：只看 `expect=select/compare` 且填了 `expected_ids` 的轮次；`ref_ids` 集合与 `expected_ids` 集合完全一致才算对。
- **回答正确率**：`answer_ok` 为 `1` 的行数 ÷ 已判定行数。
- **任务完成率**（任务单称“多轮任务完成率”，表中因单轮/多轮两列并列，行名简写为“任务完成率”）：三轮 `answer_ok` 全为 `1` 的组数 ÷ 组数；`--strict` 正式汇总时固定按 15 组作分母，调试统计按已记录组数。
- **引用准确率**：Σ`citation_ok` ÷ Σ`citation_total`（只算 `citation_total>0` 的行）。
- **平均耗时 / 回退轮次**：`elapsed_ms` 平均值；`fallback=是` 的行数。

## 统计脚本

```sh
cd newschat
python eval/score.py eval/example_records.csv                               # 调试统计（不校验 15 组）
python eval/score.py eval/records/*.csv --out eval/summary.md               # 调试统计
python eval/score.py eval/records/*.csv --strict --out eval/summary.md      # 正式汇总（校验 01–15 组，可写 summary.md）
```

只依赖标准库；Windows 下用虚拟环境的解释器执行即可（`.venv\Scripts\python eval/score.py ...`），通配路径 `eval/records/*.csv` 在 cmd/PowerShell 下脚本会自行展开。
正式汇总前必须四份记录（C/E/B/D）齐全：单轮、多轮各 15 组、每组第 1/2/3 轮唯一，`mode`、`expect`、`actual_mode` 取值合法，`answer_ok`/`fallback` 若填了须能识别，`citation_ok`/`citation_total`/`elapsed_ms` 若填了须为非负数字且 `citation_ok` 不大于 `citation_total`、两者同时填或同时空；缺行、重复或取值越界会被 `--strict` 拒绝（报「完整性问题」并退出）。单测在 `checks/test_eval_score.py`，随 `python -m unittest discover -s checks -v` 一起跑。
