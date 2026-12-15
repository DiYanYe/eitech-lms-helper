"""离线队列冒烟。检查接续、取消、状态和徽标的完整时序。"""
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QApplication
from app.ui.main import application
from app.ui.pages.download_page import DownloadPage


def wait_until(cond):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if cond():
            return True
        QApplication.processEvents()
        time.sleep(.005)
    return cond()


class FakeWorker(QThread):
    task_started = Signal(int)
    task_progress = Signal(int, int)
    task_finished = Signal(int, str, str)
    all_finished = Signal(int, int, int)
    session_expired = Signal()
    risk_stopped = Signal(str)

    def __init__(self, count, ms_per_file):
        super().__init__()
        self._count = count
        self._ms = ms_per_file
        self.stop_requested = False

    def request_stop(self):
        self.stop_requested = True

    def run(self):
        for i in range(self._count):
            if self.stop_requested:
                self.task_finished.emit(i, "cancelled", "已中止")
                continue
            self.task_started.emit(i)
            self.task_progress.emit(i, 100)
            time.sleep(self._ms / 1000)
            self.task_finished.emit(i, "done", "")
        self.all_finished.emit(self._count, 0, 0)


def main():
    app = application()
    page = DownloadPage()
    checks, badges = [], []
    page.tasks_changed.connect(badges.append)

    def check(name, ok):
        checks.append(bool(ok))
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}", flush=True)

    def enqueue(prefix, count, delay, ext="pdf"):
        files = [SimpleNamespace(relative_path=f"{prefix}/{i + 1}.{ext}", size_text="1 MB", node_type=ext)
                 for i in range(count)]
        worker = FakeWorker(count, delay)
        page.start_tasks(files, worker)
        return worker

    def status(row):
        return page._model.index(row, 2).data() or ""

    # A 下载中入队 B，A 完成后 B 自动接续。
    wa = enqueue("A", 2, 80)
    check("A 立即启动：表格 2 行", page._model.rowCount() == 2)
    check("A 启动后 has_active=True", page.has_active_downloads())

    wb = enqueue("B", 3, 60, "doc")
    check("B 入队：表格追加为 5 行", page._model.rowCount() == 5)
    check("B 行状态「排队中」", "排队中" in status(2))
    check("B 未被启动（排队等候）", not wb.isRunning() and not wb.isFinished())
    check("B 入队不触碰 A（未 request_stop）", not wa.stop_requested)
    check("徽标 = 2+3", badges and badges[-1] == 5)

    check("A 完成后 B 自动开始（B 首行「下载中」）", wait_until(lambda: wb.isRunning() and "下载中" in status(2)))
    check("B 完成后全部结束", wait_until(lambda: not page.has_active_downloads()))
    check("A 全程未被中断", not wa.stop_requested)
    check("行保留为会话历史（仍 5 行）", page._model.rowCount() == 5)
    check("结束：取消按钮隐藏", page._cancel_btn.isHidden())
    check("结束：徽标归零", badges[-1] == 0)
    check("结束 hint 汇总", "本轮任务已结束" in page._hint.text())
    check("徽标序列 [A,入队B,派发B,0]", badges == [2, 5, 3, 0])

    # C 下载中入队 D，取消全部时应放弃 D。
    wc = enqueue("C", 3, 150)
    check("C 空闲启动：表格清空重填 3 行", page._model.rowCount() == 3)
    wd = enqueue("D", 1, 50)
    check("D 入队：4 行", page._model.rowCount() == 4)
    check("D 行「排队中」", "排队中" in status(3))
    page._cancel()   # 取消全部：停止 C + 放弃 D
    check("取消全部：D 行「已取消」", "已取消" in status(3))
    check("取消全部：队列清空", page._queue == [])
    stopped = wait_until(lambda: not page.has_active_downloads())
    check("C 停止后收尾，D 从未启动",
          stopped and wc.stop_requested and not wd.isRunning() and not wd.isFinished() and not wd.stop_requested)
    check("收尾：徽标归零", badges[-1] == 0)
    check("徽标序列 [C,入队D,0]", badges[-3:] == [3, 4, 0])

    page.shutdown()
    print(f"\n===== 冒烟结果 {sum(checks)}/{len(checks)} PASS =====", flush=True)
    return int(not all(checks))


if __name__ == "__main__":
    sys.exit(main())
