"""在真实 Qt 事件循环下使用虚构课程，不会触发自动登录、写入用户配置或访问网络。"""
import os
import httpx
import threading
import time
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app import config
from app.core.api.materials import Selection
from app.core.api.homework import Homework
from app.core.session import ChaoxingSession
from app.ui.main_window import MainWindow
from app.ui.pages.login_page import LoginPage
from app.ui.theme import APP_QSS
from test_catalog import Site, page, row


def application():
    app = QApplication.instance() or QApplication(["offline"])
    app.setStyle("Fusion")
    app.setStyleSheet(APP_QSS)
    app.setFont(QFont("Microsoft YaHei UI", 10))
    return app


class DesktopTests(Site):
    @classmethod
    def setUpClass(cls):
        cls.app = application()

    def wait(self, condition):
        end = time.monotonic() + 6
        while not condition() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertTrue(condition(), "等待工作线程超时")

    def setUp(self):
        super().setUp()
        for p in (patch.object(config, "DB_PATH", self.root / "db.sqlite"),
                  patch.object(LoginPage, "start_auto"), patch.object(MainWindow, "_build_tray"),
                  patch.object(MainWindow, "_load_selected", return_value={"c|group"}),
                  patch("app.ui.main_window.QSettings"),
                  patch("app.ui.pages.materials_page.QSettings",
                        return_value=Mock(value=lambda key, default: default))):
            p.start()
            self.addCleanup(p.stop)
        self.win = MainWindow()
        self.addCleanup(self.finish)
        self.win.setAttribute(Qt.WA_DontShowOnScreen)
        self.win.resize(1160, 740)
        self.mat = self.win._materials_page
        self.mat.download_dir = str(self.root)
        self.mat._update_dir_ui()
        self.down = self.win._download_page
        self.win.show()
        self.win._on_login_success(self.session, "测试用户")
        self.wait(lambda: self.mat._model and self.mat._model.root.loaded
                  and not self.win._tree_workers and not self.win._homework_worker)
        self.m = self.mat._model
        self.tree = self.mat._tree

    def finish(self):
        self.win._force_quit = True
        self.win.close()
        self.win.deleteLater()
        self.app.processEvents()

    def test_real_queue(self):
        self.assertEqual(self.hits.count("/visit/stucoursemiddle"), 1)
        self.assertEqual(self.hits.count("/mooc2-ans/coursedata/stu-datalist"), 1)
        self.assertEqual(self.m.selected(self.m.root), (1, 3 * 1024**2, 2))
        self.assertFalse(self.tree.isExpanded(self.m.index(0, 0)))
        self.win._start_download(Selection())
        self.win._start_download(Selection())
        self.assertEqual(len(self.down._queue), 0)
        self.wait(lambda: not self.down.has_active_downloads())
        self.assertEqual([t.status for t in self.down._model.rows], ["done", "reused", "reused", "reused"])
        self.assertEqual(self.calls, ["GET", "GET"])
        self.win._start_download(Selection())
        self.wait(lambda: not self.down.has_active_downloads())
        self.assertEqual(self.down._model.counts["skip_record"], 4)
        self.assertEqual(self.calls, ["GET", "GET"])

    def test_expand_toggle_refresh(self):
        folder = self.m.root.children[0]
        idx = self.m.index(0, 0)
        view = self.tree.visualRect(idx)
        QTest.mouseClick(self.tree.viewport(), Qt.LeftButton, pos=view.center())
        self.assertFalse(self.m.selection.includes(("1",)))
        self.tree.expand(idx)
        self.wait(lambda: folder.loaded and not self.win._tree_workers)
        self.assertEqual(self.m.selected(folder), (0, 0, 0))
        self.assertEqual(len(folder.children), 2)
        self.mat._on_node_clicked(folder.children[0])
        self.assertEqual(self.m.state(folder), Qt.PartiallyChecked)
        self.pages["1", "1"] = page(row(10, "练习.pdf"), row(11, "答案.pdf"), row(13, "新.pdf"))
        self.mat._refresh_current()
        self.wait(lambda: not self.win._tree_workers)
        self.assertTrue(self.tree.isExpanded(idx))
        self.assertEqual(len(folder.children), 3)
        self.assertEqual(self.m.selected(folder)[0], 1)
        self.mat.select_all()
        self.assertEqual(self.m.state(folder), Qt.Checked)
        self.mat.select_all()
        self.assertFalse(self.mat._dl_btn.isEnabled())

    def test_overlapping_queue(self):
        self.win._start_download(Selection(False, {("1",): True}))
        self.win._start_download(Selection(True))
        self.assertEqual(len(self.down._queue), 1)
        self.wait(lambda: not self.down.has_active_downloads())
        self.assertEqual(self.down._model.rowCount(), 4)
        self.assertEqual(self.down._model.counts["reused"], 3)
        self.assertEqual(len(self.calls), 2)

    def test_cancel_before_discovery(self):
        self.win._start_download(Selection())
        self.down._cancel()
        self.wait(lambda: not self.down.has_active_downloads())
        self.assertEqual(self.calls, [])

    def test_empty_and_failed_plan(self):
        self.win._start_download(Selection(False))
        self.wait(lambda: not self.down.has_active_downloads())
        self.assertEqual(self.down._model.rows[0].status, "skip_empty")
        self.pages["1", "1"] = "<html>invalid</html>"
        self.win._start_download(Selection())
        self.wait(lambda: not self.down.has_active_downloads())
        self.assertEqual(self.down._model.rows[0].status, "failed")
        self.assertEqual(self.calls, [])

    def test_switch_user_during_request(self):
        gate, started = threading.Event(), threading.Event()

        def slow(request):
            if request.url.params.get("dataId") == "1":
                started.set()
                gate.wait(5)
            return self.respond(request)
        other = ChaoxingSession({}, transport=httpx.MockTransport(slow))
        self.win._on_login_success(other, "用户B")
        self.wait(lambda: self.mat._model and self.mat._model.root.loaded)
        self.tree.expand(self.mat._model.index(0, 0))
        self.wait(started.is_set)
        try:
            new = ChaoxingSession({}, transport=httpx.MockTransport(self.respond))
            start = time.monotonic()
            self.win._on_login_success(new, "用户C")
            self.assertLess(time.monotonic() - start, 1.0)
        finally:
            gate.set()
        self.wait(lambda: self.mat._model and self.mat._model.root.loaded and not self.win._retiring)
        self.assertFalse(self.mat._model.root.children[0].loaded)
        self.assertFalse(self.down._model.rows)

    def test_risk_stops_other_tasks(self):
        def blocked(request):
            if request.url.path.endswith("downloadData"):
                return httpx.Response(403)
            return self.respond(request)
        session = ChaoxingSession({}, transport=httpx.MockTransport(blocked))
        self.win._on_login_success(session, "用户B")
        self.wait(lambda: self.mat._model and self.mat._model.root.loaded)
        self.win._start_download(Selection(False, {("3",): True}))
        self.win._start_download(Selection(True))
        self.wait(lambda: not self.down.has_active_downloads())
        self.assertTrue(session.stopped)
        self.assertEqual(self.down._model.counts["cancelled"], 2)
        self.assertFalse(self.down._queue)

    def test_empty_folder(self):
        self.pages["1", "1"] = page()
        self.tree.expand(self.m.index(0, 0))
        self.wait(lambda: not self.win._tree_workers)
        folder = self.m.root.children[0]
        self.assertTrue(folder.loaded)
        self.assertEqual(self.m.selected(folder), (0, 0, 0))
        self.assertFalse(self.m.hasChildren(self.m.index(0, 0)))
        self.assertEqual(self.m.selected(self.m.root)[2], 1)

    def test_expand_all_never_requests_a_file(self):
        self.tree.expandAll()
        self.wait(lambda: not self.win._tree_workers and not self.win._pending_layers)
        self.tree.expandAll()
        self.assertFalse(self.win._tree_workers)
        self.assertTrue(all(self.m.by_path[p].folder for p in self.m.expanded))
        self.assertTrue(all(not e.loading for e in self.m.by_path.values() if not e.folder))
        self.assertEqual(self.hits.count("/mooc2-ans/coursedata/stu-datalist"), 4)

    def test_homework_refresh_reuses_rows_and_replaces_link(self):
        hw = self.win._homework_page
        self.assertEqual(hw._table.columnSpan(0, 0), 4)
        old = hw._table.item(1, 1)
        hw.set_data({"course": [Homework("作业", "未交", "", "/new-task")]})
        self.assertIs(old, hw._table.item(1, 1))
        self.assertEqual(hw._rows[1][1].task_url, "/new-task")
        hw.set_data({"course": [Homework("A", "待批阅", "", "/1"),
                                Homework("B", "未交", "", "/2")]})
        self.assertEqual(hw._table.item(1, 1).text(), "B")
        self.assertEqual(hw._table.columnSpan(2, 0), 4)
        hw.set_data({})
        self.assertEqual(hw._table.rowCount(), 0)
