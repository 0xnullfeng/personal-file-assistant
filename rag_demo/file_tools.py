"""
文件工具：对文件/文件夹做「增删改查」。
  查（只读，直接执行）：
    list_dir      —— 列出文件夹里有什么
    read_file     —— 读取文件（文本 + docx / pdf / xlsx）
  增删改（每次先过 safety.py 的两道关，用户输入 y 才动手，结果记到 logs/audit.log）：
    create_folder —— 新建文件夹
    write_file    —— 新建 / 覆盖文本文件（覆盖前自动备份）
    move_path     —— 移动 / 改名
    delete_path   —— 删除（实际是移到废纸篓，可还原）
"""
import shutil
from datetime import datetime
from pathlib import Path

from langchain_core.tools import tool
from send2trash import send2trash

from safety import SafetyError, check_path, confirm, describe, is_hidden, resolve

BASE_DIR = Path(__file__).parent
DOCS_DIR = BASE_DIR / "data" / "docs"  # 知识库文件夹：这里面的文档变了，向量库要重建
BACKUP_DIR = BASE_DIR / "backup"       # 被覆盖文件的后备存放处
LOG_FILE = BASE_DIR / "logs" / "audit.log"  # 留痕：每一次"增删改"的尝试都记一行（含被拒绝、被取消的）
TEXT_SUFFIXES = {".md", ".txt", ".csv", ".json", ".py", ".log"}
MAX_FILE_SIZE = 10 * 1024 * 1024  # 超过 10MB 的文本文件不读
OFFICE_MAX_SIZE = 50 * 1024 * 1024  # docx / pdf / xlsx 放宽到 50MB（带图片的 PDF 很容易超过 10MB）
MAX_EXTRACT_CHARS = 200_000  # 从表格里最多抽这么多字，免得几万行的 xlsx 把上下文撑爆


# ─────────────── 把文件读成纯文字：read_file 和 search_in_file 共用 ───────────────
class ReadError(Exception):
    """这个文件读不了（太大、是图片/压缩包、或者抽取时出错）。带着原因，工具会把它变成一句提示"""


def _docx_text(p: Path) -> str:
    from docx import Document  # 三个库都在函数里导入：用不到 docx / pdf / xlsx 时，启动不用等它们
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(str(p))
    lines = []
    for child in doc.element.body.iterchildren():  # 按正文里出现的先后顺序走，段落和表格穿插着来
        if child.tag.endswith("}p"):
            lines.append(Paragraph(child, doc).text)
        elif child.tag.endswith("}tbl"):
            lines.extend(" | ".join(c.text.strip() for c in row.cells) for row in Table(child, doc).rows)
    return "\n".join(lines)


def _pdf_text(p: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(p))
    if reader.is_encrypted:  # 加了密码的 PDF：空密码能解开就解，解不开的话下面抽出来的就是空的
        reader.decrypt("")
    return "\n\n".join(f"（第 {i} 页）\n{page.extract_text() or ''}" for i, page in enumerate(reader.pages, 1))


def _xlsx_text(p: Path) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(str(p), read_only=True, data_only=True)  # data_only：公式的格子取算好的结果，而不是公式本身
    lines = []
    for sheet in wb.worksheets:
        lines.append(f"## 工作表：{sheet.title}")
        for row in sheet.iter_rows(values_only=True):
            while row and row[-1] is None:  # 去掉这一行末尾的空格子
                row = row[:-1]
            if any(v is not None and str(v).strip() for v in row):
                lines.append(" | ".join("" if v is None else str(v) for v in row))
        if sum(len(x) for x in lines) > MAX_EXTRACT_CHARS:  # 表格太大就到此为止
            lines.append("……（表格太大，后面的行没有读取）")
            break
    wb.close()
    return "\n".join(lines)


EXTRACTORS = {".docx": _docx_text, ".pdf": _pdf_text, ".xlsx": _xlsx_text}  # 后缀 → 负责抽文字的函数


def extract_text(p: Path) -> str:
    """把文件读成纯文字。docx / pdf / xlsx 先抽文字，普通文本文件直接读；读不了就抛 ReadError"""
    extractor = EXTRACTORS.get(p.suffix.lower())
    limit = OFFICE_MAX_SIZE if extractor else MAX_FILE_SIZE
    if p.stat().st_size > limit:
        raise ReadError(f"超过 {limit // 1024 // 1024}MB，太大了，暂不支持")
    if extractor is not None:
        try:
            return extractor(p)
        except Exception as e:  # 文件损坏、格式不认识、没装对应的库……都带着原因说清楚
            raise ReadError(f"读取失败：{e}") from e
    with p.open("rb") as f:  # 先按字节看开头：文本文件里不会出现 \x00，出现就说明是图片、压缩包这类二进制文件
        if b"\x00" in f.read(8192):
            raise ReadError("是二进制文件（图片 / 压缩包 / 旧版 Office 等），读出来只会是乱码")
    return p.read_text(encoding="utf-8", errors="ignore")  # errors="ignore"：遇到不认识的字符跳过，不报错


# ─────────────── 查：只读，不需要确认 ───────────────
@tool
def list_dir(path: str) -> str:
    """
    列出某个文件夹里有哪些文件和子文件夹（不显示隐藏文件）。
    当用户想知道某个文件夹里有什么时使用，例如"桌面上有哪些文件"。

    Args:
        path: 文件夹路径，例如 "~/Desktop"
    """
    p = resolve(path)
    if not p.is_dir():
        return f"文件夹不存在：{path}"
    if is_hidden(p):
        return "不查看隐藏文件夹（名字以点开头）"
    entries = [e for e in p.iterdir() if not e.name.startswith(".")]
    entries.sort(key=lambda e: (not e.is_dir(), e.name.lower()))  # 文件夹排前面，再按名字排序
    if not entries:
        return f"「{p}」是空的"
    lines = [f"{'[文件夹]' if e.is_dir() else '[文件]  '} {e.name}" for e in entries[:200]]
    return f"「{p}」里共 {len(entries)} 项：\n" + "\n".join(lines)


@tool
def read_file(path: str, max_chars: int = 3000, offset: int = 0) -> str:
    """
    读取一个文件的内容：从全文第 offset 个字开始，最多返回 max_chars 个字；没读完时结尾会告诉你下一次从第几个字接着读。
    当用户想看某个文件写了什么，或者在修改它之前想先了解原有内容时使用。
    支持文本文件（.md .txt .py .csv .json 等），也支持 .docx / .pdf / .xlsx（会自动抽出文字和表格内容）；图片、压缩包等不支持。

    Args:
        path: 文件的完整路径
        max_chars: 这一次最多返回多少个字，默认 3000
        offset: 从全文的第几个字开始读，默认 0（从头读）。上一次没读完时，带上它结尾提示的数字再读一次
    """
    p = resolve(path)
    if not p.is_file():
        return f"文件不存在：{path}"
    if is_hidden(p):
        return "不读取隐藏文件（名字以点开头）"
    try:
        text = extract_text(p)
    except ReadError as e:
        return f"「{p.name}」{e}"
    if not text.strip():
        return f"「{p.name}」里没有文字（空文件，或者扫描件 PDF 这种只有图片、没有文字层的文件）"

    start = max(0, int(offset))  # 负数当作从头读（否则 Python 的负下标会变成"从末尾往前数"）
    if start >= len(text):
        return f"「{p.name}」全文只有 {len(text)} 个字，offset={start} 已经到末尾了，没有更多内容"
    max_chars = min(max(int(max_chars), 1), 20000)  # 一次最多 2 万字：再多就把上下文撑爆了
    chunk = text[start:start + max_chars]
    end = start + len(chunk)
    head = "" if start == 0 else f"（接上文：这是全文第 {start}～{end} 个字，全文共 {len(text)} 个字）\n"
    if end < len(text):
        return head + chunk + f"\n……（内容太长，全文共 {len(text)} 个字，这里只到第 {end} 个字。想接着往后读，用 offset={end} 再调用一次）"
    return head + chunk + ("\n（全文读完了）" if start else "")


# ─────────────── 增删改共用的流程 ───────────────
def run_write(action: str, items: list[tuple[str, str]], effect: str, risky: bool, todo) -> str:
    """四个"增删改"工具共用的固定流程：第 1 关检查路径 → 第 2 关用户确认 → 执行（每一步都留痕）→ 必要时重建知识库。
    items：要动的每个路径，写成 (标签, 路径)。标签用来说明这个路径的角色，比如"从"、"到"；没有标签就传空字符串"""
    paths = [p for _, p in items]

    # 第 1 关：先检查所有路径，有一个不合规就整体拒绝（还没问用户，直接返回）
    try:
        for p in paths:
            check_path(p)
    except SafetyError as e:
        _log(action, items, f"被拒绝（{e}）")
        return f"操作被拒绝：{e}"

    # 第 2 关：把每个路径摆给用户看，输入 y 才继续
    lines = [f"{label}  {describe(p)}" if label else describe(p) for label, p in items]
    if not confirm(action, lines, effect, risky):
        _log(action, items, "用户取消")
        return "用户取消了这次操作，没有做任何改动。不要再尝试，直接告诉用户已取消即可。"

    try:
        result = todo()
    except OSError as e:  # 动手时出错（最常见是没有权限）：如实告诉模型，不让程序崩
        _log(action, items, f"执行失败（{e}）")
        return f"操作没成功：{e}"
    _log(action, items, "已执行")
    if refresh_knowledge_base(*paths):
        result += "\n（知识库已重建，search_docs 现在能查到最新内容）"
    return result


def _log(action: str, items: list[tuple[str, str]], outcome: str) -> None:
    """留痕：往 logs/audit.log 追加一行——什么时间、想做什么、动哪些路径、结果如何"""
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    paths = " | ".join(str(resolve(p)) for _, p in items)
    LOG_FILE.parent.mkdir(exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(f"{stamp}\t{outcome}\t{action}\t{paths}\n")


def refresh_knowledge_base(*paths: str) -> bool:
    """刚才动的东西如果在知识库文件夹（data/docs）里，就重建向量库，让 search_docs 能查到最新内容"""
    def in_docs(raw: str) -> bool:
        p = resolve(raw)
        return DOCS_DIR in p.parents and p.suffix.lower() in {".md", ".txt"}

    if not any(in_docs(p) for p in paths):
        return False
    from ingest import ingest  # 放在函数里导入，避免和 tools.py 互相导入打转
    from tools import reload_store
    ingest()
    reload_store()
    return True


def _backup(p: Path) -> Path:
    """覆盖前把原文件复制一份到 backup/，文件名前面加时间戳；同一秒里又覆盖了一次同名文件，就在后面加序号，不冲掉上一次的备份"""
    BACKUP_DIR.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = BACKUP_DIR / f"{stamp}_{p.name}"
    n = 2
    while target.exists():
        target = BACKUP_DIR / f"{stamp}_{n}_{p.name}"
        n += 1
    return Path(shutil.copy2(p, target))


# ─────────────── 增：新建文件夹 ───────────────
@tool
def create_folder(path: str) -> str:
    """
    新建一个空文件夹（上级文件夹不存在会一并建好）。
    当用户说"建一个 xx 文件夹"时使用。

    Args:
        path: 要新建的文件夹路径，例如 "~/Desktop/2026截图"
    """
    if resolve(path).exists():
        return f"「{path}」已经存在了，没有新建"

    def todo():
        resolve(path).mkdir(parents=True)
        return f"已新建文件夹：{resolve(path)}"

    return run_write("新建文件夹", [("", path)], "只是新建一个空文件夹，删掉即可撤销", risky=False, todo=todo)


# ─────────────── 增 / 改：新建或覆盖文件 ───────────────
@tool
def write_file(path: str, content: str) -> str:
    """
    新建一个文本文件并写入内容；如果文件已存在，会整体覆盖原内容（覆盖前自动备份）。
    当用户说"把下面内容存成文件"、"新建一个 xx 文件"，或要整体替换某个文件的内容时使用。
    只能写文本类文件（.md .txt .csv 等），不能写 docx / pdf。

    Args:
        path: 文件路径，例如 "~/Desktop/会议纪要.md"
        content: 要写进文件的完整内容
    """
    target = resolve(path)
    if target.suffix and target.suffix.lower() not in TEXT_SUFFIXES:
        return f"「{target.name}」不是文本类文件，write_file 只能写 .md .txt .csv 等文本文件"
    exists = target.exists()
    if exists and target.is_dir():
        return f"「{path}」是文件夹，不能往里写内容，请换一个文件名"

    def todo():
        backup = _backup(target) if exists else None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.strip("\n") + "\n", encoding="utf-8")
        msg = f"已{'覆盖' if exists else '新建'}文件：{target}"
        if backup:
            msg += f"\n原文件已备份到：{backup}"
        return msg

    if exists:
        return run_write("覆盖文件", [("", path)], "原内容会被覆盖；覆盖前自动备份到 rag_demo/backup/，可以找回",
                         risky=True, todo=todo)
    return run_write("新建文件", [("", path)], "新建一个文件，删掉即可撤销", risky=False, todo=todo)


# ─────────────── 改：移动 / 改名 ───────────────
@tool
def move_path(path: str, new_path: str) -> str:
    """
    移动文件/文件夹，或者改名（新旧路径在同一个文件夹里就是改名）。
    当用户说"把 xx 移到 yy 文件夹"、"把 xx 改名为 yy"时使用。
    目标位置已经有同名文件时会拒绝，不会覆盖。

    Args:
        path: 现在的路径
        new_path: 移动或改名后的完整路径，例如 "~/Desktop/归档/笔记.md"
    """
    src, dst = resolve(path), resolve(new_path)
    if not src.exists():
        return f"「{path}」不存在，没法移动"
    if dst.exists():
        return f"「{new_path}」已经存在了，没有移动（不覆盖已有文件）"
    if not dst.parent.is_dir():
        return f"目标文件夹「{dst.parent}」不存在，没有移动。可以先用 create_folder 建好再移"
    if src.is_dir() and (dst == src or src in dst.parents):
        return "不能把一个文件夹移到它自己里面"
    action = "改名" if src.parent == dst.parent else "移动"

    def todo():
        shutil.move(str(src), str(dst))
        return f"已{action}：{src} → {dst}"

    return run_write(action, [("从", path), ("到", new_path)],
                     "只是换个位置或换个名字，可以手动改回来", risky=False, todo=todo)


# ─────────────── 删：移到废纸篓 ───────────────
@tool
def delete_path(path: str) -> str:
    """
    删除文件或文件夹（文件夹会连同里面的所有内容一起删），实际是移到废纸篓，可以还原。
    这是危险操作：只在用户明确说"删除/删掉"时使用，并且必须经过用户确认。

    Args:
        path: 要删除的文件或文件夹的完整路径
    """
    target = resolve(path)
    if not target.exists():
        return f"「{path}」不存在，不用删"
    kind = "文件夹" if target.is_dir() else "文件"

    def todo():
        send2trash(str(target))
        return f"已把{kind}移到废纸篓：{target}（如需找回，打开废纸篓还原）"

    return run_write(f"删除{kind}", [("", path)],
                     "移到废纸篓，不是彻底删除，可以在废纸篓里还原", risky=True, todo=todo)
