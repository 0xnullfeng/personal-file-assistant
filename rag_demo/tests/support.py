"""
测试公用的东西。所有测试都不连真实模型、不动项目里真实的数据：
  - 一上来先把模型密钥相关的环境变量填成假的（必须在 import agent 之前，agent.py 一导入就会建模型）
  - 假 Agent / 假模型：按剧本回答，想让它睡几秒、调哪个工具都行
  - 一个发 HTTP 请求的小函数（测网页版接口用）
运行（在 rag_demo 目录下）：python -m unittest discover -s tests
"""
import json
import os
import time
import urllib.error
import urllib.request

for _name in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL"):
    os.environ.setdefault(_name, "https://example.invalid/v1" if _name.endswith("URL") else "test-dummy")

from langchain_core.messages import AIMessage  # noqa: E402
from langchain_core.language_models.chat_models import BaseChatModel  # noqa: E402
from langchain_core.outputs import ChatGeneration, ChatResult  # noqa: E402


class FakeAgent:
    """最简假的 Agent：不调模型、不调工具，直接回一句写好的话。
    它会记住自己收到了哪些消息、什么 config，供测试断言"""

    def __init__(self, reply="好的", tool_calls=None, usage=None, error=None):
        self.reply, self.tool_calls, self.usage, self.error = reply, tool_calls or [], usage, error
        self.seen = self.config = None
        self.calls = 0

    def invoke(self, state, config=None):
        self.calls += 1
        self.seen, self.config = state["messages"], config
        if self.error is not None:
            raise self.error
        return {"messages": [*state["messages"], AIMessage(content=self.reply, tool_calls=self.tool_calls,
                                                           usage_metadata=self.usage)]}


class ScriptedModel(BaseChatModel):
    """按剧本依次吐出 AIMessage 的假模型（第 i 条之前先睡 delays[i] 秒）。
    配合真正的 create_agent 用：这样"工具真的会被执行、回调真的会触发"，测停止按钮和进度靠它"""

    script: list = []
    delays: list = []
    i: int = 0

    def bind_tools(self, tools, **kwargs):
        return self

    @property
    def _llm_type(self):
        return "scripted"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if self.i < len(self.delays) and self.delays[self.i]:
            time.sleep(self.delays[self.i])
        message = self.script[min(self.i, len(self.script) - 1)]
        self.i += 1
        return ChatResult(generations=[ChatGeneration(message=message)])


def make_agent(script, delays, tools, middleware=()):
    """用假模型建一个真的 Agent（create_agent）。middleware 默认不挂：需要"工具安全网"时自己传 [ToolSafetyNet()]"""
    from langchain.agents import create_agent

    return create_agent(model=ScriptedModel(script=script, delays=delays), tools=tools, middleware=list(middleware))


def request(port, method, path, body=None, timeout=30):
    """向本机测试服务发一个请求，返回 (状态码, JSON 回包)。4xx / 5xx 也照样返回，不抛异常"""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                                 headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
