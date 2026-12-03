"""
加载动画：模型在思考、工具在执行时，终端里转圈圈并显示已用秒数，让用户知道程序没卡死。
原理：另开一个线程，每 0.1 秒在同一行（\\r 回到行首）重画一次转圈的点；stop() 时清掉这一行。
"""
import itertools
import sys
import threading
import time

_IS_TTY = sys.stdout.isatty()  # 输出是不是打到屏幕上；不是（比如被重定向到文件）就不画动画
_FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]  # 一圈 10 个点，轮着显示就像在转
_GRAY = "\033[90m"


class Loading:
    """全局只建一个实例：start() 开始转，stop() 停下并清掉那一行"""

    def __init__(self):
        self._stop = threading.Event()  # 一个"开关"：set() 表示喊停
        self._thread = None
        self._start_time = 0.0

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, text: str = "思考中") -> None:
        if not _IS_TTY or self.running:
            return
        self._start_time = time.time()
        self._stop.clear()
        self._thread = threading.Thread(target=self._spin, args=(text,), daemon=True)
        self._thread.start()

    def stop(self) -> bool:
        """停下并清掉动画那一行。返回停下之前是不是正在转"""
        was_running = self.running
        if was_running:
            self._stop.set()  # 喊停
            self._thread.join()  # 等它真的停了再往下走，免得它还在画、把后面的内容搅乱
        return was_running

    def _spin(self, text: str) -> None:
        for frame in itertools.cycle(_FRAMES):
            elapsed = time.time() - self._start_time
            print(f"\r{_GRAY}{frame} {text}… {elapsed:.1f}s\033[0m", end="", flush=True)
            if self._stop.wait(0.1):  # 等 0.1 秒；期间被喊停就返回 True
                break
        print("\r\033[K", end="", flush=True)  # 回到行首并清掉整行


loading = Loading()
