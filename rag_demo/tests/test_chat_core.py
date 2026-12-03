"""chat_core.run_turn：发给模型前裁剪历史、出错不动记事本、统计用量、用户点停止时打断。
前面几条用假 Agent（只看进出），停止和进度那几条用"假模型 + 真 create_agent"，让工具真的被执行"""
import threading
import time
import unittest

import support  # noqa: F401  先把环境变量填成假的
from support import FakeAgent, make_agent

from agent import ToolSafetyNet
from chat_core import MAX_CONTEXT_CHARS, TurnObserver, count_chars, run_turn, text_of
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool

TC = [{"id": "c1", "name": "lookup", "args": {"q": "年假"}}]  # 一条假的工具调用记录
USAGE = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120, "input_token_details": {"cache_read": 80}}


def history(pairs, size):
    """造一段历史：pairs 轮问答，每条消息 size 个字"""
    out = []
    for i in range(pairs):
        out += [HumanMessage(content=f"问题{i}" + "问" * size), AIMessage(content=f"回答{i}" + "答" * size)]
    return out


class RunTurn(unittest.TestCase):
    def test_short_history_is_sent_whole(self):
        agent = FakeAgent(reply="好的")
        old = history(2, 10)
        result = run_turn(agent, old, "新问题")
        self.assertEqual([m.content for m in agent.seen], [m.content for m in old] + ["新问题"])
        self.assertEqual(result["trimmed"], 0)
        self.assertEqual(result["history"][-1].content, "好的")
        self.assertEqual(result["answer"], "好的")
        self.assertFalse(result["stopped"])
        self.assertEqual(len(old), 4)  # 传进来的列表原样不动

    def test_long_history_is_trimmed_for_the_model_but_kept_in_the_notebook(self):
        agent = FakeAgent(reply="总结完了")
        old = history(30, 300)  # 60 条，一万八千多字，超过上限
        self.assertGreater(count_chars([*old, HumanMessage("新问题")]), MAX_CONTEXT_CHARS)
        result = run_turn(agent, old, "新问题")
        self.assertGreater(result["trimmed"], 0)
        self.assertLessEqual(count_chars(agent.seen), MAX_CONTEXT_CHARS)  # 模型只收到裁剪后的
        self.assertIsInstance(agent.seen[0], HumanMessage)  # 而且是从一条完整的提问开始，不是半截
        self.assertEqual(agent.seen[-1].content, "新问题")
        self.assertEqual(len(result["history"]), len(old) + 2)  # 记事本一条不少：旧的 60 条 + 这次提问 + 回答
        self.assertEqual([m.content for m in result["history"][:len(old)]], [m.content for m in old])

    def test_huge_question_is_still_sent(self):
        """用户这句话自己就超过上限：trim_messages 会返回空列表，这时也必须把这句话发出去"""
        agent = FakeAgent(reply="收到")
        result = run_turn(agent, [], "长" * 50000)
        self.assertEqual([m.content for m in agent.seen], ["长" * 50000])
        self.assertEqual(result["trimmed"], 0)

    def test_failure_leaves_messages_untouched(self):
        old = history(1, 5)
        copy = [m.content for m in old]
        with self.assertRaises(RuntimeError):
            run_turn(FakeAgent(error=RuntimeError("断网了")), old, "新问题")
        self.assertEqual([m.content for m in old], copy)
        self.assertEqual(len(old), 2)  # 没留下一条没有回答的问题

    def test_usage_and_calls_from_messages_when_no_observer(self):
        agent = FakeAgent(reply="年假 10 天", tool_calls=TC, usage=USAGE)
        result = run_turn(agent, [], "年假几天")
        self.assertEqual(result["calls"], [{"name": "lookup", "args": {"q": "年假"}, "status": "done"}])
        self.assertEqual(result["usage"], {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120})


@tool
def lookup(q: str) -> str:
    """查一下 q"""
    return f"查到：{q}"


RAN = []


@tool
def slow_tool(x: str) -> str:
    """睡 1 秒再返回（测试用）"""
    RAN.append(x)
    time.sleep(1)
    return f"done {x}"


@tool
def boom() -> str:
    """一个必定出错的工具（测试用）"""
    raise RuntimeError("炸了")


def scripted(*, first_delay=0.0, last_delay=0.0, reply="最终回答"):
    """假模型 + 真 create_agent：第一次调用让模型去调 lookup（先睡 first_delay 秒），第二次给最终回答（先睡 last_delay 秒）"""
    return make_agent(
        [AIMessage(content="", tool_calls=[{"id": "c1", "name": "lookup", "args": {"q": "年假"}}], usage_metadata=USAGE),
         AIMessage(content=reply, usage_metadata={**USAGE, "input_token_details": {"cache_read": 1200}})],
        [first_delay, last_delay], [lookup])


class WithRealAgent(unittest.TestCase):
    def setUp(self):
        RAN.clear()

    def test_observer_records_progress_and_usage(self):
        events = []
        agent = scripted()
        result = run_turn(agent, [], "年假几天", observer=TurnObserver(on_change=lambda calls: events.append([c["status"] for c in calls])))
        self.assertEqual(result["calls"], [{"name": "lookup", "args": {"q": "年假"}, "status": "done"}])
        self.assertEqual(events, [["running"], ["done"]])  # 工具开始时叫一次、结束时又叫一次
        self.assertEqual(result["usage"]["total_tokens"], 240)  # 两次模型调用的用量加起来
        self.assertEqual(result["usage"]["input_tokens"], 200)

    def test_tool_error_is_recorded(self):
        """工具自己抛了错：进度里如实记成 error。没挂安全网时，这个异常会让整轮报错（LangGraph 的默认行为）"""
        agent = make_agent([AIMessage(content="", tool_calls=[{"id": "c1", "name": "boom", "args": {}}]),
                            AIMessage(content="工具出错了")], [0, 0], [boom])
        observer = TurnObserver()
        with self.assertRaises(RuntimeError):
            run_turn(agent, [], "查一下", observer=observer)
        self.assertEqual(observer.calls[0]["status"], "error")
        self.assertIn("炸了", observer.calls[0]["error"])

    def test_safety_net_turns_a_tool_crash_into_a_message(self):
        """正式 Agent 挂了 ToolSafetyNet：工具崩了 → 错误变成一条给模型的消息 → 模型接着把原因告诉用户，整轮不报错"""
        agent = make_agent([AIMessage(content="", tool_calls=[{"id": "c1", "name": "boom", "args": {}}]),
                            AIMessage(content="工具出错了")], [0, 0], [boom], middleware=[ToolSafetyNet()])
        observer = TurnObserver()
        result = run_turn(agent, [], "查一下", observer=observer)
        self.assertEqual((result["answer"], result["stopped"]), ("工具出错了", False))
        self.assertIn("炸了", observer.calls[0]["error"])
        tool_message = next(m for m in result["history"] if type(m).__name__ == "ToolMessage")
        self.assertIn("RuntimeError: 炸了", tool_message.content)

    def test_cancel_passes_through_the_safety_net(self):
        """安全网只接 Exception：点了停止，TurnCancelled 照样穿过去，工具不会被执行"""
        cancel = threading.Event()
        agent = make_agent([AIMessage(content="", tool_calls=[{"id": "c1", "name": "slow_tool", "args": {"x": "跑我"}}]),
                            AIMessage(content="不该走到这里")], [1.5, 0], [slow_tool], middleware=[ToolSafetyNet()])
        threading.Timer(0.4, cancel.set).start()  # 第一次模型调用要 1.5 秒：这期间点停止
        result = run_turn(agent, [], "跑一下", observer=TurnObserver(cancel=cancel))
        self.assertTrue(result["stopped"])
        self.assertEqual(RAN, [])

    def test_cancel_stops_the_turn_before_the_tool_runs(self):
        cancel = threading.Event()
        agent = scripted(first_delay=1.5)  # 第一次模型调用要 1.5 秒：这期间点停止
        timer = threading.Timer(0.4, cancel.set)
        timer.start()
        try:
            result = run_turn(agent, [], "年假几天", observer=TurnObserver(cancel=cancel))
        finally:
            timer.cancel()
        self.assertTrue(result["stopped"])
        self.assertEqual((result["answer"], result["calls"], result["history"]), ("", [], []))  # 和没问过一样
        self.assertNotIn("年假", RAN)  # 工具没有被执行

    def test_cancel_while_a_tool_is_running_takes_effect_after_it(self):
        cancel = threading.Event()
        agent = make_agent([AIMessage(content="", tool_calls=[{"id": "c1", "name": "slow_tool", "args": {"x": "跑我"}}]),
                            AIMessage(content="不该走到这里")], [0, 0], [slow_tool])
        threading.Timer(0.3, cancel.set).start()  # 工具已经在跑了（要 1 秒）：等它跑完，下一次模型调用前停下
        result = run_turn(agent, [], "跑一下", observer=TurnObserver(cancel=cancel))
        self.assertTrue(result["stopped"])
        self.assertEqual(RAN, ["跑我"])
        self.assertEqual(result["calls"][0]["status"], "done")  # 正在跑的工具跑完了，进度也记上了

    def test_late_cancel_does_not_undo_a_finished_turn(self):
        """点停止时模型正在生成最后的回答（这次调用打断不了）：这一轮照常算完成，只是标一下「停止点晚了」"""
        cancel = threading.Event()
        agent = scripted(last_delay=0.8)  # 最后一次模型调用要 0.8 秒（模型正在写回答）
        threading.Timer(0.2, cancel.set).start()  # 0.2 秒时点停止：前面已经没有模型调用或工具要开始了，这一下拦不住任何东西
        result = run_turn(agent, [], "年假几天", observer=TurnObserver(cancel=cancel))
        self.assertTrue(cancel.is_set())  # 确认点停止发生在这一轮结束之前
        self.assertFalse(result["stopped"])
        self.assertEqual(result["answer"], "最终回答")
        self.assertTrue(result["late_stop"])

    def test_agent_still_works_after_a_cancelled_turn(self):
        cancel = threading.Event()
        cancel.set()
        agent = scripted(first_delay=1.0)
        first = run_turn(agent, [], "第一句会被停掉", observer=TurnObserver(cancel=cancel))
        self.assertTrue(first["stopped"])
        result = run_turn(agent, [], "第二句", observer=TurnObserver())  # 新的一轮换一个新的开关
        self.assertFalse(result["stopped"])
        self.assertEqual(result["history"][-1].content, "最终回答")


class Misc(unittest.TestCase):
    def test_text_of(self):
        self.assertEqual(text_of("abc"), "abc")
        self.assertEqual(text_of([{"type": "text", "text": "你"}, {"type": "text", "text": "好"}]), "你好")


if __name__ == "__main__":
    unittest.main()
