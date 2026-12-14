# -*- coding: utf-8 -*-
"""真实后端工作线程：登录 / 课程列表 / 作业 / 资料树 / 下载。

约定：耗时操作一律放 QThread，结果用信号回传 UI 线程；风控（412/403/429）
与会话失效在各 worker run() 内捕获转信号，绝不跨线程抛异常。
红线：worker 只处理调用方显式传入的课程对象（未选课程零请求）。
"""
import sqlite3
import time
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from app.core import browser, downloader
from app.core.api import courses as courses_api
from app.core.api import homework as homework_api
from app.core.api import materials as materials_api
from app.core.session import Cancelled, ChaoxingSession, RiskControlError, SessionExpiredError
from app.core.storage import Storage
from app.utils import path_key


def wait_on_exit(worker):
    """仅完全退出时使用。先给网络和磁盘工作留出收尾时间，超时才强制结束。"""
    if not worker.wait(5000):
        worker.terminate()
        worker.wait()


class LoginWorker(QThread):
    """登录线程：Cookie 缓存优先，缺失/失效时 DrissionPage + 系统 Edge/Chrome 手动 CAS 登录。"""

    STEPS = [
        "读取本地 Cookie 缓存（DPAPI 加密）",
        "启动浏览器（Edge/Chrome）打开统一身份认证",
        "等待手动完成 CAS 登录",
        "缓存会话 Cookie（DPAPI 加密）",
    ]
    step_changed = Signal(int, str)        # (步骤序号, running|done)
    login_success = Signal(object, str)    # (ChaoxingSession, 用户展示名)
    login_failed = Signal(str)

    def __init__(self, parent=None, auto: bool = False):
        super().__init__(parent)
        self._auto = auto        # auto=True：仅尝试本地缓存，缺缓存不弹浏览器
        self._stop = False

    def request_stop(self):
        self._stop = True

    def run(self):
        try:
            self._login()
        except Exception as exc:
            self.login_failed.emit(f"登录失败（{type(exc).__name__}），请检查本地数据目录")

    def _login(self):
        self.step_changed.emit(0, "running")
        if self._auto:
            # 自动模式：仅尝试本地缓存，缺缓存不弹浏览器
            cookies = browser.load_cookies()
            if cookies and "vc3" in cookies:
                self.step_changed.emit(0, "done")
                self.step_changed.emit(1, "done")   # 缓存命中：免开浏览器
                self.step_changed.emit(2, "done")
                self._finish(cookies)
                return
            self.step_changed.emit(0, "done")
            self.login_failed.emit("未检测到有效登录缓存")
            return

        # 手动模式（点击“启动浏览器登录/重新登录”）：忽略缓存，直接弹浏览器
        self.step_changed.emit(0, "done")
        self.step_changed.emit(1, "running")
        try:
            result = browser.login_interactive(should_stop=lambda: self._stop)
        except browser.BrowserNotFoundError as e:
            self.login_failed.emit(str(e))
            return
        except browser.LoginTimeoutError as e:
            self.login_failed.emit(str(e))
            return
        except Exception as e:  # DrissionPage 启动失败等环境问题
            self.login_failed.emit(f"浏览器登录失败（{type(e).__name__}）")
            return
        if result is None:  # 用户取消（浏览器已由 finally 关闭）
            self.login_failed.emit("已取消登录")
            return
        cookies, _ua = result
        self.step_changed.emit(1, "done")
        self.step_changed.emit(2, "done")

        self.step_changed.emit(3, "running")
        browser.save_cookies(cookies)
        self.step_changed.emit(3, "done")
        self._finish(cookies)

    def _finish(self, cookies: dict):
        if self._stop:
            return
        ses = ChaoxingSession(cookies)   # httpx.Client 线程安全，可跨 worker 复用
        uid = str(cookies.get("_uid", "")).strip()
        self.login_success.emit(ses, f"用户 {uid}" if uid else "已登录")


class CourseListWorker(QThread):
    """课程列表线程：登录后唯一自动发起的请求（仅拉列表，不碰任何课程数据）。"""

    course_list = Signal(list)       # list[Course]（含未选课程，仅供“管理课程”展示）
    session_expired = Signal()
    risk_stopped = Signal(str)
    failed = Signal(str)

    def __init__(self, session, parent=None):
        super().__init__(parent)
        self._session = session

    def run(self):
        try:
            self.course_list.emit(courses_api.fetch_course_list(self._session))
        except SessionExpiredError:
            self.session_expired.emit()
        except RiskControlError as e:
            self.risk_stopped.emit(str(e))
        except Exception as e:
            self.failed.emit(type(e).__name__)


class HomeworkWorker(QThread):
    homework_ready = Signal(str, str, list)
    course_error = Signal(str, str)
    session_expired = Signal()
    risk_stopped = Signal(str)

    def __init__(self, session, course_list, parent=None):
        super().__init__(parent)
        self._session = session
        self._courses = list(course_list)
        self._removed = set()

    def request_stop(self):
        self.requestInterruption()

    def remove_courses(self, keys):
        self._removed.update(keys)

    def run(self):
        for course in self._courses:
            key = courses_api.course_key(course)
            if self.isInterruptionRequested() or self._session.stopped:
                break
            try:
                with self._session.cancellable(lambda: self.isInterruptionRequested() or key in self._removed):
                    ctx = courses_api.open_study_page(self._session, course)
                    items = homework_api.fetch_homework(self._session, ctx.work_list_url)
                    self.homework_ready.emit(key, course.name, items)
            except Cancelled:
                continue
            except SessionExpiredError:
                self.session_expired.emit()
                break
            except RiskControlError as exc:
                self.risk_stopped.emit(str(exc))
                break
            except Exception as exc:
                self.course_error.emit(key, type(exc).__name__)


class TreeWorker(QThread):
    layer_ready = Signal(object, float, bool, str)
    session_expired = Signal()
    risk_stopped = Signal(str)

    def __init__(self, session, course, entry, parent=None):
        super().__init__(parent)
        self._session = session
        self._course = course
        self.entry = entry
        self.key = courses_api.course_key(course)
        self._folder = entry.node
        self._path = entry.path
        self._show_cache = not entry.loaded

    def request_stop(self):
        self.requestInterruption()

    def run(self):
        db = None
        try:
            with self._session.cancellable(self.isInterruptionRequested):
                try:
                    db = Storage()
                    catalog = materials_api.Catalog(self._session, self._course, db)
                    if self._show_cache:
                        hit = catalog.snapshot(self._folder)
                        if hit:
                            self.layer_ready.emit(hit[1], hit[0], True, "")
                except (OSError, sqlite3.Error, TypeError, ValueError, KeyError):
                    # 缓存损坏不应阻止在线浏览。
                    catalog = materials_api.Catalog(self._session, self._course, None)
                nodes = catalog.read_path(self._path)
                self.layer_ready.emit(nodes, time.time(), False, "")
        except Cancelled:
            self.layer_ready.emit([], 0, False, "目录加载已停止")
        except SessionExpiredError:
            self.session_expired.emit()
        except RiskControlError as exc:
            self.risk_stopped.emit(str(exc))
            self.layer_ready.emit([], 0, False, "触发风控，已停止")
        except Exception as exc:
            message = str(exc) if type(exc) is ValueError else f"目录读取失败（{type(exc).__name__}）"
            self.layer_ready.emit([], 0, False, message)
        finally:
            if db:
                db.close()


class DownloadWorker(QThread):
    """在同一个线程内解析选择、查索引和写盘，排队时不占数据库连接。"""
    planned = Signal(list)
    discovery = Signal(str)
    task_started = Signal(int)
    task_progress = Signal(int, int)
    task_finished = Signal(int, str, str)
    all_finished = Signal(int, int, int)
    session_expired = Signal()
    risk_stopped = Signal(str)

    def __init__(self, session, course, selection, root, parent=None):
        super().__init__(parent)
        self._session = session
        self._course = course
        self._selection = selection
        self._root = Path(root)
        self.key = courses_api.course_key(course)
        self.request_key = (self.key, path_key(root), selection.default,
                            frozenset(selection.rules.items()))
        self.previous = set()
        self.completed = set()

    def request_stop(self):
        self.requestInterruption()

    def _file_key(self, node):
        return (self.request_key[:2], node.data_id, node.relative_path, node.object_id, node.remote_mtime)

    def run(self):
        db = None
        rows = {}
        finished, started = set(), set()
        counts = [0, 0, 0]
        final_status, reason = "cancelled", "已中止"

        def on_result(node, result):
            row = rows[id(node)]
            finished.add(row)
            if result.status in ("done", "updated", "reused"):
                counts[0] += 1
                self.completed.add(self._file_key(node))
            elif result.status.startswith("skip"):
                counts[1] += 1
                self.completed.add(self._file_key(node))
            else:
                counts[2] += 1
            self.task_finished.emit(row, result.status, result.detail)

        def progress(node, written, total):
            row = rows[id(node)]
            if row not in started:
                started.add(row)
                self.task_started.emit(row)
            self.task_progress.emit(row, int(written * 100 / total) if total else -1)

        def report_scan(folders, count):
            self.discovery.emit(f"正在核对第 {folders} 个目录，已找到 {count} 个文件…")

        try:
            with self._session.cancellable(self.isInterruptionRequested):
                db = Storage()
                catalog = materials_api.Catalog(self._session, self._course, db)
                nodes = catalog.collect(self._selection, report_scan)
                files = [n for n in nodes if self._file_key(n) not in self.previous]
                if not files:
                    final_status = "skip_empty"
                    reason = "本轮已处理" if nodes else "所选目录没有可下载的文件"
                    return
                rows = {id(n): i for i, n in enumerate(files)}
                self.planned.emit(files)
                downloader.download_course(
                    self._session, self._course, files, db, catalog.base, downloader.DownloadReport(),
                    root=self._root, on_result=on_result, on_progress=progress,
                    should_stop=self.isInterruptionRequested)
        except Cancelled:
            reason = "已取消"
        except SessionExpiredError:
            self.session_expired.emit()
        except RiskControlError as exc:
            self.risk_stopped.emit(str(exc))
        except Exception as exc:
            final_status = "failed"
            reason = str(exc) if type(exc) is ValueError else f"任务失败（{type(exc).__name__}）"
        finally:
            for row in range(max(1, len(rows))):
                if row not in finished:
                    self.task_finished.emit(row, final_status, reason)
                    counts[1 if final_status.startswith("skip") else 2] += 1
            if db is not None:
                db.close()
            self.all_finished.emit(*counts)
