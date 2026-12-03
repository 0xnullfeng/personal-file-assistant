"""
网页版入口：在本机开一个小服务，把 web/ 文件夹里的页面发给浏览器；页面上输入的问题，由它转交给 Agent。
同一个页面有两种打开方式（都要先 cd 到 rag_demo、激活 venv）：
  python web.py            用浏览器打开
  python web.py --float    桌面悬浮按钮：屏幕右侧常驻一个小圆钮，点它弹出 / 收起置顶的对话窗
终端版 main.py 不受影响，照常可用。

小服务只监听本机（127.0.0.1），别的电脑访问不到。页面和它之间的接口：
  POST /api/chat            发一句问题 → 回答 + 这一轮调用了哪些工具（要带 conversation：这句是发给哪段对话的）
  POST /api/cancel          让正在处理的这一轮停下
  POST /api/clear           清空当前这段对话
  GET  /api/history         页面刷新后，把当前对话 + 历史对话列表取回来
  POST /api/conversations         新建一段对话并切过去（模型从零开始记）
  POST /api/conversations/switch  切到某一段历史对话 {id}
  POST /api/conversations/delete  删掉某一段对话 {id}
  GET  /api/pending         取"等待你确认"的卡片 + 这一轮的工具进度（Agent 要改文件时会冒出来）
  POST /api/confirm         回答确认卡片：同意 / 取消
  GET  /api/settings        当前的模型设置（密钥只给看头尾）
  POST /api/settings        保存模型设置：写回 .env，马上生效
  POST /api/settings/test   保存前先试一下这组设置能不能连通
同一个程序文件夹同时只开一个：已经开着一个的话，再运行会直接提示并退出（两个一起开会互相覆盖对话记录）。
"""
import sys

if __name__ == "__main__":  # 放在最前面：下面导入 LangChain 要好几秒，先让用户知道程序已经在动
    print("正在启动…（要加载 LangChain，大约 6 秒）", flush=True)

import argparse
import json
import os
import threading
import time
import urllib.request
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

WEB_DIR = Path(__file__).parent / "web"  # 页面文件（index.html / style.css / app.js）都在这里
PREFERRED_PORT = 8765  # 先试这个端口；被别的程序占了就换一个空闲的
STORE_FILE = Path(__file__).parent / "data" / "conversations.json"  # 所有对话都记在这个文件里，重开程序还在
INSTANCE_FILE = Path(__file__).parent / "data" / "instance.json"  # 记着这个程序文件夹的网页版开在哪个端口


def _running_instance() -> dict | None:
    """有没有"同一个程序文件夹"的网页版已经在跑？有就返回它的信息（端口等），没有返回 None。
    先看 8765，再看上次记在 instance.json 里的端口；逐个问一句 /api/ping，对方答出"对话记录在同一个文件"才算"""
    ports = [PREFERRED_PORT]
    try:
        ports.append(int(json.loads(INSTANCE_FILE.read_text(encoding="utf-8"))["port"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass  # 还没记过（第一次运行）、或者文件坏了
    for port in dict.fromkeys(ports):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=1.5) as r:
                info = json.loads(r.read())
        except (OSError, ValueError):
            continue  # 这个端口上没人应、或者应的不是自己人
        if info.get("store") == str(STORE_FILE):
            return info
    return None


if __name__ == "__main__":  # 放在导入 LangChain 之前查：已经开着一个的话，不用白等好几秒
    _running = _running_instance()
    if _running:
        print(f"网页版已经开着一个了（端口 {_running['port']}），不再开第二个：两个一起开会互相覆盖对话记录。")
        print(f"直接用已经开着的那个：http://127.0.0.1:{_running['port']}")
        print("想换成悬浮按钮模式（--float）：先到那个窗口的终端按 Ctrl+C 停掉，再重新运行。")
        sys.exit(1)


from dotenv import set_key
from langchain_core.messages import messages_from_dict, messages_to_dict
from langchain_openai import ChatOpenAI

import safety
from agent import ENV_FILE, build_agent
from chat_core import TurnObserver, run_turn, text_of

CONFIRM_TIMEOUT = 600  # 确认卡片最多等 10 分钟，一直没人点就按"取消"算
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml"}
NEW_TITLE = "新对话"  # 一段对话还没提问时的标题；提了第一句就换成那句问题

# ─────────────── 悬浮按钮（--float）的位置：都在当前屏幕"能放窗口"的区域里（去掉菜单栏和 Dock） ───────────────
BALL_SIZE = 60  # 小圆钮窗口的边长（正方形里画一个圆）
EDGE = 14  # 小圆钮离屏幕右边缘、离对话窗的距离
CHAT_W, CHAT_H = 460, 640  # 对话窗的宽、高（不含系统标题栏）
TITLE_H = 28  # 系统标题栏的高度，算对话窗别超出屏幕时要用

floating = None  # 悬浮模式下是一个 Floating 对象（见下面）；浏览器模式下一直是 None


def _new_conversation() -> dict:
    """一段新对话：messages 给模型看（完整历史），turns 给页面看，title 先叫「新对话」"""
    return {"id": uuid.uuid4().hex[:12], "title": NEW_TITLE, "updated": time.time(), "messages": [], "turns": []}


def _load_conversations() -> list[dict]:
    """把上次保存的对话读回来。文件不存在（第一次用）、读不了或坏了，就当没有"""
    try:
        items = json.loads(STORE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    for item in items:
        try:
            item["messages"] = messages_from_dict(item.get("messages", []))
        except Exception:
            item["messages"] = []  # 消息还原不了：页面上的记录还在，只是模型不记得这段了
    return items


class WebChat:
    """网页版的"记事本"（和终端版 main.py 的 DocChat 同一个思路），管着多段对话：
    每段各有一份完整历史，模型每次只看"当前这段"。所有对话都落在 STORE_FILE 里，重开程序还在。
    多段对话共用同一个 Agent（它自己不记东西，记忆全靠每次把 messages 传给它）"""

    def __init__(self):
        self.lock = threading.Lock()  # 同一时间只处理一句话：Agent 正在干活（可能正在等确认）时，别的问题先挡在门外
        self.agent = build_agent()
        self.conversations = _load_conversations() or [_new_conversation()]  # 一段都没有就先建一段空的
        self.current_id = max(self.conversations, key=lambda c: c["updated"])["id"]  # 打开时停在最近聊过的那段
        self._cancel = threading.Event()  # "停止"按钮的开关；send() 每轮开始时换一个新的

    @property
    def current(self) -> dict:
        """当前这段对话"""
        return next(c for c in self.conversations if c["id"] == self.current_id)

    def rebuild(self) -> None:
        """换了模型之后调用：用新设置重建 Agent。之前聊过的内容原样保留"""
        self.agent = build_agent()

    def send(self, text: str) -> dict:
        """回答一句话（记在当前这段对话里）。返回这一轮的记录：出错了带 error，被用户点了停止带 stopped"""
        conv = self.current
        turn = {"question": text, "calls": [], "answer": "", "error": ""}
        if conv["title"] == NEW_TITLE:
            conv["title"] = " ".join(text.split())[:30]  # 标题 = 第一句问题（换行压成空格，最多 30 字）
        self._cancel = threading.Event()
        try:
            result = run_turn(self.agent, conv["messages"], text,
                              observer=TurnObserver(cancel=self._cancel, on_change=_note_progress))
        except Exception as e:  # 断网、密钥不对、被限流、步数超限……都不让小服务崩掉
            turn["error"] = str(e) or type(e).__name__
            conv["turns"].append(turn)
            self.save()
            return turn
        conv["messages"] = result["history"]  # 出错时走不到这里：记事本里不会留下一条没有回答的问题
        turn["calls"] = result["calls"]
        turn["answer"] = result["answer"]
        turn["tokens"] = result["usage"]["total_tokens"]
        turn["trimmed"] = result["trimmed"]
        turn["stopped"] = result["stopped"]
        turn["late_stop"] = result["late_stop"]
        conv["turns"].append(turn)
        conv["updated"] = time.time()
        self.save()
        return turn

    def cancel(self) -> None:
        """用户点了"停止"：这一轮会在下一个工具 / 模型调用开始前停下（正在跑的那个工具会先跑完）"""
        self._cancel.set()

    def clear(self) -> None:
        """清空当前这段对话：模型和页面都从头开始，标题改回"新对话"（还是同一段，id 不变）"""
        conv = self.current
        conv.update(messages=[], turns=[], title=NEW_TITLE)
        self.save()

    def new_conversation(self) -> None:
        """新建一段空对话并切过去"""
        conv = _new_conversation()
        self.conversations.append(conv)
        self.current_id = conv["id"]
        self.save()

    def switch(self, conv_id: str) -> str | None:
        """切到某一段对话。找不到就返回一句错误，成功返回 None"""
        if not any(c["id"] == conv_id for c in self.conversations):
            return "这段对话已经不在了"
        self.current_id = conv_id

    def delete(self, conv_id: str) -> str | None:
        """删掉某一段对话。删的要是当前这段，就切到剩下的里最近聊过的一段；删光了就自动建一段新的"""
        rest = [c for c in self.conversations if c["id"] != conv_id]
        if len(rest) == len(self.conversations):
            return "这段对话已经不在了"
        if not rest:
            rest = [_new_conversation()]
        self.conversations = rest
        if self.current_id == conv_id:
            self.current_id = max(rest, key=lambda c: c["updated"])["id"]
        self.save()

    def save(self) -> None:
        """把所有对话写进文件：先写到临时文件，写好再替换，中途断了也不会留下半个文件"""
        STORE_FILE.parent.mkdir(parents=True, exist_ok=True)  # 刚 clone 下来时还没有 data/ 文件夹
        data = [{**c, "messages": messages_to_dict(c["messages"])} for c in self.conversations]
        tmp = STORE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
        os.replace(tmp, STORE_FILE)

    def view(self) -> dict:
        """给页面的概况：当前对话的轮次 + 全部对话的列表（最近聊过的排最前）"""
        cur = self.current
        newest_first = sorted(self.conversations, key=lambda c: c["updated"], reverse=True)
        return {
            "turns": list(cur["turns"]), "busy": self.lock.locked(), "current": cur["id"],
            "conversations": [{"id": c["id"], "title": c["title"], "updated": c["updated"], "count": len(c["turns"])}
                              for c in newest_first],
        }


chat = WebChat()


# ─────────────── "需要你确认"的卡片 + 这一轮的工具进度：Agent 那边放进来，页面这边取走 ───────────────
_cond = threading.Condition()  # 值班铃：来了新的确认卡片、工具进度变了、或者某一轮处理完了，就摇一下，叫醒正在等的页面
_pending = {}  # 正在等用户确认的卡片：id → {"card": 卡片内容, "event": 等用户回答的开关, "ok": 用户的回答}
_progress = []  # 当前这一轮的工具进度快照：[{name, args, status}]，只在这一轮处理期间有内容


def _note_progress(calls: list) -> None:
    """Agent 每开始 / 结束一个工具，TurnObserver 就调到这里一次（跑在 Agent 的线程里）：
    存一份进度快照（之后只读这份，不再碰 Agent 那边的列表），叫醒正在等的页面"""
    with _cond:
        _progress[:] = [dict(c) for c in calls]
        _cond.notify_all()


def web_confirm(action: str, lines: list[str], effect: str, risky: bool) -> bool:
    """网页版的"请用户确认"（safety.confirm 在网页模式下走这里）：
    把卡片登记到 _pending 等页面来取，然后原地等用户点按钮；超过 CONFIRM_TIMEOUT 没人点按"取消"算"""
    card = {"id": str(time.time_ns()), "action": action, "lines": lines, "effect": effect, "risky": risky}
    item = {"card": card, "event": threading.Event(), "ok": False}
    with _cond:
        _pending[card["id"]] = item
        _cond.notify_all()  # 告诉正在等的页面：来新卡片了
    if floating is not None:
        floating.notify("confirm")  # 对话窗要是收着，让悬浮按钮换成"！"提醒
    answered = item["event"].wait(CONFIRM_TIMEOUT)  # 原地等，直到页面把用户的回答送回来
    with _cond:
        _pending.pop(card["id"], None)
        _cond.notify_all()
    return answered and item["ok"]


# ─────────────── 模型设置 ───────────────
def _mask(key: str) -> str:
    """密钥只露头和尾，例如 sk-ab…9f2e"""
    return f"{key[:5]}…{key[-4:]}" if len(key) > 12 else ("****" if key else "")


def settings_view() -> dict:
    """给页面看的当前设置：密钥只给看头尾"""
    key = os.getenv("DEEPSEEK_API_KEY", "")
    return {
        "model": os.getenv("DEEPSEEK_MODEL", ""),
        "base_url": os.getenv("DEEPSEEK_BASE_URL", ""),
        "key_masked": _mask(key),
        "env_file": str(ENV_FILE),
    }


def save_settings(model: str, base_url: str, api_key: str) -> None:
    """保存：写回 .env（终端版下次启动也用新模型）→ 更新环境变量 → 用新模型重建 Agent"""
    for name, value in (("DEEPSEEK_MODEL", model), ("DEEPSEEK_BASE_URL", base_url), ("DEEPSEEK_API_KEY", api_key)):
        if value:  # 密钥留空表示"不修改"
            set_key(ENV_FILE, name, value)  # 只改这一项，文件里其他内容原样保留
            os.environ[name] = value
    chat.rebuild()


def test_settings(model: str, base_url: str, api_key: str) -> dict:
    """试一下这组设置能不能连通：用它们临时建一个模型，问一句很短的话"""
    try:
        llm = ChatOpenAI(model=model, base_url=base_url or None, api_key=api_key or os.getenv("DEEPSEEK_API_KEY"),
                         temperature=0, timeout=20, max_retries=0)
        reply = text_of(llm.invoke("请只回复两个字：收到").content)
        return {"ok": True, "reply": reply}
    except Exception as e:
        return {"ok": False, "error": " ".join(str(e).split())[:300]}  # 报错压成一行，最多 300 字


# ─────────────── 小服务 ───────────────
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # 用长连接：页面反复查询时不用每次都重新握手

    def log_message(self, fmt, *args):  # 默认每来一个请求就往终端打一行，太吵；这里静音
        pass

    # ---------- 路由 ----------
    def do_GET(self):
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            return self._static(path)
        if not self._trusted():
            return self._json(403, {"error": "只接受本机页面发来的请求"})
        if path == "/api/ping":
            return self._json(200, {"port": self.server.server_port, "pid": os.getpid(), "store": str(STORE_FILE)})
        if path == "/api/history":
            return self._json(200, chat.view())
        if path == "/api/pending":
            return self._pending()
        if path == "/api/settings":
            return self._json(200, settings_view())
        self._json(404, {"error": "没有这个接口"})

    def do_POST(self):
        path = urlsplit(self.path).path
        if not self._trusted():
            return self._json(403, {"error": "只接受本机页面发来的请求"})
        if self.headers.get_content_type() != "application/json":
            return self._json(400, {"error": "只接受 JSON"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        except ValueError:
            return self._json(400, {"error": "请求内容不是合法的 JSON"})
        if path == "/api/chat":
            return self._chat(body)
        if path == "/api/cancel":
            return self._cancel()
        if path == "/api/clear":
            return self._locked(chat.clear, "还在处理中，等这一轮结束再清空")
        if path == "/api/conversations":
            return self._locked(chat.new_conversation, "还在处理中，等这一轮结束再新建")
        if path == "/api/conversations/switch":
            return self._locked(lambda: chat.switch(str(body.get("id", ""))), "还在处理中，等这一轮结束再切换")
        if path == "/api/conversations/delete":
            return self._locked(lambda: chat.delete(str(body.get("id", ""))), "还在处理中，等这一轮结束再删除")
        if path == "/api/confirm":
            return self._confirm(body)
        if path == "/api/settings":
            return self._save(body)
        if path == "/api/settings/test":
            return self._json(200, test_settings(str(body.get("model", "")).strip(), str(body.get("base_url", "")).strip(),
                                                 str(body.get("api_key", "")).strip()))
        self._json(404, {"error": "没有这个接口"})

    # ---------- 各个接口 ----------
    def _chat(self, body):
        text = str(body.get("message", "")).strip()
        if not text:
            return self._json(400, {"error": "问题是空的"})
        if not chat.lock.acquire(blocking=False):  # 上一轮还没结束（可能正在等你点确认）
            return self._json(409, {"error": "上一轮还在处理中，请等它结束"})
        asked = str(body.get("conversation") or "")  # 这个窗口以为自己所在的那段对话
        if asked and asked != chat.current_id:  # 同一个页面开了两个窗口：另一个窗口已经切到别的对话了
            chat.lock.release()
            # 这句话不能记到别的对话里去。不发，并把"现在到底是哪段对话"告诉页面，让它跟着刷新
            return self._json(409, {"error": "当前对话已经被切换，这句话没有发送", **chat.view()})
        try:
            turn = chat.send(text)
        finally:
            chat.lock.release()
            with _cond:
                _progress.clear()  # 这一轮结束了，进度条收起来
                _cond.notify_all()  # 告诉正在等的页面：这一轮结束了
            if floating is not None:
                floating.notify("answer")  # 对话窗要是收着，让悬浮按钮换个图标提醒"答完了"
        self._json(200, {"turn": turn, **chat.view()})  # 顺带上最新的对话列表：标题、轮数可能变了

    def _cancel(self):
        """用户点了"停止"：让这一轮在下一个工具 / 模型调用开始前停下；正等用户点确认的卡片一律按"取消"放行，
        免得 Agent 卡在确认上。Agent 没在处理时点停止也没有副作用"""
        chat.cancel()
        with _cond:
            for item in _pending.values():
                if not item["event"].is_set():
                    item["ok"] = False
                    item["event"].set()
            _cond.notify_all()
        self._json(200, {"ok": True})

    def _locked(self, action, busy_msg: str):
        """清空 / 新建 / 切换 / 删除对话的统一检查：Agent 正在干活就拒绝（409）；
        没在干活就执行 action——它返回一句错误（比如"这段对话已经不在了"）就回 404，否则回最新的概况"""
        if not chat.lock.acquire(blocking=False):
            return self._json(409, {"error": busy_msg})
        try:
            error = action()
        finally:
            chat.lock.release()
        if error:
            return self._json(404, {"error": error})
        self._json(200, chat.view())

    def _pending(self):
        """取等待确认的卡片 + 这一轮的工具进度。最多等 wait 秒：期间来了新卡片、工具进度变了、或这一轮处理完了，就立刻返回"""
        try:
            wait = min(float(parse_qs(urlsplit(self.path).query).get("wait", ["0"])[0]), 20)
        except ValueError:
            wait = 0
        with _cond:
            if not _pending and chat.lock.locked():
                _cond.wait(wait)
            cards = [item["card"] for item in _pending.values()]
            progress = [dict(c) for c in _progress]
            busy = chat.lock.locked()
        self._json(200, {"pending": cards, "busy": busy, "progress": progress})

    def _confirm(self, body):
        with _cond:
            item = _pending.get(str(body.get("id", "")))
            if item is None:
                return self._json(404, {"error": "这张确认卡片已经不在了"})
            item["ok"] = bool(body.get("ok"))
            item["event"].set()  # 通知 Agent 那边：用户答了，继续
        self._json(200, {"ok": True})

    def _save(self, body):
        model, base_url = str(body.get("model", "")).strip(), str(body.get("base_url", "")).strip()
        if not model or not base_url:
            return self._json(400, {"error": "模型名和接口地址都要填"})
        save_settings(model, base_url, str(body.get("api_key", "")).strip())
        self._json(200, settings_view())

    # ---------- 底层：发回应答 ----------
    def _trusted(self) -> bool:
        """只认本机页面发来的请求。浏览器里打开的别的网页理论上也能访问 127.0.0.1，
        所以要挡一下——不然它们就能替你点"确认"、改你的模型设置"""
        port = self.server.server_port
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return False
        origin = self.headers.get("Origin")  # 页面自己发的请求会带上这个，值是页面自己的地址
        return origin is None or origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")

    def _static(self, path):
        rel = "index.html" if path == "/" else path.lstrip("/")
        file = (WEB_DIR / rel).resolve()
        if not file.is_relative_to(WEB_DIR.resolve()) or not file.is_file():  # 顺手挡住 ../ 这种越界路径
            return self._send(404, "text/plain; charset=utf-8", "没有这个页面".encode())
        self._send(200, CONTENT_TYPES.get(file.suffix, "application/octet-stream"), file.read_bytes())

    def _json(self, status, obj):
        self._send(status, "application/json; charset=utf-8", json.dumps(obj, ensure_ascii=False).encode())

    def _send(self, status, ctype, data):
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")  # 页面文件不做缓存，改了刷新就是新的
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # 页面在送回答之前被关掉了，不用管


def make_server() -> ThreadingHTTPServer:
    for port in (PREFERRED_PORT, 0):  # 0 表示"随便给我一个空闲端口"
        try:
            return ThreadingHTTPServer(("127.0.0.1", port), Handler)  # 只监听本机
        except OSError:
            continue  # 8765 被别的程序占了，换一个空闲端口
    raise OSError("找不到能用的端口")


def _visible_area() -> tuple[int, int, int, int]:
    """当前这块屏幕上能放窗口的那块区域（去掉顶上的菜单栏、底下的 Dock）：(左边, 上边, 宽, 高)。
    坐标从这块屏幕的左上角开始数，和 pywebview 的 x / y 是同一个算法。
    用 mainScreen（键盘焦点所在的那块屏）而不是固定第 1 块：pywebview 建窗口时就是以它为基准，接两个显示器时两边要对得上"""
    from AppKit import NSScreen  # pywebview 在 mac 上自带的库，不用另外装
    full, visible = NSScreen.mainScreen().frame(), NSScreen.mainScreen().visibleFrame()
    return (int(visible.origin.x - full.origin.x),
            int(full.size.height - (visible.origin.y - full.origin.y) - visible.size.height),
            int(visible.size.width), int(visible.size.height))


class Floating:
    """桌面悬浮按钮（--float）：屏幕上常驻一个小圆钮，由它负责弹出 / 收起对话窗。
    小圆钮的页面（ball.html）里点一下，pywebview 会调到这里的 toggle()；点它右上角的 × 调 quit()"""

    def __init__(self, url: str):
        self.url = url
        self.ball = None  # 小圆钮的窗口
        self.chat = None  # 对话窗
        self.open = True  # 对话窗现在露在外面吗
        self.quitting = False  # 整个程序正在退出：这时对话窗的"关闭"不再变成"收起"

    def start(self) -> None:
        """建好两个窗口，然后停在窗口循环里（阻塞），直到退出"""
        import webview  # pip 装的包叫 pywebview，导入时叫 webview
        left, top, width, height = _visible_area()
        ball_x, ball_y = left + width - BALL_SIZE - EDGE, top + (height - BALL_SIZE) // 2  # 右边缘、上下居中
        chat_x = max(left, ball_x - EDGE - CHAT_W)  # 对话窗贴着小圆钮的左边
        chat_y = min(max(top, ball_y + BALL_SIZE // 2 - CHAT_H // 2), top + height - CHAT_H - TITLE_H)
        area = f"{left},{top},{width},{height}"  # 告诉小圆钮页面：能拖动的范围
        at = f"{ball_x},{ball_y}"  # 以及它一开始的位置（之后拖到哪，页面自己记着）

        # frameless = 没有标题栏；transparent = 窗口背景透明，只显示页面里画的那个圆
        self.ball = webview.create_window(
            "个人文件助手", f"{self.url}/ball.html?area={area}&at={at}", js_api=self,
            width=BALL_SIZE, height=BALL_SIZE, x=ball_x, y=ball_y, min_size=(BALL_SIZE, BALL_SIZE),
            resizable=False, frameless=True, transparent=True, easy_drag=False, on_top=True, background_color="#000000")
        self.chat = webview.create_window(
            "个人文件助手", self.url, width=CHAT_W, height=CHAT_H, x=chat_x, y=chat_y,
            on_top=True, frameless=False, text_select=True, background_color="#f5f1e8")
        self.ball.events.closing += self._on_ball_closing
        self.chat.events.closing += self._on_chat_closing
        webview.start()

    def toggle(self) -> dict:
        """小圆钮被点了一下：对话窗露着就收起，收着就弹出"""
        if self.quitting:
            return {"open": False}
        if self.open:
            self.chat.hide()  # 只是藏起来，页面、聊天记录都还在
        else:
            self.chat.show()
        self.open = not self.open
        return {"open": self.open}

    def quit(self) -> None:
        """小圆钮右上角的 × 被点了：两个窗口都关掉，窗口循环随之结束"""
        self.quitting = True
        self.chat.destroy()
        self.ball.destroy()
        # 这个方法跑在 pywebview 的"传话线程"里：它调用完还要回到小圆钮页面回执一声，可窗口都关了，
        # 回执永远送不出去，线程会一直干等，程序也跟着退不干净。把自己标成"后台线程"，程序收尾时就不再等它
        threading.current_thread().daemon = True

    def notify(self, kind: str) -> None:
        """对话窗收着的时候，Agent 那边有了新情况，让小圆钮换个图标提醒。
        kind = "confirm"（等你确认）或 "answer"（这一轮答完了）"""
        if self.open:
            return
        self._tell_ball(badge=kind)

    def _on_chat_closing(self):
        """点了对话窗的红色关闭按钮：不真的关（真关了程序就退出了），只是收起来，小圆钮还留在屏幕上"""
        if self.quitting:
            return None  # 整个程序在退出：放行
        self.chat.hide()
        self.open = False
        self._tell_ball(open=False, badge="confirm" if _pending else None)
        return False  # 返回 False = 取消这次"关闭"

    def _on_ball_closing(self):
        """Cmd+Q 或菜单里的"退出"：pywebview 会逐个窗口问"能关吗"，小圆钮是最先建的、最先被问到。
        在这里记下"要退出了"，轮到对话窗时它就不拦着了"""
        self.quitting = True

    def _tell_ball(self, **state) -> None:
        """把状态告诉小圆钮的页面（页面里的 ballState 函数负责换图标）。
        另起一个线程去说："往页面里送脚本"要等窗口的主线程来执行，而这个方法自己就可能在主线程里被调用，干等会死锁"""
        if self.ball is None:
            return

        def run():
            try:
                self.ball.evaluate_js(f"window.ballState && window.ballState({json.dumps(state)})")
            except Exception:
                pass  # 小圆钮还没加载好、或者已经关了：这次提醒丢了，不影响正事

        threading.Thread(target=run, daemon=True).start()


def main():
    global floating
    parser = argparse.ArgumentParser(description="个人文件助手 · 网页版")
    parser.add_argument("--float", action="store_true", help="桌面悬浮按钮：屏幕上常驻一个小圆钮，点它弹出 / 收起置顶的对话窗")
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器，只打印页面地址")
    args = parser.parse_args()

    safety.set_confirmer(web_confirm)  # 从这一刻起，Agent 要改文件时的"请确认"都发到页面上

    server = make_server()
    url = f"http://127.0.0.1:{server.server_port}"
    INSTANCE_FILE.parent.mkdir(parents=True, exist_ok=True)
    INSTANCE_FILE.write_text(json.dumps({"port": server.server_port, "pid": os.getpid()}), encoding="utf-8")  # 下次启动时靠它认出"已经开着一个"
    threading.Thread(target=server.serve_forever, daemon=True).start()  # 小服务放到后台线程跑，主线程留着开窗口
    print("=" * 50)
    print("个人文件助手 · " + ("悬浮按钮" if args.float else "网页版"))
    print(f"页面地址：{url}   （只有本机能访问）")
    print(f"历史对话：{len(chat.conversations)} 段，记在 {STORE_FILE}")
    if args.float:
        print("屏幕右侧中间有一个小圆钮：点一下弹出 / 收起对话窗，按住可以拖到别处")
        print("退出：鼠标移到小圆钮上，点它右上角的 ×；或者在终端按 Ctrl+C")
    else:
        print("关掉窗口、或在终端按 Ctrl+C 停止")
    print("=" * 50, flush=True)

    if args.float:
        floating = Floating(url)
        try:
            try:
                floating.start()  # 阻塞在这里，直到退出
            except ImportError:
                sys.exit("没装 pywebview，开不了悬浮窗。先运行：pip install pywebview")
        except KeyboardInterrupt:
            print("\n已停止")
        server.shutdown()
    else:
        if not args.no_open:
            webbrowser.open(url)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            print("\n已停止")
            server.shutdown()


if __name__ == "__main__":
    main()
