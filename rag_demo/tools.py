"""
工具层：给 Agent 用的"手"，一共 11 只，分四组。
  查（找）：search_docs 按意思找（RAG）｜ find_file 按名字找｜ search_in_file 在文件里按原话找
  查（看）：list_dir 列出文件夹里有什么｜ read_file 读取文件（文本 + docx / pdf / xlsx）
  知识库（只动索引，不动用户的文件）：index_folder 把文件夹原地加进知识库｜ remove_index 移除
  增删改（每次都要用户确认，定义在 file_tools.py）：
            create_folder 新建文件夹｜ write_file 新建/覆盖文件｜ move_path 移动/改名｜ delete_path 删除
"""
import os
import platform
import subprocess
from pathlib import Path

from langchain_core.tools import tool
from langchain_core.vectorstores import InMemoryVectorStore

from embeddings import embeddings
from file_tools import DOCS_DIR, ReadError, create_folder, delete_path, extract_text, list_dir, move_path, read_file, write_file
from safety import PROTECTED_INSIDE, is_hidden, resolve, within

DB_PATH = Path(__file__).parent / "db" / "vector_store.json"
_store = None  # 向量库只在第一次用到时加载一次


def get_store() -> InMemoryVectorStore:
    global _store
    if _store is None:
        if not DB_PATH.exists():
            raise FileNotFoundError("向量库还没建，请先运行 python ingest.py")
        _store = InMemoryVectorStore.load(str(DB_PATH), embeddings)
    return _store


def reload_store() -> None:
    """知识库重建后调用：丢掉旧的向量库，下次用到时重新从文件读"""
    global _store
    _store = None


# ─────────────── 工具 1：RAG，按意思找 ───────────────
@tool
def search_docs(query: str) -> str:
    """
    从知识库里按"意思"检索最相关的文档片段（RAG）。
    当用户说不出文件名、只能描述大意时使用，例如"吃饭补助是怎么规定的"、"年假有几天"。

    Args:
        query: 用来检索的关键词或问题，例如"年假有几天"、"出差住宿标准"
    """
    try:
        store = get_store()
    except FileNotFoundError:  # 向量库文件还不存在（比如刚换了一台电脑）：返回一句提示，不把报错甩给模型
        return f"知识库还没建：请先把 .md / .txt 文档放进 {DOCS_DIR}，再运行 python ingest.py"
    if not store.store:  # 空库：文档文件夹里一份文档都没有
        return f"知识库是空的（{DOCS_DIR} 里现在没有文档），查不到内容。先放文档进去，再运行 python ingest.py"
    hits = store.similarity_search(query, k=3)
    if not hits:
        return "知识库里没有找到相关内容"
    # 每段前面带上 [来源: xxx]，模型会据此在回答里标注出处
    return "\n\n".join(  # 带上 path：模型就能告诉你「这句话出自哪个文件、文件在哪」
        f"[来源: {h.metadata['source']} | 路径: {h.metadata.get('path', '未记录')} | 第{h.metadata['chunk_id']}块]\n{h.page_content}"
        for h in hits
    )


# ─────────────── 知识库管理：把自己电脑上的文件夹原地加进来 ───────────────
@tool
def index_folder(path: str) -> str:
    """
    把用户电脑上的一个文件夹（或单个文件）"原地"加进知识库：里面的 .md / .txt / .docx / .pdf / .xlsx
    会被读出来建索引，之后就能用 search_docs 按意思查到。不会复制、移动或修改用户的文件。
    当用户说"把这个文件夹加进知识库"、"索引一下 xx 文件夹"、"让我能按意思查这些文档"时使用。
    文件多（尤其是 pdf）时要花一些时间；隐藏文件、venv 这类依赖包目录会自动跳过。

    Args:
        path: 文件夹或文件的路径，例如 "~/Documents/笔记"
    """
    from ingest import add_source  # 放在函数里导入，避免和 file_tools.py 互相导入打转

    p = resolve(path)
    if not p.exists():
        return f"「{path}」不存在，没法加进知识库"
    if is_hidden(p):
        return f"「{p}」是隐藏文件或文件夹，按规则不碰"
    summary = add_source(p)
    reload_store()  # 旧的向量库作废，下次查的时候重新从文件读
    return summary


@tool
def remove_index(path: str) -> str:
    """
    把之前加进知识库的一个文件夹（或文件）移除：之后 search_docs 就查不到它的内容了。
    不会删除或修改用户的文件，只是不再索引它们。
    当用户说"把 xx 文件夹从知识库里移除"、"不用再索引这些文档了"时使用。

    Args:
        path: 之前加进知识库的文件夹或文件路径
    """
    from ingest import remove_source

    summary = remove_source(resolve(path))
    reload_store()
    return summary


# ─────────────── 工具 2：按名字找文件（Mac / Windows 自动适配） ───────────────
IS_WINDOWS = platform.system() == "Windows"
NOISE_DIRS = {"venv", "site-packages", "node_modules", "__pycache__"}  # 依赖包目录：里面成千上万个文件，搜出来只会把要找的淹没
# 搜文件时的"系统目录" = 系统保护区去掉 /Applications（用户会按名字找应用，比如"微信在哪"）。
# mdfind 搜「main」时前 20 条全是 /System 里的东西，用户自己的 main.py 根本排不进来，所以这些目录里的结果只在别处都找不到时才给
SYSTEM_ROOTS = [root for root in PROTECTED_INSIDE if root.name != "Applications"]
@tool
def find_file(keyword: str, folder: str = "") -> str:
    """
    在这台电脑上按文件名查找文件或文件夹（只看名字，不看内容），返回匹配的路径列表（最多 20 条）。
    当用户想找某个文件或文件夹在哪（比如"我那个报销单放哪了"）时使用。
    结果以用户自己的文件和应用程序为主；系统目录（/System、/Library、~/Library 等）里的结果，只在其他地方都找不到时才返回。

    Args:
        keyword: 文件名里包含的关键词，例如 "报销"、"resume.pdf"
        folder: 可选。只在某个文件夹里找，例如 "~/Desktop"；不传就找 Mac 的整台电脑 / Windows 的当前用户主文件夹
    """
    root = str(Path(folder).expanduser()) if folder else ""
    if IS_WINDOWS:
        # Windows 没有 mdfind，改用系统自带的 dir 命令：/s 连子文件夹一起找，/b 只输出路径，/a 包含隐藏文件
        cmd = ["cmd", "/c", "dir", "/s", "/b", "/a", os.path.join(root or str(Path.home()), f"*{keyword}*")]
        run_args = {"encoding": "oem", "errors": "ignore", "timeout": 60}  # dir 输出的是系统编码（中文 Windows 是 GBK）
    else:
        # Mac 用自带的 Spotlight 命令行搜索 mdfind：-name 表示按文件名匹配，-onlyin 限定在某个文件夹里找
        cmd = ["mdfind"] + (["-onlyin", root] if root else []) + ["-name", keyword]
        run_args = {"timeout": 10}
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, **run_args).stdout
    except subprocess.TimeoutExpired:
        return f"搜索超时，文件太多了。请用 folder 参数指定一个更小的文件夹再找"
    hits = [  # 隐藏的不给看；依赖包目录里的（venv 等）也不给看
        line for line in out.splitlines()
        if line.strip() and not is_hidden(Path(line)) and not any(part in NOISE_DIRS for part in Path(line).parts)
    ]
    if not hits:
        return f"没找到名字包含「{keyword}」的文件"
    ordinary = [line for line in hits if not any(within(Path(line), root) for root in SYSTEM_ROOTS)]
    return "\n".join((ordinary or hits)[:20])  # 系统目录以外有结果就只给这些；一个都没有才轮到系统目录里的


# ─────────────── 工具 3：在文件里翻内容 ───────────────
@tool
def search_in_file(path: str, keyword: str) -> str:
    """
    在指定的一个文本文件里按关键词查找内容，返回每处匹配前后各 80 个字。
    当用户已经知道文件在哪（或刚用 find_file 找到了），想知道里面关于某件事写了什么时使用。
    支持文本文件（.md .txt .py .csv .json 等）和 .docx / .pdf / .xlsx（后三类会先抽出文字再搜）；图片等不支持。

    Args:
        path: 文件的完整路径，例如 "/Users/me/Desktop/报销制度.md"
        keyword: 要找的内容关键词，例如 "餐补"
    """
    p = resolve(path)
    if not p.is_file():
        return f"文件不存在：{path}"
    if is_hidden(p):
        return "不读取隐藏文件（名字以点开头）"
    try:
        text = extract_text(p)  # 文本文件直接读；docx / pdf / xlsx 先抽文字。和 read_file 支持的范围永远一致
    except ReadError as e:
        return f"「{p.name}」{e}，没法按关键词搜"

    # 1. 找出关键词在全文里出现的每个位置
    positions, start = [], 0
    while True:
        i = text.find(keyword, start)
        if i < 0:
            break
        positions.append(i)
        start = i + len(keyword)
    if not positions:
        return f"「{p.name}」里没有出现「{keyword}」"

    # 2. 每处匹配截取前后各 80 个字；相邻两段有重叠就合并成一段，最多 5 段
    ranges = []  # 每段记成 [起点, 终点]
    for i in positions:
        s, e = max(0, i - 80), i + len(keyword) + 80
        if ranges and s < ranges[-1][1]:
            ranges[-1][1] = e  # 和上一段重叠：把上一段的终点往后延，合成一段
        else:
            ranges.append([s, e])
    snippets = [text[s:e].replace("\n", " ") for s, e in ranges[:5]]
    return f"「{p.name}」里出现「{keyword}」{len(positions)} 处：\n\n" + "\n\n……\n\n".join(snippets)


tools = [
    # 查：三种找法 + 两种看法（只读，直接执行）
    search_docs, find_file, search_in_file, list_dir, read_file,
    # 知识库：只动索引，不动用户的文件（直接执行）
    index_folder, remove_index,
    # 增删改：每次动手前都会先请用户确认
    create_folder, write_file, move_path, delete_path,
]
