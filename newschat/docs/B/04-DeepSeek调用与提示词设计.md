# DeepSeek 调用与提示词设计

从 app/services/llm.py 的 answer 读到 _generate、payload、valid_citations 和 local。参照 [官方首次调用](https://api-docs.deepseek.com/zh-cn/)、[对话接口](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion) 和 [错误码](https://api-docs.deepseek.com/zh-cn/quick_start/error_codes)。当前环境无密钥，已验证离线替身，尚无真实模型成绩。

## 从材料到回答

1. 入口截取最多三篇，空材料或缺摘要时直接 insufficient。无密钥则 local。密钥只从启动进程环境读取，.env.example 不会自动加载。
2. HTTPX 异步 POST 到 https://api.deepseek.com/chat/completions ，Bearer 认证。DEEPSEEK_MODEL 默认 deepseek-flash，关闭思考和流式输出。DEEPSEEK_TIMEOUT_SECONDS 默认 20，允许大于 0 且不超过 120 秒。asyncio.timeout 限制整次等待，HTTPX 也限制网络操作。
3. 系统提示限定事实来自本轮，历史只帮助理解指代。摘要强调时间、主体和事件，对比逐项说明异同，无法判断处说明缺口。最近三轮交替写入 user、assistant，最后 user 是问题和证据 JSON。单篇包含 ID、标题、来源、最多 3000 字符摘要。发送前确认历史和材料允许提交给外部服务。
4. 检查 choices 首项和回答内容。用正则提取方括号数字，按首次出现顺序去重，与证据顺序完全相同才接受。例如材料顺序 41、83 时，[41]甲[83]乙 可接受，[83]乙[41]甲 会回退。这样保证第一条的含义可追溯，代价是合法倒序也会被拒绝。拦截常见链接形式，页面仅使用 references 中原始文章链接。编号无法证明陈述真实，仍要人工核对。

## 故障定位

401 检查认证，402 检查余额，403 检查权限，429 等待限流解除，5xx 检查服务。连接失败、超时、结构错误、空回答、异常结束及引用错误均用本地标题与摘要，fallback_reason 给出原因。uvicorn.error 只记录模式、耗时毫秒和固定原因，不记录头、原始错误或正文。模型层耗时不包含检索和页面渲染。

在 newschat 运行 python -m unittest discover -s b_tests -p test_model.py -v 。真实验证时在启动终端安全注入 DEEPSEEK_API_KEY 后重启，选择 C 的真实新闻，确认 mode 为 model，逐条核对编号、标题、原文与回答，记录模型名及耗时给 D。若仍为 local，先看原因，不记作模型成功。
