"""主窗口管理当前会话、关注课程与工作线程的生命周期。"""
import json

from PySide6.QtCore import QMargins, QSettings, Qt, QTimer
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QLabel, QMainWindow, QStackedWidget, QSystemTrayIcon, QVBoxLayout, QWidget,
)

from app.core import browser
from app.core.api.courses import course_key
from app.ui.dialogs import CloseConfirmDialog, CourseManageDialog
from app.ui.icons import app_icon
from app.ui.pages.download_page import DownloadPage
from app.ui.pages.homework_page import HomeworkPage
from app.ui.pages.login_page import LoginPage
from app.ui.pages.materials_page import MaterialsPage
from app.ui.widgets import NavButton, ToastHost, UserChip, rounded_menu, row
from app.ui.workers import (
    CourseListWorker, DownloadWorker, HomeworkWorker, TreeWorker, request_stop, wait_on_exit,
)

SELECTED_KEY = "courses/selected"
CHOOSE_COURSES = "尚未选择课程：点击课程框 → ⚙ 管理课程 添加关注课程"
CLOSE_ACTIONS = {"ask": "关闭时询问", "tray": "关闭时最小化到托盘", "exit": "关闭时直接退出"}


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__(windowTitle="东方理工 LMS 助手", windowIcon=app_icon())
        self._settings = QSettings("eitech", "lms-helper")
        self._force_quit = False
        self._close_action = str(self._settings.value("close/action", "ask"))
        if self._close_action not in CLOSE_ACTIONS:
            self._close_action = "ask"

        self._session = self._course_list_worker = self._homework_worker = None
        self._all_courses, self._subscribed = [], set()
        self._hw_by_key, self._pending_hw = {}, {}
        self._tree_workers, self._pending_layers, self._retiring = set(), [], []
        self._homework_timer = QTimer(self, singleShot=True, interval=120, timeout=self._refresh_homework_page)
        self._retire_timer = QTimer(self, interval=100, timeout=self._reap_sessions)

        central = QWidget(objectName="Page")
        self._stack = QStackedWidget()
        self._login_page = LoginPage()
        self._materials_page = MaterialsPage(toast=self.toast)
        self._download_page = DownloadPage(toast=self.toast)
        self._homework_page = HomeworkPage(toast=self.toast)
        self._pages = {"login": self._login_page, "materials": self._materials_page,
                       "downloads": self._download_page, "homework": self._homework_page}
        for page in self._pages.values():
            self._stack.addWidget(page)
        row(self._build_sidebar(), (self._stack, 1), parent=central, margins=(0, 0, 0, 0), spacing=0)
        self.setCentralWidget(central)
        self._toast_host = ToastHost(self)
        self._build_tray()

        self._login_page.login_success.connect(self._on_login_success)
        self._materials_page.layer_requested.connect(self._load_layer)
        self._materials_page.manage_requested.connect(self._open_course_manager)
        self._materials_page.download_requested.connect(self._start_download)
        self._download_page.tasks_changed.connect(self._nav["downloads"].set_badge)
        self._connect_session(self._download_page)
        self._homework_page.counts_changed.connect(self._nav["homework"].set_badge)
        self._homework_page.refresh_requested.connect(self._refresh_homework)
        self.show_page("login")
        self._login_page.start_auto()

    def _build_sidebar(self):
        side = QWidget(objectName="Sidebar")
        side.setFixedWidth(232)
        layout = QVBoxLayout(side, contentsMargins=QMargins(14, 22, 14, 16), spacing=6)
        dot = QLabel(objectName="BrandDot")
        dot.setFixedSize(10, 10)
        layout.addLayout(row(dot, QLabel(self.windowTitle(), objectName="Brand"), None, spacing=10))
        layout.addWidget(QLabel("超星“资料”批量下载 · 桌面版", objectName="BrandSub"))
        layout.addSpacing(18)
        group = QButtonGroup(self)
        group.setExclusive(True)
        self._nav = {}
        for key, text in (("materials", "📚  资料下载"), ("downloads", "⬇️  下载管理"), ("homework", "📝  作业列表")):
            btn = self._nav[key] = NavButton(text)
            btn.clicked.connect(lambda _=False, k=key: self.show_page(k))
            group.addButton(btn)
            layout.addWidget(btn)
        layout.addStretch()
        layout.addWidget(QLabel("仅访问超星只读接口\n下载全程随机限速", objectName="DemoBadge", wordWrap=True))
        layout.addSpacing(8)
        self._user_chip = UserChip()
        self._user_chip.clicked.connect(lambda: self.show_page("login"))
        layout.addWidget(self._user_chip)
        return side

    def show_page(self, name):
        self._stack.setCurrentWidget(self._pages[name])
        for key, btn in self._nav.items():
            btn.setChecked(key == name)

    def toast(self, text):
        self._toast_host.toast(text)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._toast_host.setGeometry(self.rect())

    def _load_selected(self):
        try:
            data = json.loads(self._settings.value(SELECTED_KEY, "") or "{}")
        except (TypeError, ValueError):
            data = {}
        # 旧版的数组要等首次获取到非空课程列表后，才归属当前账号。
        self._selections = data if isinstance(data, dict) else {}
        self._legacy_selection = isinstance(data, list)
        selected = data if self._legacy_selection else self._selections.get(self._session.account)
        return set(map(str, selected)) if isinstance(selected, list) else set()

    def _save_selected(self):
        self._selections[self._session.account] = sorted(self._subscribed)
        self._settings.setValue(SELECTED_KEY, json.dumps(self._selections))
        self._legacy_selection = False

    def _connect_session(self, source):
        source.session_expired.connect(self._on_session_expired)
        source.risk_stopped.connect(self._on_risk_stopped)

    def _on_login_success(self, session, display_name):
        if self._session:
            self._stop_session()
        self._session = session
        self._subscribed = self._load_selected()
        self._user_chip.set_user(display_name)
        self.toast("登录成功，Cookie 已缓存")
        self.show_page("materials")
        worker = self._course_list_worker = CourseListWorker(session, self)
        self._connect_session(worker)
        worker.course_list.connect(self._on_course_list)
        worker.failed.connect(self._course_error)
        worker.start()

    def _course_error(self, message):
        if self.sender() is self._course_list_worker:
            self.toast(f"课程列表获取失败：{message}")

    def _on_course_list(self, course_list):
        if self.sender() is not self._course_list_worker or not self._session:
            return
        self._all_courses = list(course_list)
        if course_list and getattr(self, "_legacy_selection", False):
            self._save_selected()
        self._display_courses(self._subscribed)
        if not self._followed():
            self.toast(CHOOSE_COURSES)

    def _followed(self):
        return [c for c in self._all_courses if course_key(c) in self._subscribed]

    def _display_courses(self, added):
        courses = self._followed()
        self._materials_page.set_courses(courses)
        self._refresh_homework_page()
        self._start_homework_worker([c for c in courses if course_key(c) in added])

    def _open_course_manager(self):
        if not self._session or not self._all_courses:
            self.toast("请先登录以获取课程列表")
            return
        dlg = CourseManageDialog(self._all_courses, self._subscribed, self)
        if not dlg.exec() or not self._session:
            return
        selected = dlg.selected_keys()
        removed, added = self._subscribed - selected, selected - self._subscribed
        self._subscribed = selected
        self._save_selected()
        if self._homework_worker:
            self._homework_worker.remove_courses(removed)
        self._download_page.stop_tasks("课程已移除", removed)
        self._pending_layers = [(c, e) for c, e in self._pending_layers if course_key(c) in selected]
        for worker in self._tree_workers:
            if worker.key in removed:
                request_stop(worker)
        for key in removed:
            self._pending_hw.pop(key, None)
            self._hw_by_key.pop(key, None)
            self._session.invalidate(key)
        self._display_courses(added)
        self.toast(f"课程选择已保存：共 {len(selected)} 门")

    def _refresh_homework(self):
        if not self._session:
            self.toast("请先登录")
        elif courses := self._followed():
            self._start_homework_worker(courses)
        else:
            self.toast(CHOOSE_COURSES)

    def _start_homework_worker(self, courses):
        if not courses or not self._session or self._session.stopped:
            return
        if self._homework_worker:
            self._pending_hw.update((course_key(c), c) for c in courses)
            return
        self._homework_page.set_refreshing(True)
        worker = self._homework_worker = HomeworkWorker(self._session, courses, self)
        self._connect_session(worker)
        worker.homework_ready.connect(self._on_homework_ready)
        worker.course_error.connect(self._homework_error)
        worker.finished.connect(self._on_homework_batch_done)
        worker.start()

    def _homework_error(self, key, message):
        if self.sender() is self._homework_worker and key in self._subscribed:
            self.toast(f"作业获取失败：{message}")

    def _on_homework_batch_done(self):
        if not self._homework_worker or self.sender() is not self._homework_worker:
            return
        self._homework_worker.wait()
        self._homework_worker.deleteLater()
        self._homework_worker = None
        batch, self._pending_hw = self._pending_hw, {}
        self._start_homework_worker(batch.values())
        if not self._homework_worker:
            self._homework_timer.stop()
            self._refresh_homework_page()
            self._homework_page.set_refreshing(False)

    def _on_homework_ready(self, key, name, items):
        if self.sender() is self._homework_worker and key in self._subscribed:
            self._hw_by_key[key] = name, items
            if not self._homework_timer.isActive():
                self._homework_timer.start()

    def _refresh_homework_page(self):
        data = {}
        for name, items in self._hw_by_key.values():
            data.setdefault(name, []).extend(items)
        self._homework_page.set_data(data)

    def _load_layer(self, course, entry, force):
        key = course_key(course)
        if not self._session or self._session.stopped or key not in self._subscribed:
            self._materials_page.set_layer(key, entry, [], 0, error="请求已停止，请重新登录")
            return
        if force:
            self._session.invalidate(key)
        if len(self._tree_workers) >= 2:
            index = 0 if entry.node is None else len(self._pending_layers)
            self._pending_layers.insert(index, (course, entry))
            return
        worker = TreeWorker(self._session, course, entry, self)
        self._tree_workers.add(worker)
        self._connect_session(worker)
        worker.layer_ready.connect(self._on_layer)
        worker.finished.connect(self._release_layer_worker)
        worker.start()

    def _on_layer(self, nodes, fetched, cached, error):
        worker = self.sender()
        if worker in self._tree_workers and worker.key in self._subscribed:
            self._materials_page.set_layer(worker.key, worker.entry, nodes, fetched, cached, error)

    def _release_layer_worker(self):
        worker = self.sender()
        if worker in self._tree_workers:
            self._tree_workers.remove(worker)
            worker.wait()
            worker.deleteLater()
            while self._pending_layers and len(self._tree_workers) < 2:
                course, entry = self._pending_layers.pop(0)
                if self._materials_page.has_entry(course, entry):
                    self._load_layer(course, entry, False)

    def _start_download(self, selection):
        course = self._materials_page.current_course()
        if not course or not self._session or self._session.stopped or course_key(course) not in self._subscribed:
            self.toast("请求已停止，请重新登录")
            return
        worker = DownloadWorker(self._session, course, selection, self._materials_page.download_dir)
        self._download_page.start_tasks(None, worker, course.name)
        self.show_page("downloads")

    def _stop_session(self):
        session, self._session = self._session, None
        if session:
            session.stop()
        self._homework_timer.stop()
        self._pending_hw.clear()
        self._pending_layers.clear()
        workers = [*self._tree_workers, self._course_list_worker, self._homework_worker]
        self._tree_workers.clear()
        self._course_list_worker = self._homework_worker = None
        for worker in workers:
            request_stop(worker)
        workers.append(self._download_page.shutdown(wait=False))
        self._retiring.append((session, [w for w in workers if w is not None]))
        self._reap_sessions()
        self._all_courses.clear()
        self._hw_by_key.clear()
        self._materials_page.set_courses([])
        self._homework_page.set_data({})
        self._homework_page.set_refreshing(False)

    def _reap_sessions(self, wait=False):
        # 切换账号不等网络超时。保留旧引用直到所有线程退出，最后才关闭连接。
        for session, workers in self._retiring[:]:
            if not wait and any(w.isRunning() for w in workers):
                continue
            for worker in workers:
                if wait:
                    wait_on_exit(worker)
                else:
                    worker.wait()
                worker.deleteLater()
            if session:
                session.close()
            self._retiring.remove((session, workers))
        if self._retiring:
            self._retire_timer.start()
        else:
            self._retire_timer.stop()

    def _from_current_session(self):
        sender = self.sender()
        return self._session is not None and (sender is self._download_page or
                                               getattr(sender, "_session", None) is self._session)

    def _on_session_expired(self):
        if not self._from_current_session():
            return
        self._stop_session()
        try:
            browser.discard_cookies()
        except OSError:
            self.toast("登录缓存清理失败，请检查数据目录权限")
        self._user_chip.set_user("未登录")
        self.toast("登录已失效，请重新登录")
        self.show_page("login")

    def _on_risk_stopped(self, message):
        if self._from_current_session():
            self._session.stop()
            self._pending_hw.clear()
            self._download_page.stop_tasks("命中风控")
            self._homework_page.set_refreshing(False)
            self.toast(f"已停止：命中平台风控，请稍后再试（{message}）")

    def _build_tray(self):
        self._tray = QSystemTrayIcon(self.windowIcon(), self)
        menu = rounded_menu(self, "TrayMenu")
        menu.addAction("显示主窗口", self._restore_from_tray)
        menu.addSeparator()
        group = QActionGroup(menu)
        self._close_menu_actions = {}
        for value, text in CLOSE_ACTIONS.items():
            action = self._close_menu_actions[value] = menu.addAction(text)
            action.setCheckable(True)
            action.setChecked(value == self._close_action)
            action.triggered.connect(lambda _=False, v=value: self._set_close_action(v))
            group.addAction(action)
        menu.addSeparator()
        menu.addAction("退出", self._quit_app)
        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

    def _set_close_action(self, value):
        self._close_action = value
        self._settings.setValue("close/action", value)
        self._close_menu_actions[value].setChecked(True)

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._restore_from_tray()

    def _restore_from_tray(self):
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.activateWindow()
        self.raise_()

    def _quit_app(self):
        self._force_quit = True
        self._teardown()
        QApplication.quit()

    def closeEvent(self, event):
        action = "exit" if self._force_quit else self._close_action
        if action == "ask":
            dlg = CloseConfirmDialog(self._download_page.has_active_downloads(), QSystemTrayIcon.isSystemTrayAvailable(), self)
            if not dlg.exec() or not dlg.choice:
                event.ignore()
                return
            action = dlg.choice
            if dlg.remember():
                self._set_close_action(action)
        if action == "tray":
            event.ignore()
            self.hide()
            if self._download_page.has_active_downloads():
                self._tray.showMessage("仍在后台下载", "任务完成后可从托盘图标退出程序", QSystemTrayIcon.Information, 3000)
            return
        self._force_quit = True
        self._teardown()
        super().closeEvent(event)

    def _teardown(self):
        self._login_page.shutdown()
        self._stop_session()
        self._reap_sessions(wait=True)
