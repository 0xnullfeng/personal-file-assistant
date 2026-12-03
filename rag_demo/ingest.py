"""
建库脚本：把文档读出来 → 切块 → 向量化 → 存到 db/vector_store.json。

来源有两个（都是原地读取，不复制文件）：
  1. data/docs/ 文件夹（默认）
  2. 用 index_folder 工具、或下面的命令登记过的、用户电脑上的其他文件夹/文件（记在 sources.json）

命令行用法：
  python ingest.py               重建知识库
  python ingest.py add <路径>    把一个文件夹/文件加进知识库
  python ingest.py remove <路径> 从知识库移除
  python ingest.py list          查看登记了哪些
支持 .md / .txt / .docx / .pdf / .xlsx。
"""
import json
import os
import sys
from pathlib import Path

from langchain_core.documents import Document
from langchain_core.vectorstores import InMemoryVectorStore
from langchain_text_splitters import RecursiveCharacterTextSplitter

from embeddings import embeddings
from file_tools import ReadError, extract_text
from safety import is_hidden

BASE_DIR = Path(__file__).parent
DOCS_DIR = BASE_DIR / "data" / "docs"
DB_PATH = BASE_DIR / "db" / "vector_store.json"
SOURCES_FILE = BASE_DIR / "sources.json"  # 登记用户加进来的文件夹/文件（每项一个绝对路径）
SUPPORTED_SUFFIXES = {".md", ".txt", ".docx", ".pdf", ".xlsx"}
SKIP_DIRS = {"venv", "site-packages", "node_modules", "__pycache__"}  # 索引文件夹时不进的目录


def load_sources() -> list[Path]:
    """读出登记过的文件夹/文件；还没登记过就是空列表"""
    if not SOURCES_FILE.exists():
        return []
    return [Path(p) for p in json.loads(SOURCES_FILE.read_text(encoding="utf-8"))]


def save_sources(sources: list[Path]) -> None:
    SOURCES_FILE.write_text(json.dumps([str(p) for p in sources], ensure_ascii=False, indent=2), encoding="utf-8")


def iter_files(root: Path):
    """列出文件夹里的所有文件（含子文件夹），但不进隐藏目录和依赖包目录"""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS]
        yield from (Path(dirpath) / name for name in sorted(filenames))


def load_docs() -> tuple[list[Document], list[str]]:
    """读取所有来源的文档：每个文件包成一个 Document。
    metadata 记下 source（出处名，回答时要标）和 path（完整路径，方便之后打开或移动这个文件）。
    读不了的文件不算失败，记在第二个返回值里"""
    docs, skipped = [], []
    for root in [DOCS_DIR] + load_sources():
        files = [root] if root.is_file() else iter_files(root)
        for file in files:
            if not file.is_file() or file.suffix.lower() not in SUPPORTED_SUFFIXES or is_hidden(file):
                continue
            try:
                text = extract_text(file)
            except ReadError as e:
                skipped.append(f"{file.name}（{e}）")
                continue
            if not text.strip():
                skipped.append(f"{file.name}（没有文字）")
                continue
            # data/docs 里的用文件名当出处；用户自己的文件夹用「相对这个文件夹的路径」当出处，重名也不会混
            source = file.name if root == DOCS_DIR or root.is_file() else str(file.relative_to(root))
            docs.append(Document(page_content=text, metadata={"source": source, "path": str(file)}))
    return docs, skipped


def ingest() -> str:
    """重建整个知识库，返回一句结果说明"""
    docs, skipped = load_docs()
    sources = load_sources()

    # 1. 切块：每块最多 200 字，相邻块重叠 30 字，防止一句话被拦腰切断
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=200, chunk_overlap=30, separators=["\n\n", "\n", "。", ""]
    )
    chunks = splitter.split_documents(docs)
    for i, chunk in enumerate(chunks):
        chunk.metadata["chunk_id"] = i

    # 2. 向量化并建库：add_documents 内部会调用 embeddings 把每块文字变成数字串
    store = InMemoryVectorStore(embeddings)
    store.add_documents(chunks)

    # 3. 存盘：下次查询直接读文件，不用重新切块和向量化
    DB_PATH.parent.mkdir(exist_ok=True)
    store.dump(str(DB_PATH))

    summary = f"知识库重建完成：{len(docs)} 份文档 → 切成 {len(chunks)} 块（data/docs 文件夹 + {len(sources)} 个登记的文件夹/文件）"
    if skipped:
        summary += f"\n有 {len(skipped)} 个文件跳过（读不了或没有文字），例如：{skipped[0]}"
    missing = [str(s) for s in sources if not s.exists()]
    if missing:
        summary += f"\n这些登记过的路径已经不存在了：{missing}"
    return summary


def add_source(root: Path) -> str:
    """登记一个文件夹/文件并重建知识库"""
    sources = load_sources()
    if root not in sources:
        sources.append(root)
        save_sources(sources)
    return ingest()


def remove_source(root: Path) -> str:
    """取消登记一个文件夹/文件并重建知识库（用户的文件原样不动）"""
    sources = load_sources()
    if root not in sources:
        return f"「{root}」不在知识库的登记里。现在登记的有：{[str(p) for p in sources] or '无'}"
    save_sources([p for p in sources if p != root])
    return "已移除。" + ingest()


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        print(ingest())
    elif args[0] == "add" and len(args) == 2:
        print(add_source(Path(args[1]).expanduser().resolve()))
    elif args[0] == "remove" and len(args) == 2:
        print(remove_source(Path(args[1]).expanduser().resolve()))
    elif args[0] == "list":
        print("\n".join(str(p) for p in load_sources()) or "还没有登记任何文件夹/文件")
    else:
        print(__doc__)
