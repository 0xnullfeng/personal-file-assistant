"""第 1 关 check_path：哪些路径能动、哪些不能。重点测三个安全漏洞的修复：
系统目录的大小写绕过、助手自己的程序文件夹、隐藏文件"""
import unittest
from pathlib import Path

import support  # noqa: F401  先把环境变量填成假的

import safety

HOME = Path.home()
D = safety.OWN_DIR


class CheckPath(unittest.TestCase):
    def allowed(self, path):
        return safety.check_path(str(path))  # 放行：不抛错，返回规范化后的路径

    def rejected(self, path):
        with self.assertRaises(safety.SafetyError):
            safety.check_path(str(path))

    def test_normal_places_are_allowed(self):
        self.assertEqual(self.allowed("~/Desktop/笔记.md"), (HOME / "Desktop" / "笔记.md").resolve())
        self.allowed("~/Documents/新建文件夹/还不存在的文件.txt")  # 还不存在的也能建

    def test_tmp_is_off_limits_on_mac(self):
        """Mac 上 /tmp 其实是 /private/tmp 的软链接，resolve 之后落在系统目录 /private 里：按原有设计拒绝"""
        self.rejected("/tmp/anything.txt")

    def test_hidden_paths_rejected(self):
        for p in ("~/.env", "~/.ssh/id_rsa", "~/.SSH/id_rsa", "/Users/me/.git/config", "/tmp/.hidden.txt", "/tmp/a/.b/c.txt"):
            self.rejected(p)

    def test_system_dirs_rejected(self):
        for p in ("/Applications", "/System/Library", "/Library/Fonts", "/usr/bin", "/private/etc", "~/Library/Caches/x"):
            self.rejected(p)

    def test_system_dirs_cannot_be_bypassed_by_uppercase(self):
        """Mac 文件名不分大小写：/APPLICATIONS 和 /Applications 是同一个文件夹，以前写成大写就能绕过"""
        for p in ("/APPLICATIONS/x", "/LIBRARY/x", "/SYSTEM/x", str(HOME.parent / HOME.name.upper() / "Library" / "x"),
                  str(HOME.parent / HOME.name.upper() / "LIBRARY" / "x")):
            self.rejected(p)

    def test_folder_itself_rejected(self):
        for p in ("/", "/Users", "/Volumes", "~"):
            self.rejected(p)
        self.rejected(str(HOME.parent / HOME.name.upper()))  # 大小写绕过

    def test_own_program_folder_rejected(self):
        """助手不能改删自己的代码、对话记录、向量库、留痕日志"""
        for name in ("web.py", "agent.py", "data/conversations.json", "db/vector_store.json", "sources.json",
                     "logs/audit.log", "backup/x", "data", "", "data/docs/../web.py"):
            self.rejected(D / name)

    def test_own_folder_rejected_regardless_of_letter_case(self):
        self.rejected(str(D).upper() + "/web.py")

    def test_knowledge_base_folder_is_the_exception(self):
        """用户会让助手往知识库存文档：data/docs 里面的东西可以动"""
        self.assertEqual(self.allowed(D / "data" / "docs" / "报销制度.md"), D / "data" / "docs" / "报销制度.md")
        self.allowed(D / "data" / "docs")  # 文件夹本身也行
        self.allowed(D / "data" / "docs" / "子文件夹" / "年假.md")

    def test_within_and_same_ignore_case(self):
        self.assertTrue(safety.within(Path("/Applications/Safari.app"), Path("/APPLICATIONS")))
        self.assertFalse(safety.within(Path("/Applications2/x"), Path("/Applications")))


if __name__ == "__main__":
    unittest.main()
