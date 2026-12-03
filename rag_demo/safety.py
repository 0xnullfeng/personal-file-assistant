"""
安全层：所有会"增删改"的工具，动手之前都要先过这里的两道关。
  第 1 关 check_path：这个路径能动吗？隐藏文件、系统目录、助手自己的程序文件夹直接拒绝，连问都不问。
  第 2 关 confirm ：把要做的事摆给用户看，输入 y 才放行。
范围：整台电脑的文件和文件夹都能动，只有三类不碰——名字以点开头的隐藏文件/文件夹、系统目录（见下面的保护区）、
助手自己的程序文件夹（OWN_DIR，防止助手改坏自己；只有里面的知识库文件夹 data/docs 可以动）。
"""
import os
import platform
import sys
from pathlib import Path

from loading import loading


def _protected_roots() -> tuple[list[Path], list[Path]]:
    """系统保护区，分两档（除此之外整台电脑都能动）：
    inside —— 文件夹本身和里面的东西都不许改：系统和软件自己的东西
    itself —— 这几个文件夹「本身」不许动，但里面的东西可以动：根目录、所有用户的家、你自己的家"""
    home = Path.home().resolve()
    if platform.system() == "Windows":
        inside = [Path(os.environ.get(name, default)) for name, default in (
            ("SystemRoot", r"C:\Windows"),
            ("ProgramFiles", r"C:\Program Files"),
            ("ProgramFiles(x86)", r"C:\Program Files (x86)"),
            ("ProgramData", r"C:\ProgramData"),
        )]
        return [*inside, home / "AppData"], [Path(home.anchor), home.parent, home]
    inside = [Path(p) for p in ("/System", "/Library", "/Applications", "/usr", "/bin", "/sbin", "/private", "/opt")]
    return [*inside, home / "Library"], [Path("/"), Path("/Users"), Path("/Volumes"), home]


# 系统保护区（不许改，读不受影响）。想放开哪一项，从上面的列表里删掉即可
PROTECTED_INSIDE, PROTECTED_ITSELF = _protected_roots()

OWN_DIR = Path(__file__).resolve().parent  # 助手自己的程序文件夹（rag_demo/）：代码、向量库、对话记录、留痕日志都在这里
OWN_DOCS_DIR = OWN_DIR / "data" / "docs"   # 例外：知识库文件夹。用户会让助手往这里存文档、改文档、删文档


class SafetyError(Exception):
    """路径不合规。工具会接住它，变成一句提示返回给模型，模型再如实告诉用户。"""


def resolve(path: str) -> Path:
    """把 "~" 展开成真实路径，并规范化（去掉多余的 ../ 和 ./）"""
    return Path(path).expanduser().resolve()


def is_hidden(path: Path) -> bool:
    """路径里任何一级名字以点开头，就算隐藏文件/文件夹（比如 .env、.git、.ssh），一律不碰"""
    return any(part.startswith(".") for part in path.parts)


def _same(a: Path, b: Path) -> bool:
    """两个路径是不是同一个位置。比较前统一转成小写：Mac / Windows 的文件名不分大小写，
    /APPLICATIONS 和 /Applications 是同一个文件夹，而 Path.resolve() 不会把大小写改回来——
    不统一的话，把路径写成大写就能绕过保护区"""
    return str(a).casefold() == str(b).casefold()


def within(path: Path, root: Path) -> bool:
    """path 是 root 本身，或者在 root 里面（不分大小写）"""
    return _same(path, root) or any(_same(parent, root) for parent in path.parents)


def check_path(path: str) -> Path:
    """第 1 关：不是隐藏文件、不在系统保护区、不在助手自己的程序文件夹里，才放行。通过则返回规范化后的 Path，不通过抛 SafetyError"""
    p = resolve(path)
    if is_hidden(p):
        raise SafetyError(f"「{p}」是隐藏文件或文件夹，按规则不碰")
    for root in PROTECTED_INSIDE:
        if within(p, root):
            raise SafetyError(f"「{p}」在系统目录 {root} 里，按规则不碰（系统和软件自己的东西不改）")
    if any(_same(p, root) for root in PROTECTED_ITSELF):
        raise SafetyError(f"不能对「{p}」这个文件夹本身操作，只能动它里面的东西")
    if within(p, OWN_DIR) and not within(p, OWN_DOCS_DIR):
        raise SafetyError(f"「{p}」在助手自己的程序文件夹 {OWN_DIR} 里，按规则不碰（防止助手改坏自己；只有知识库文件夹 data/docs 里的可以动）")
    return p


def describe(path: str) -> str:
    """给人看的一行路径说明：标出是文件还是文件夹、大小或里面有几项；还不存在的也标出来"""
    p = resolve(path)
    if not p.exists():
        return f"{p}  （现在还不存在）"
    if p.is_dir():
        n = sum(1 for _ in p.iterdir())
        return f"{p}  （文件夹，含 {n} 项）"
    size = p.stat().st_size
    unit = f"{size / 1024:.1f} KB" if size >= 1024 else f"{size} B"
    return f"{p}  （文件，{unit}）"


# 终端配色：柔和的灰蓝做标题和边框，琥珀色只用来提醒"不易撤销"的操作，不用刺眼的红色。
# 输出不是打到屏幕上（比如被重定向到文件）时，自动去掉所有颜色码。
_IS_TTY = sys.stdout.isatty()
_SOFT_BLUE = "38;5;110"
_GRAY = "38;5;245"
_AMBER = "38;5;179"


def _c(color: str, text: str) -> str:
    return f"\033[{color}m{text}\033[0m" if _IS_TTY else text


# "请用户确认"的方式。默认是 None —— 在终端里用下面 confirm() 里的 input() 问。
# 网页版（web.py）启动时会用 set_confirmer 换成"把卡片发到页面上，等用户点按钮"
_confirmer = None


def set_confirmer(fn) -> None:
    """换一种"请用户确认"的方式。fn(action, lines, effect, risky) 返回 True 表示同意"""
    global _confirmer
    _confirmer = fn


def confirm(action: str, lines: list[str], effect: str, risky: bool = False) -> bool:
    """第 2 关：把要做的事摆给用户看。用户同意返回 True（放行），不同意返回 False（取消）。
    终端里是输入 y；网页版换成在页面上点按钮（见上面的 set_confirmer）"""
    if _confirmer is not None:
        return _confirmer(action, lines, effect, risky)
    was_spinning = loading.stop()  # 先停掉转圈动画，免得把下面的卡片搅乱
    title_color = _AMBER if risky else _SOFT_BLUE
    print()
    print(_c(title_color, f"┌── 需要你确认：{action} " + "─" * 24))
    for line in lines:
        print(_c(_GRAY, f"│ {line}"))
    print(_c(_GRAY, "│"))
    print(_c(_GRAY, f"│ 后果：{effect}"))
    print(_c(title_color, "└" + "─" * 48))
    try:
        answer = input("输入 y 确认，直接回车取消：").strip().lower()
    except EOFError:  # 没有输入来源了（比如输入被重定向且已读完），一律当作取消
        print()
        answer = ""
    if was_spinning:
        loading.start("继续处理")  # 用户答完了，接着转，直到最终回答出来
    return answer == "y"
