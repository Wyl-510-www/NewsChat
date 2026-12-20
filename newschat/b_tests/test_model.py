# 离线模拟模型响应，验证请求边界、日志和本地回退。
import json
import os
import unittest
from unittest.mock import patch

import httpx

from app.core.contracts import News
from app.services import llm


# 使用独立证据与模拟请求，避免触发真实付费调用。
class ModelTests(unittest.IsolatedAsyncioTestCase):
    # 准备测试密钥和四篇材料，替换所有模型请求。
    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ, DEEPSEEK_API_KEY="fake-private",
                                     DEEPSEEK_TIMEOUT_SECONDS="5"))
        self.post = self.enterContext(patch.object(httpx.AsyncClient, "post"))
        self.refs = [News(id=i, title="标题", source="来源", summary="材料",
                          url="https://example.org") for i in range(1, 5)]

    # 构造带请求的响应，允许正常检查 HTTP 状态。
    def respond(self, body: object, status: int = 200) -> None:
        self.post.return_value = httpx.Response(
            status, json=body, request=httpx.Request("POST", llm.ENDPOINT))

    # 核对模型成功模式、三轮截断、证据限制和日志脱敏。
    async def test_success(self) -> None:
        self.respond({"choices": [{"message": {"content": "[1]甲[2]乙[3]丙"}}]})
        with self.assertLogs("uvicorn.error") as logs:
            result = await llm.answer("问题", self.refs, [(str(i), "答") for i in range(5)])
        self.assertEqual(result.mode, "model")
        self.assertNotIn("fake-private", str(logs.output))
        messages = self.post.call_args.kwargs["json"]["messages"]
        self.assertEqual(len(messages), 8)
        self.assertEqual(messages[1]["content"], "2")
        rows = json.loads(messages[-1]["content"])["材料"]
        self.assertEqual([row["id"] for row in rows], [1, 2, 3])
        self.assertNotIn("url", rows[0])

    # 比较时明确当前引用顺序，拒绝先引用上一轮清单首项的回答。
    async def test_comparison_order(self) -> None:
        refs = [self.refs[1], self.refs[0]]
        request = llm.payload("它和第一条有什么不同", refs, [("列出新闻", "[1]甲[2]乙")])
        self.assertIn("[2]、[1]", request["messages"][0]["content"])
        self.assertFalse(llm.valid_citations("[1]甲[2]乙", refs))
        self.assertTrue(llm.valid_citations("[2]乙[1]甲", refs))

    # 复现两篇介绍先引旧清单首项；修正请求明确顺序且保留原始材料。
    async def test_retry_citation_order(self) -> None:
        refs = [self.refs[1], self.refs[0]]
        def response(text: str) -> httpx.Response:
            return httpx.Response(200, json={"choices": [{"message": {"content": text}}]},
                                  request=httpx.Request("POST", llm.ENDPOINT))
        self.post.side_effect = [response("会议进展[1]，合作建议[2]。"),
                                 response("合作建议[2]，会议进展[1]。")]
        result = await llm.answer("结合这两篇报道，整理一段适合课堂汇报的介绍。", refs, [])
        self.assertEqual(result.mode, "model")
        self.assertEqual(self.post.call_count, 2)
        messages = self.post.call_args.kwargs["json"]["messages"]
        self.assertIn("引用首次出现顺序不符", messages[-1]["content"])
        self.assertIn("[2]、[1]", messages[-1]["content"])
        self.assertIn("事实不得互换", messages[-1]["content"])
        self.assertEqual(json.loads(messages[1]["content"])["材料"][0]["id"], 2)

    # 两次仍引用外部编号时继续回退，不删除或替换错误编号。
    async def test_retry_limit_and_reason(self) -> None:
        self.respond({"choices": [{"message": {"content": "内容[1][9]"}}]})
        result = await llm.answer("介绍", self.refs[:2], [])
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(result.mode, "local")
        self.assertIn("本轮材料之外", result.fallback_reason)
        self.assertIn("修正后仍未通过", result.fallback_reason)
        self.assertNotIn("[9]", result.answer)

    # 区分缺失、乱序和额外格式；合法两篇无需凑足三篇。
    def test_citation_diagnostics(self) -> None:
        refs = self.refs[:2]
        self.assertTrue(llm.valid_citations("甲[1]、乙[2]。", refs))
        self.assertEqual(llm.citation_error("甲[1]。", refs), "未引用全部本轮材料")
        self.assertEqual(llm.citation_error("乙[2]、甲[1]。", refs), "引用首次出现顺序不符")
        self.assertEqual(llm.citation_error("【介绍】甲[1]乙[2]", refs), "存在额外括号或链接")

    # 首次正确仅调用一次；修正请求超时仍使用已有材料回退。
    async def test_retry_timeout(self) -> None:
        good = httpx.Response(200, json={"choices": [{"message": {"content": "甲[1]"}}]},
                              request=httpx.Request("POST", llm.ENDPOINT))
        self.post.side_effect = [good]
        self.assertEqual((await llm.answer("介绍", self.refs[:1], [])).mode, "model")
        self.assertEqual(self.post.call_count, 1)
        self.post.reset_mock()
        self.post.side_effect = [good, httpx.ReadTimeout("timeout")]
        result = await llm.answer("介绍", self.refs[:2], [])
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(result.fallback_reason, "模型请求超时")

    # 无证据、配置错误或无密钥均不联网。
    async def test_skip(self) -> None:
        self.assertEqual((await llm.answer("问", [], [])).mode, "insufficient")
        os.environ["DEEPSEEK_TIMEOUT_SECONDS"] = "nan"
        self.assertEqual((await llm.answer("问", self.refs, [])).fallback_reason, "超时配置无效")
        os.environ["DEEPSEEK_API_KEY"] = ""
        self.assertEqual((await llm.answer("问", self.refs, [])).fallback_reason, "未配置模型密钥")
        self.post.assert_not_called()

    # 验证异常仅返回固定说明与可核对材料。
    async def check_local(self, reason: str) -> None:
        result = await llm.answer("问", self.refs[:1], [])
        self.assertEqual(result.mode, "local")
        self.assertEqual(result.answer, "[1] 标题：材料")
        self.assertIn(reason, result.fallback_reason or "")

    # 分辨认证、限流、异常响应、越界引用和网络故障。
    async def test_errors(self) -> None:
        for status, reason in [(401, "认证"), (429, "频率"), (503, "服务")]:
            self.respond({}, status)
            await self.check_local(reason)
        self.respond({"choices": []})
        await self.check_local("格式")
        for content, reason in [("", "为空"), ([], "格式"), ("[1]甲[9]", "引用"),
                                ("[1]甲 https://example.org", "引用")]:
            self.respond({"choices": [{"message": {"content": content}}]})
            await self.check_local(reason)
        for error, reason in [(httpx.ConnectError, "网络"), (httpx.ReadTimeout, "超时")]:
            self.post.side_effect = error("fake-private")
            await self.check_local(reason)
