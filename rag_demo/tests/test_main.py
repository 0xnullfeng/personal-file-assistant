"""终端版 main.py 的 DocChat（用假 Agent，不连模型）"""
import unittest

import support  # noqa: F401  先把环境变量填成假的
from support import FakeAgent

import main
from langchain_core.messages import AIMessage


class DocChat(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, main, "agent", main.agent)  # 测完把真 Agent 换回去

    def test_send_returns_answer_and_calls(self):
        main.agent = FakeAgent(reply="年假 10 天", tool_calls=[{"id": "c1", "name": "search_docs", "args": {"query": "年假"}}])
        chat = main.DocChat()
        answer, calls = chat.send("年假几天")
        self.assertEqual(answer, "年假 10 天")
        self.assertEqual(len(calls), 1)
        self.assertIn("search_docs", calls[0])
        self.assertIn("年假", calls[0])
        self.assertEqual([type(m).__name__ for m in chat.messages], ["HumanMessage", "AIMessage"])

    def test_failure_leaves_the_notebook_untouched(self):
        main.agent = FakeAgent(error=RuntimeError("断网"))
        chat = main.DocChat()
        chat.messages.append(AIMessage(content="之前的话"))
        with self.assertRaises(RuntimeError):
            chat.send("新问题")
        self.assertEqual(len(chat.messages), 1)  # 没留下一条没有回答的问题
        chat.clear()
        self.assertEqual(chat.messages, [])


if __name__ == "__main__":
    unittest.main()
