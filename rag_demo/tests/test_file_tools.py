"""file_tools：read_file 分段读（offset）、覆盖前的备份、助手不能往自己的程序文件夹里写"""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import support  # noqa: F401  先把环境变量填成假的

import file_tools
import safety


def invoke(tool, **kwargs):
    return tool.invoke(kwargs)


class ReadFile(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.f = Path(self.dir.name) / "长文.txt"

    def test_small_file_returned_as_is(self):
        self.f.write_text("第一行\n第二行\n", encoding="utf-8")
        self.assertEqual(invoke(file_tools.read_file, path=str(self.f)), "第一行\n第二行\n")

    def test_long_file_is_read_in_pages(self):
        self.f.write_text("甲" * 7000, encoding="utf-8")
        page1 = invoke(file_tools.read_file, path=str(self.f))
        self.assertTrue(page1.startswith("甲" * 3000 + "\n……（内容太长，全文共 7000 个字，这里只到第 3000 个字。"))
        self.assertIn("用 offset=3000 再调用一次", page1)

        page2 = invoke(file_tools.read_file, path=str(self.f), offset=3000)
        self.assertTrue(page2.startswith("（接上文：这是全文第 3000～6000 个字，全文共 7000 个字）\n"))
        self.assertIn("用 offset=6000 再调用一次", page2)

        page3 = invoke(file_tools.read_file, path=str(self.f), offset=6000)
        self.assertIn("甲" * 1000, page3)
        self.assertTrue(page3.endswith("（全文读完了）"))

    def test_offset_past_the_end_and_negative(self):
        self.f.write_text("短文", encoding="utf-8")
        self.assertIn("已经到末尾了，没有更多内容", invoke(file_tools.read_file, path=str(self.f), offset=99))
        self.assertEqual(invoke(file_tools.read_file, path=str(self.f), offset=-5), "短文")  # 负数当作从头读

    def test_max_chars_is_capped(self):
        self.f.write_text("乙" * 30000, encoding="utf-8")
        out = invoke(file_tools.read_file, path=str(self.f), max_chars=999999)
        self.assertLessEqual(out.index("\n……"), 20000)  # 最多给 2 万字

    def test_binary_and_missing(self):
        png = Path(self.dir.name) / "图.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00")
        self.assertIn("二进制文件", invoke(file_tools.read_file, path=str(png)))
        self.assertIn("文件不存在", invoke(file_tools.read_file, path=str(Path(self.dir.name) / "没有这个.txt")))


class FrozenDatetime(datetime):
    """把"现在"固定住，保证三次备份落在同一秒（不然测的就不是"同一秒重名"了）"""

    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 3, 10, 20, 30)


class Backup(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.backup = Path(self.dir.name) / "backup"

    def test_same_second_same_name_gets_a_number(self):
        """同一秒里把同名文件覆盖三次：后两次的备份要加序号，不能把前面的备份冲掉"""
        src = Path(self.dir.name) / "笔记.md"
        src.write_text("原来的内容", encoding="utf-8")
        with patch.object(file_tools, "BACKUP_DIR", self.backup), patch.object(file_tools, "datetime", FrozenDatetime):
            paths = [file_tools._backup(src) for _ in range(3)]
        names = sorted(p.name for p in paths)
        self.assertEqual(names, ["20261203_102030_2_笔记.md", "20261203_102030_3_笔记.md", "20261203_102030_笔记.md"])
        self.assertTrue(all(p.exists() for p in paths))


class OwnFolder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # 留痕日志改到临时目录：测试不往项目真实的 logs/audit.log 里写
        p = patch.object(file_tools, "LOG_FILE", Path(tmp.name) / "audit.log")
        p.start()
        self.addCleanup(p.stop)
        # 万一"拒绝"没生效，也不要让工具停下来等人在终端输入 y：一律当作"取消"
        safety.set_confirmer(lambda *args, **kwargs: False)
        self.addCleanup(safety.set_confirmer, None)

    def test_write_tool_refuses_own_program_folder(self):
        target = safety.OWN_DIR / "data" / "docs" / ".." / "被助手改掉的文件.py"
        out = invoke(file_tools.write_file, path=str(target), content="乱写")
        self.assertTrue(out.startswith("操作被拒绝"))
        self.assertFalse((safety.OWN_DIR / "被助手改掉的文件.py").exists())

    def test_delete_tool_refuses_own_folder(self):
        out = invoke(file_tools.delete_path, path=str(safety.OWN_DIR / "web.py"))
        self.assertTrue(out.startswith("操作被拒绝"))
        self.assertTrue((safety.OWN_DIR / "web.py").exists())


if __name__ == "__main__":
    unittest.main()
