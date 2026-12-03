"""
每一轮对话共用的流程。终端版 main.py 和网页版 web.py 都调它，不用各写各的。做三件事：
  1. 发给模型之前先"裁剪"历史：太长的旧对话这次不带（记事本里原样保留，只是不发给模型），
     免得越聊越贵、越聊越慢——实测不裁剪的话，聊 4 句话就要重发两万多个输入 token
  2. 把裁剪后的历史交给 Agent，拿回这一轮新增的消息；出错时原来的记事本一动不动
  3. 顺手记下这一轮调了哪些工具、花了多少 token；用户点了"停止"就在这里把这一轮打断
"""
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage, trim_messages

MAX_CONTEXT_CHARS = 16000  # 发给模型的历史最多带这么多个字（拿字数当 token 数的近似值）


class TurnCancelled(BaseException):
    """用户点了"停止"。在下一个工具或模型调用开始的地方抛出，把这一轮打断。
    故意继承 BaseException 而不是 Exception：LangGraph 的工具节点会把普通 Exception 接住、
    包成一条"工具出错"的消息让模型接着跑；这里要的是整轮立刻停下"""


def text_of(content) -> str:
    """把模型的回复变成一段文字。多数模型直接给字符串；有的给"内容块"列表，就把里面写字的部分拼起来"""
    if isinstance(content, str):
        return content
    parts = []
    for part in content if isinstance(content, list) else [content]:
        parts.append(str(part.get("text", "")) if isinstance(part, dict) else str(getattr(part, "text", part)))
    return "".join(parts)


def count_chars(messages) -> int:
    """历史一共多少个字。trim_messages 要一个"数数函数"，这里拿字数当 token 数的近似值"""
    return sum(len(str(m.content)) for m in messages)


def _zero_usage() -> dict:
    return {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}


def _add_usage(total: dict, usage: dict) -> dict:
    """把一次模型调用的用量累加到总数上"""
    for k in total:
        total[k] += usage.get(k, 0)
    return total


class TurnObserver(BaseCallbackHandler):
    """这一轮的"监工"，挂在 Agent 上跟着跑（下面的回调都在 Agent 所在的线程里执行）：
    记下这一轮调了哪些工具、跑到哪一步（网页版拿它画进度）、花了多少 token；
    用户点了"停止"（cancel 被置位），就在下一个工具 / 模型调用开始前抛 TurnCancelled 打断这一轮"""

    def __init__(self, cancel=None, on_change=None):
        self.cancel = cancel  # threading.Event：置位 = 用户要停止；None 表示这一轮不能停（终端版）
        self.on_change = on_change  # 工具进度每变一次就调一次 on_change(self.calls)
        self.calls = []  # 本轮调过的工具：[{name, args, status}]，status = running / done / error
        self.usage = _zero_usage()  # 每次模型调用返回的用量加起来
        self._running = {}  # run_id → 正在跑的那个工具在 calls 里对应的那一项

    def on_chat_model_start(self, serialized, messages, **kwargs):
        self._check()  # 模型每次开始思考之前先看一眼：用户点停止了吗

    def on_llm_end(self, response, **kwargs):
        for generation in response.generations:
            for g in generation:
                usage = getattr(getattr(g, "message", None), "usage_metadata", None)  # 每条 AIMessage 自带这次调用的用量
                if usage:
                    _add_usage(self.usage, usage)

    def on_tool_start(self, serialized, input_str, *, inputs=None, run_id=None, **kwargs):
        self._check()  # 抛出的话这个工具就不会被执行
        call = {"name": serialized.get("name", ""), "args": inputs or {}, "status": "running"}
        self.calls.append(call)
        self._running[run_id] = call
        self._changed()

    def on_tool_end(self, output, *, run_id=None, **kwargs):
        self._finish(run_id, "done")

    def on_tool_error(self, error, *, run_id=None, **kwargs):
        self._finish(run_id, "error", str(error)[:200])

    def _finish(self, run_id, status, error=""):
        call = self._running.pop(run_id, None)
        if call is None:
            return
        call["status"] = status
        if error:
            call["error"] = error
        self._changed()

    def _check(self):
        if self.cancel is not None and self.cancel.is_set():
            raise TurnCancelled()

    def _changed(self):
        if self.on_change is not None:
            self.on_change(self.calls)


def run_turn(agent, messages: list, text: str, *, max_chars: int = MAX_CONTEXT_CHARS, observer=None) -> dict:
    """跑一轮对话。messages 是完整历史（这个列表不会被改动），text 是用户这句话。返回一个字典：
      history  这一轮结束后的完整历史（原来的 + 本轮新增的）
      calls    这一轮调用了哪些工具 [{name, args, status}]
      answer   最终回答的文字（被停止时是空字符串）
      usage    token 用量 {input_tokens, output_tokens, total_tokens}
      trimmed  这次发给模型前省掉了多少条旧消息（历史太长时才大于 0）
      stopped  这一轮是不是被用户点了"停止"
    late_stop 用户点了"停止"，但那一刻模型正在生成最后的回答（正在进行的模型调用打断不了），这一轮照常算完成
    Agent 出错（断网、密钥不对、步数超限……）时把异常原样抛出，这时 messages 还是原样"""
    full = [*messages, HumanMessage(content=text)]
    kept = trim_messages(full, max_tokens=max_chars, token_counter=count_chars, strategy="last", start_on="human")
    if not kept:  # 用户这句话自己就超过上限时，trim_messages 会返回空列表；那也得把这句话发出去
        kept = full[-1:]
    trimmed = len(full) - len(kept)  # 省掉的都是旧消息（用户这句一定带着）
    try:
        result = agent.invoke({"messages": kept}, config={"callbacks": [observer]} if observer else None)
    except TurnCancelled:
        history, new, answer, stopped, late = list(messages), [], "", True, False
    else:
        new = result["messages"][len(kept):]  # 本轮新增的消息
        history = full[:trimmed] + list(result["messages"])  # 没发给模型的旧消息也还在，记事本一条不少
        answer, stopped = text_of(history[-1].content), False
        late = observer is not None and observer.cancel is not None and observer.cancel.is_set()
    if observer is not None:
        calls, usage = [dict(c) for c in observer.calls], dict(observer.usage)
    else:  # 没挂监工（终端版）：从本轮新增的消息里把工具调用抠出来，用量也现算
        calls = [{"name": tc["name"], "args": tc["args"], "status": "done"}
                 for m in new if isinstance(m, AIMessage) for tc in m.tool_calls]
        usage = _zero_usage()
        for m in new:
            _add_usage(usage, getattr(m, "usage_metadata", None) or {})
    return {"history": history, "calls": calls, "answer": answer, "usage": usage, "trimmed": trimmed,
            "stopped": stopped, "late_stop": late}
