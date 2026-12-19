# 四接口联调手册

从 newschat 启动后打开 http://127.0.0.1:8000/docs 。以下命令用 Bash，Windows 可用 Git Bash。默认关闭模型。JSON 使用 UTF-8，示例 UUID 每次变化。测试只用虚构样本。

## 更新新闻

```sh
base=http://127.0.0.1:8000
curl -s -X POST "$base/api/collect" -H 'Content-Type: application/json' -d '{}'
```

```json
{"mode":"mock","added":0,"duplicates":3,"sources":[],"reason":null}
```

请求体可省略。入口不传入用户网址，仅执行 C 的 collect()。added、duplicates 是本次新增和重复数。以下为与 C 对接的部分失败样例，未连接真实源。

```json
{"mode":"partial","added":1,"duplicates":0,"sources":[{"source":"甲","ok":true,"added":1,"duplicates":0,"reason":null},{"source":"乙","ok":false,"added":0,"duplicates":0,"reason":"超时"}],"reason":null}
```

source 是来源名，ok 表示该源是否成功，reason 仅传脱敏原因。成功沿用 C 的 mode，全部失败为 failed。整体网络异常时 HTTP 200、failed、空来源、计数置零（无已确认统计），再次 GET 查看库存。C 负责事务和逐源捕获并返回已提交计数。D 需按 mode 展示失败，现有模拟页仅区分 mock 与更新完成。

## 列表及详情

```sh
curl -sG "$base/api/news" --data-urlencode 'keyword=高校' --data-urlencode 'source=湖畔周刊' -d id=41
curl -s "$base/api/news?date=2026-01-02"
```

```json
{"items":[{"id":41,"title":"夜班公交增加高校站点","source":"湖畔周刊","url":"https://example.org/41","summary":"夜班公交新增三处高校站点，周五和周六加密班次。","published_at":null,"content":null,"collected_at":null}]}
```

四个参数均可省略，组合时取交集。keyword 在标题和摘要中忽略大小写匹配，source 精确匹配，id 为稳定整数，date 匹配发布时间原字符串前十位 YYYY-MM-DD，不换算时区。样本时间未知，第二条命令返回 {"items":[]}，未知 ID 同理。title、source、url、summary 分别为标题、来源、原文地址、摘要。published_at、content、collected_at 为可空的发布时间、正文、采集时间。读取 I/O 错误返回 503。

## 问答

```sh
curl -s "$base/api/chat" -H 'Content-Type: application/json' -d '{"message":"总结","conversation_id":null,"selected_ids":[41],"single_turn":false}'
```

```json
{"conversation_id":"66b0b2da-4257-42fa-96ef-2b68ff87a292","answer":"[41] 夜班公交增加高校站点：夜班公交新增三处高校站点，周五和周六加密班次。","mode":"local","fallback_reason":"未配置模型密钥","references":[{"id":41,"title":"夜班公交增加高校站点","source":"湖畔周刊","url":"https://example.org/41","summary":"夜班公交新增三处高校站点，周五和周六加密班次。","published_at":null,"content":null,"collected_at":null}],"display_ids":[]}
```

message 必填，去空白后 1–2000 字符。其余可省略。conversation_id 首轮为空，后续用响应 UUID。selected_ids 默认空数组，手选至多三个。single_turn 默认 false，true 时隔离上下文。answer 为正文，references 为本轮文章，display_ids 为最近清单顺序。主动选文不会生成清单。model 表示模型回答，local 表示原摘要并附 fallback_reason，其余模式该字段通常为空。clarify 要求澄清，insufficient 缺材料。读库异常 503，排队期间被重置可返回 409，请换新编号。

## 新对话

```sh
curl -s "$base/api/chat/reset" -H 'Content-Type: application/json' -d '{"conversation_id":"66b0b2da-4257-42fa-96ef-2b68ff87a292"}'
```

```json
{"conversation_id":"1ccb228e-95cd-4e91-81cd-c4d5d3a7400b"}
```

用实际旧编号替换示例。空对象创建新会话，未知 UUID 也会得到新编号。D 应清空页面选文。非法日期、非整数查询 ID、空白问题、四篇选文或非法 UUID 返回 422，读取 detail 数组中的 loc 和 msg。可用以下命令复现。

```sh
curl -i "$base/api/news?date=bad"
curl -i "$base/api/chat" -H 'Content-Type: application/json' -d '{"message":" "}'
curl -i "$base/api/chat/reset" -H 'Content-Type: application/json' -d '{"conversation_id":"bad"}'
```

## 评测时判断清单更新

POST /api/chat 的响应增加布尔字段 `list_updated`。服务端本轮执行清单替换时返回 true，即使新旧 ID 和顺序相同。沿用旧清单、澄清或未找到材料时返回 false。记录表分别填“是”和“否”。缺少该字段时先确认后端版本，不能根据 ID 是否变化推断。
