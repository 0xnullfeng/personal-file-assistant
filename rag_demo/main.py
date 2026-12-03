"""
终端入口：交互式问答。
运行：python main.py
"""
import os
import platform

from agent import agent
from chat_core import run_turn
from loading import loading

if platform.system() == "Windows":
    os.system("")  # Windows 的老终端（cmd）默认不认识颜色转义码，执行这一句空命令后就认识了

try:
    import readline  # macOS / Linux 自带，用来修终端里的中文退格；Windows 没有这个模块
    readline.parse_and_bind("bind ^? ed-delete-prev-char")
    readline.parse_and_bind("bind ^H ed-delete-prev-char")
except ImportError:
    pass  # 在 Windows 上跳过：它的终端本身就支持中文退格


class DocChat:
    """多轮对话：self.messages 就是记事本，每轮把完整历史交给 agent。
    历史太长时只会把最近的部分发给模型（见 chat_core.run_turn），但记事本里一条不少"""

    def __init__(self):
        self.messages = []

    def send(self, user_input: str) -> tuple[str, list[str]]:
        """发送用户消息，返回 (最终回答, 本轮模型调用的工具列表)。这一轮出错时原样抛出，记事本保持发送前的样子"""
        result = run_turn(agent, self.messages, user_input)
        self.messages = result["history"]
        # 把这一轮调过的工具记下来，让我们"看见" Agent 干了什么
        calls = [f"{c['name']}  参数: {c['args']}" for c in result["calls"]]
        return result["answer"], calls

    def clear(self):
        self.messages = []


if __name__ == "__main__":
    print("=" * 50)
    print("个人文件助手 V0.2（LangChain + RAG + 文件增删改）")
    print("能做的：找文件、看内容、增删改（动手前会先问你）、按意思查知识库")
    print("输入你的问题；输入「清空」重新开始；输入「退出」或 q 结束")
    print("=" * 50)
    chat = DocChat()  # 只建一次，放在循环外面，多轮记忆才能累积
    while True:
        try:
            q = input("\n你的问题: ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\n再见！")
            break
        if not q:
            continue
        if q.lower() in {"退出", "q", "exit", "quit"}:
            print("再见！")
            break
        if q.lower() in {"清空", "新对话", "clear", "reset"}:
            chat.clear()
            print("已清空对话，重新开始")
            continue
        print()  # 先换行，让下面的内容从新的一行开始显示
        loading.start("思考中")  # 转圈圈，直到回答出来
        try:
            answer, calls = chat.send(q)
        except KeyboardInterrupt:  # 在"需要你确认"那一步按了 Ctrl+C
            print("\n已中断，再见！")
            break
        except Exception as e:  # 兜底：断网、密钥不对、被限流、步数超限……都不让程序直接崩掉
            print(f"这一轮出错了，没拿到回答：{e}")
            print("可以稍后再问一次；如果一直出错，输入「清空」重新开始。")
            continue
        finally:
            loading.stop()  # 不管成功、失败还是中断，都把动画停掉
        for c in calls:
            print(f"[调用工具] {c}")
        print(answer)
        print("-" * 50)
