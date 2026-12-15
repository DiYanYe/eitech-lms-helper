"""工作线程只处理显式传入的课程。数据库连接在线程内部打开和关闭。"""
import sqlite3
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from app.core import browser, downloader
from app.core.api import courses, homework
from app.core.api.materials import Catalog
from app.core.session import Cancelled, ChaoxingSession, RiskControlError, SessionExpiredError
from app.core.storage import Storage
from app.utils import path_key


def request_stop(worker):
    if stop := getattr(worker, "request_stop", None):
        stop()


def wait_on_exit(worker):
    if not worker.wait(5000):
        worker.terminate()
        worker.wait()


class LoginWorker(QThread):
    STEPS = ["读取本地 Cookie 缓存（DPAPI 加密）", "启动浏览器（Edge/Chrome）打开统一身份认证",
             "等待手动完成 CAS 登录", "缓存会话 Cookie（DPAPI 加密）"]
    step_changed = Signal(int, str)
    login_success = Signal(object, str)
    login_failed = Signal(str)

    def __init__(self, parent=None, auto=False):
        super().__init__(parent)
        self._auto, self._stop = auto, False

    def request_stop(self):
        self._stop = True

    def run(self):
        try:
            self.step_changed.emit(0, "running")
            cookies = browser.load_cookies() if self._auto else None
            self.step_changed.emit(0, "done")
            if self._auto:
                if not cookies or "vc3" not in cookies:
                    self.login_failed.emit("未检测到有效登录缓存")
                    return
            else:
                self.step_changed.emit(1, "running")
                try:
                    result = browser.login_interactive(should_stop=lambda: self._stop)
                except (browser.BrowserNotFoundError, browser.LoginTimeoutError) as exc:
                    self.login_failed.emit(str(exc))
                    return
                except Exception as exc:
                    self.login_failed.emit(f"浏览器登录失败（{type(exc).__name__}）")
                    return
                if result is None:
                    self.login_failed.emit("已取消登录")
                    return
                cookies, _ = result
            self.step_changed.emit(1, "done")
            self.step_changed.emit(2, "done")
            if not self._auto:
                self.step_changed.emit(3, "running")
                browser.save_cookies(cookies)
                self.step_changed.emit(3, "done")
            if not self._stop:
                uid = str(cookies.get("_uid", "")).strip()
                self.login_success.emit(ChaoxingSession(cookies), f"用户 {uid}" if uid else "已登录")
        except Exception as exc:
            self.login_failed.emit(f"登录失败（{type(exc).__name__}），请检查本地数据目录")


class SessionWorker(QThread):
    """统一转发会话终止信号。子类只处理当前任务的错误。"""
    session_expired = Signal()
    risk_stopped = Signal(str)
    failed = Signal(str)

    def __init__(self, session, parent=None):
        super().__init__(parent)
        self._session = session

    def request_stop(self):
        self.requestInterruption()

    def run(self):
        try:
            with self._session.cancellable(self.isInterruptionRequested):
                self.work()
        except SessionExpiredError:
            self.session_expired.emit()
        except RiskControlError as exc:
            self.risk_stopped.emit(str(exc))
            self.on_error(exc)
        except Exception as exc:
            self.on_error(exc)

    def on_error(self, exc):
        if not isinstance(exc, (Cancelled, RiskControlError)):
            self.failed.emit(type(exc).__name__)


class CourseListWorker(SessionWorker):
    course_list = Signal(list)

    def work(self):
        self.course_list.emit(courses.fetch_course_list(self._session))


class HomeworkWorker(SessionWorker):
    homework_ready = Signal(str, str, list)
    course_error = Signal(str, str)

    def __init__(self, session, course_list, parent=None):
        super().__init__(session, parent)
        self._courses, self._removed = list(course_list), set()

    def remove_courses(self, keys):
        self._removed.update(keys)

    def work(self):
        for course in self._courses:
            self._session.check()
            key = courses.course_key(course)
            try:
                with self._session.cancellable(lambda: self.isInterruptionRequested() or key in self._removed):
                    ctx = courses.open_study_page(self._session, course)
                    items = homework.fetch_homework(self._session, ctx.work_list_url)
                    self.homework_ready.emit(key, course.name, items)
            except Cancelled:
                continue
            except (SessionExpiredError, RiskControlError):
                raise
            except Exception as exc:
                self.course_error.emit(key, type(exc).__name__)


class TreeWorker(SessionWorker):
    layer_ready = Signal(object, float, bool, str)

    def __init__(self, session, course, entry, parent=None):
        super().__init__(session, parent)
        self._course, self.key, self.entry = course, courses.course_key(course), entry
        self._folder, self._path, self._show_cache = entry.node, entry.path, not entry.loaded

    def work(self):
        db = None
        try:
            try:
                db = Storage()
                catalog = Catalog(self._session, self._course, db)
                if self._show_cache and (hit := catalog.snapshot(self._folder)):
                    self.layer_ready.emit(hit[1], hit[0], True, "")
            except (OSError, sqlite3.Error, TypeError, ValueError, KeyError):
                catalog = Catalog(self._session, self._course, None)
            nodes = catalog.read_path(self._path)
            self.layer_ready.emit(nodes, time.time(), False, "")
        finally:
            if db:
                db.close()

    def on_error(self, exc):
        if isinstance(exc, Cancelled):
            message = "目录加载已停止"
        elif isinstance(exc, RiskControlError):
            message = "触发风控，已停止"
        else:
            message = str(exc) if type(exc) is ValueError else f"目录读取失败（{type(exc).__name__}）"
        self.layer_ready.emit([], 0, False, message)


class DownloadWorker(SessionWorker):
    planned = Signal(list)
    discovery = Signal(str)
    task_started = Signal(int)
    task_progress = Signal(int, int)
    task_finished = Signal(int, str, str)
    all_finished = Signal(int, int, int)

    def __init__(self, session, course, selection, root, parent=None):
        super().__init__(session, parent)
        self._course, self._selection, self._root = course, selection, Path(root)
        self.key = courses.course_key(course)
        self.request_key = (self.key, path_key(root), selection.default, frozenset(selection.rules.items()))
        self.previous, self.completed = set(), set()

    def _file_key(self, node):
        return self.request_key[:2], node.data_id, node.relative_path, node.object_id, node.remote_mtime

    def run(self):
        # download_course 按序逐个回调，只需记录当前行。解析完成前保留一行占位。
        self._row, self._total, self._started = 0, 1, False
        self._counts = Counter()
        self._fallback = "cancelled", "已中止"
        try:
            super().run()
        finally:
            # 会话终止信号要先于 all_finished。
            while self._row < self._total:
                self._finish(*self._fallback)
            self.all_finished.emit(*downloader.result_counts(self._counts))

    def work(self):
        with closing(Storage()) as db:
            catalog = Catalog(self._session, self._course, db)
            nodes = catalog.collect(self._selection, self._report_scan)
            files = [n for n in nodes if self._file_key(n) not in self.previous] if self.previous else nodes
            if not files:
                self._fallback = "skip_empty", "本轮已处理" if nodes else "所选目录没有可下载的文件"
                return
            self._total = len(files)
            self.planned.emit(files)
            downloader.download_course(self._session, self._course, files, db, catalog.base,
                                       downloader.DownloadReport(), root=self._root,
                                       on_result=self._result, on_progress=self._progress)

    def _report_scan(self, folders, count):
        self.discovery.emit(f"正在核对第 {folders} 个目录，已找到 {count} 个文件…")

    def _progress(self, node, written, total):
        if not self._started:
            self._started = True
            self.task_started.emit(self._row)
        self.task_progress.emit(self._row, int(written * 100 / total) if total else -1)

    def _result(self, node, result):
        if result.status in downloader.SUCCESS or result.status.startswith("skip"):
            self.completed.add(self._file_key(node))
        self._finish(result.status, result.detail)

    def _finish(self, status, detail):
        self._counts[status] += 1
        self.task_finished.emit(self._row, status, detail)
        self._row += 1
        self._started = False

    def on_error(self, exc):
        if isinstance(exc, Cancelled):
            self._fallback = "cancelled", "已取消"
        elif not isinstance(exc, RiskControlError):
            self._fallback = "failed", str(exc) if type(exc) is ValueError else f"任务失败（{type(exc).__name__}）"
