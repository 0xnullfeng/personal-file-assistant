"""find_file 的结果筛选：自己的文件和应用程序优先，系统目录里的结果只在别处都找不到时才给。
用假的 subprocess.run 喂一批写好的搜索结果，不依赖这台电脑上 Spotlight 建了什么索引"""
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

import support  # noqa: F401  先把环境变量填成假的

import tools

HOME = Path.home()
CANNED = [  # 假装 mdfind 搜「main」吐出来的：故意把系统文件、依赖包、隐藏文件、自己的文件混在一起
    "/System/Library/Frameworks/Foundation.framework/Versions/C/Resources/main.scpt",
    "/usr/lib/main.c",
    f"{HOME}/Library/Caches/com.example/main.bin",
    "/private/var/folders/ab/xyz/T/main.tmp",
    "/Applications/Demo.app/Contents/MacOS/main",
    f"{HOME}/Desktop/agent_test/agent_xx/rag_demo/main.py",
    f"{HOME}/proj/__pycache__/main.cpython-313.pyc",
    f"{HOME}/proj/venv/lib/python3.13/site-packages/pkg/main.py",
    f"{HOME}/.hidden/main.md",
    "",
]


def run_find(canned, keyword="main", folder=""):
    completed = subprocess.CompletedProcess([], 0, stdout="\n".join(canned), stderr="")
    with patch.object(tools.subprocess, "run", return_value=completed) as run:
        out = tools.find_file.invoke({"keyword": keyword, "folder": folder})
    return out, run.call_args


class FindFile(unittest.TestCase):
    def test_system_and_noise_hits_are_left_out(self):
        out, _ = run_find(CANNED)
        self.assertEqual(out.splitlines(), ["/Applications/Demo.app/Contents/MacOS/main",
                                            f"{HOME}/Desktop/agent_test/agent_xx/rag_demo/main.py"])

    def test_system_hits_are_shown_when_they_are_all_there_is(self):
        """比如用户找的东西只在 ~/Library 里：别处都没有时，系统目录里的结果也要给，不能直接说没找到"""
        out, _ = run_find(CANNED[:2] + CANNED[2:4])
        self.assertEqual(out.splitlines(), CANNED[:4])

    def test_at_most_20(self):
        out, _ = run_find([f"{HOME}/Desktop/文件{i}.md" for i in range(30)])
        self.assertEqual(len(out.splitlines()), 20)

    def test_nothing_found(self):
        out, _ = run_find(["", "  "])
        self.assertEqual(out, "没找到名字包含「main」的文件")

    def test_folder_limits_the_search(self):
        _, call = run_find(CANNED, folder="~/Desktop")
        self.assertEqual(call.args[0], ["mdfind", "-onlyin", str(HOME / "Desktop"), "-name", "main"])

    @unittest.skipUnless(subprocess.run(["which", "mdfind"], capture_output=True).returncode == 0, "没有 mdfind（不是 Mac）")
    def test_real_spotlight_search(self):
        """真跑一次 mdfind：系统目录的结果不该混进来"""
        out = tools.find_file.invoke({"keyword": "web.py"})
        lines = out.splitlines()
        if "没找到" in out:
            self.skipTest("这台电脑的 Spotlight 没索引到 web.py")
        for line in lines:
            self.assertFalse(line.startswith(("/System/", "/Library/", "/usr/", "/private/", str(HOME / "Library"))), line)


if __name__ == "__main__":
    unittest.main()
