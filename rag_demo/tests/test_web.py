"""网页版后端（web.py）：起一个真实的小服务（随机端口）发真请求来测。
对话记录落在临时目录、模型是假的：不连模型，也不碰项目里真实的 conversations.json"""
import io
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import support  # noqa: F401  先把环境变量填成假的
from support import FakeAgent, make_agent, request

import safety
import web
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

USAGE = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}


@tool
def slow_tool(x: str) -> str:
    """睡 1 秒再返回（测试用）"""
    time.sleep(1)
    return f"done {x}"


@tool
def ask_user(path: str) -> str:
    """改文件之前先问用户（测试用）：走正式的 safety.confirm"""
    return "用户说：" + str(safety.confirm("删除文件", [path], "移到废纸篓", risky=True))


def scripted(first_delay, name, args):
    """假模型 + 真 create_agent：第一次让模型调指定工具（先睡 first_delay 秒），第二次给最终回答"""
    return make_agent([AIMessage(content="", tool_calls=[{"id": "c1", "name": name, "args": args}], usage_metadata=USAGE),
                       AIMessage(content="最终回答", usage_metadata=USAGE)], [first_delay, 0], [slow_tool, ask_user])


class WebBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.store = root / "data" / "conversations.json"
        self.saved = (web.STORE_FILE, web.INSTANCE_FILE, web.PREFERRED_PORT)
        self.addCleanup(self.restore_globals)
        web.STORE_FILE = self.store
        web.INSTANCE_FILE = root / "instance.json"
        web.PREFERRED_PORT = 1  # 1 号端口上没人监听：探测"已经开着了吗"时连一下就会被拒
        with web._cond:
            web._pending.clear()
            web._progress.clear()
        web.chat = web.WebChat()
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_port

    def restore_globals(self):
        web.STORE_FILE, web.INSTANCE_FILE, web.PREFERRED_PORT = self.saved

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def chat(self, message, conversation=None):
        body = {"message": message}
        if conversation is not None:
            body["conversation"] = conversation
        return request(self.port, "POST", "/api/chat", body)

    def chat_async(self, message):
        """另起一个线程发问题：Agent 在后台慢慢跑，测试这边同时去做别的事"""
        out = {}

        def run():
            out["res"] = self.chat(message, web.chat.current_id)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t, out

    def wait_pending(self, pred, timeout=10):
        """反复问 /api/pending，直到回包满足条件。不能只问一次：这个请求可能比"发问题"先到服务端"""
        deadline, data = time.time() + timeout, {}
        while time.time() < deadline:
            _, data = request(self.port, "GET", "/api/pending?wait=3")
            if pred(data):
                return data
        self.fail(f"等不到预期的状态，最后一次回包：{data}")


class Conversations(WebBase):
    def test_save_creates_missing_data_folder(self):
        self.assertFalse(self.store.parent.exists())  # 刚 clone 下来的样子：还没有 data/ 文件夹
        web.chat.save()
        self.assertTrue(self.store.exists())

    def test_chat_is_refused_when_the_window_is_on_another_conversation(self):
        """同一个页面开了两个窗口：窗口 2 已经切到别的对话，窗口 1 这句话不能记到那段对话里去"""
        web.chat.agent = FakeAgent(reply="好的")
        status, data = self.chat("hi", conversation="not-the-current-one")
        self.assertEqual(status, 409)
        self.assertIn("没有发送", data["error"])
        self.assertEqual(data["current"], web.chat.current_id)  # 顺带告诉页面：现在到底是哪段对话
        self.assertEqual(web.chat.agent.calls, 0)  # Agent 根本没被调用
        self.assertEqual(web.chat.current["turns"], [])

    def test_chat_with_or_without_conversation_id(self):
        web.chat.agent = FakeAgent(reply="好的")
        self.assertEqual(self.chat("第一句")[0], 200)  # 老页面不带 conversation 也照常能发
        status, data = self.chat("第二句", conversation=web.chat.current_id)
        self.assertEqual((status, len(data["turns"])), (200, 2))

    def test_everything_gives_409_while_the_agent_is_busy(self):
        release = threading.Event()

        class Blocking(FakeAgent):
            def invoke(self, state, config=None):
                release.wait(10)
                return super().invoke(state, config)

        web.chat.agent = Blocking(reply="想好了")
        t, out = self.chat_async("慢慢想")
        self.wait_pending(lambda d: d["busy"])
        status, data = self.chat("插队")
        self.assertEqual(status, 409)
        self.assertNotIn("current", data)  # 这种 409 不带对话状态：页面照旧在气泡里显示原因
        self.assertEqual(request(self.port, "POST", "/api/conversations/switch", {"id": "x"})[0], 409)
        self.assertEqual(request(self.port, "POST", "/api/clear", {})[0], 409)
        release.set()
        t.join(10)
        self.assertEqual(out["res"][1]["turn"]["answer"], "想好了")

    def test_new_switch_clear_delete(self):
        first = web.chat.current_id
        second = request(self.port, "POST", "/api/conversations", {})[1]["current"]
        self.assertNotEqual(first, second)
        self.assertEqual(request(self.port, "POST", "/api/conversations/switch", {"id": first})[1]["current"], first)
        self.assertEqual(request(self.port, "POST", "/api/clear", {})[1]["turns"], [])
        self.assertEqual(request(self.port, "POST", "/api/conversations/delete", {"id": "nope"})[0], 404)
        status, data = request(self.port, "POST", "/api/conversations/delete", {"id": first})
        self.assertEqual((data["current"], len(data["conversations"])), (second, 1))

    def test_history_survives_a_restart(self):
        web.chat.agent = FakeAgent(reply="记得")
        self.chat("第一句")
        old_id = web.chat.current_id
        web.chat = web.WebChat()  # 相当于关掉程序重开
        self.assertEqual(web.chat.current_id, old_id)
        self.assertEqual(request(self.port, "GET", "/api/history")[1]["turns"][0]["answer"], "记得")


class ProgressAndCancel(WebBase):
    def test_progress_is_reported_while_a_tool_runs(self):
        web.chat.agent = scripted(0.2, "slow_tool", {"x": "a"})
        t, out = self.chat_async("跑个工具")
        data = self.wait_pending(lambda d: d["progress"])
        self.assertEqual([(c["name"], c["status"]) for c in data["progress"]], [("slow_tool", "running")])
        t.join(15)
        status, data = out["res"]
        self.assertEqual(status, 200)
        self.assertEqual(data["turn"]["calls"], [{"name": "slow_tool", "args": {"x": "a"}, "status": "done"}])
        self.assertEqual((data["turn"]["tokens"], data["turn"]["trimmed"], data["turn"]["stopped"]), (240, 0, False))
        self.assertEqual(request(self.port, "GET", "/api/pending")[1]["progress"], [])  # 这一轮结束后进度收起来

    def test_cancel_stops_the_turn_before_the_tool_runs(self):
        web.chat.agent = scripted(1.5, "slow_tool", {"x": "a"})  # 第一次模型调用要 1.5 秒
        t, out = self.chat_async("跑个工具")
        time.sleep(0.4)  # 这会儿还在等模型回答
        self.assertEqual(request(self.port, "POST", "/api/cancel", {})[0], 200)
        t.join(15)
        status, data = out["res"]
        self.assertEqual(status, 200)  # 停止不算出错：照常回这一轮的记录
        turn = data["turn"]
        self.assertEqual((turn["stopped"], turn["calls"], turn["answer"]), (True, [], ""))
        self.assertEqual(web.chat.current["messages"], [])  # 记事本和没问过一样

    def test_cancel_releases_a_pending_confirm_card_as_cancelled(self):
        safety.set_confirmer(web.web_confirm)  # 网页版的确认走卡片；测完还原成终端输入
        self.addCleanup(safety.set_confirmer, None)
        web.chat.agent = scripted(0.2, "ask_user", {"path": "/tmp/x.md"})
        t, out = self.chat_async("删个文件")
        self.assertEqual(len(self.wait_pending(lambda d: d["pending"])["pending"]), 1)  # 卡片已经冒出来，在等用户点
        request(self.port, "POST", "/api/cancel", {})
        t.join(15)
        turn = out["res"][1]["turn"]
        self.assertTrue(turn["stopped"])  # 卡片按"取消"放行 → 工具跑完 → 下一次模型调用前停下
        self.assertEqual(turn["calls"][0]["status"], "done")
        self.assertEqual(request(self.port, "GET", "/api/pending")[1]["pending"], [])

    def test_confirm_card_agree_flow_still_works(self):
        safety.set_confirmer(web.web_confirm)
        self.addCleanup(safety.set_confirmer, None)
        web.chat.agent = scripted(0.2, "ask_user", {"path": "/tmp/x.md"})
        t, out = self.chat_async("删个文件")
        card = self.wait_pending(lambda d: d["pending"])["pending"][0]
        self.assertEqual((card["action"], card["lines"], card["risky"]), ("删除文件", ["/tmp/x.md"], True))
        self.assertEqual(request(self.port, "POST", "/api/confirm", {"id": card["id"], "ok": True})[0], 200)
        t.join(15)
        self.assertEqual((out["res"][1]["turn"]["stopped"], out["res"][1]["turn"]["answer"]), (False, "最终回答"))
        status, _ = request(self.port, "POST", "/api/confirm", {"id": card["id"], "ok": True})
        self.assertEqual(status, 404)  # 同一张卡片不能点第二次


class SingleInstance(WebBase):
    def test_detects_a_running_copy_of_the_same_folder(self):
        self.assertIsNone(web._running_instance())  # 常用端口和 instance.json 里都没有人应
        web.INSTANCE_FILE.write_text(json.dumps({"port": self.port}), encoding="utf-8")
        info = web._running_instance()
        self.assertEqual((info["port"], info["pid"], info["store"]), (self.port, os.getpid(), str(self.store)))
        web.INSTANCE_FILE.write_text(json.dumps({"port": 1}), encoding="utf-8")  # 上次记的端口上已经没人了
        self.assertIsNone(web._running_instance())
        web.INSTANCE_FILE.write_text("坏了的 json", encoding="utf-8")
        self.assertIsNone(web._running_instance())

    def test_a_copy_in_another_folder_does_not_count(self):
        """别的文件夹里也跑着一份：各存各的对话，互不影响，不算重复开"""
        fake = io.BytesIO(json.dumps({"port": self.port, "store": "/elsewhere/conversations.json"}).encode())
        with patch.object(web.urllib.request, "urlopen", return_value=fake):
            self.assertIsNone(web._running_instance())


if __name__ == "__main__":
    unittest.main()
