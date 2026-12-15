"""课程资料页。快照用于首屏，展开和下载只请求需要的目录。"""
import os
import time
from collections import defaultdict

from PySide6.QtCore import Qt, QSettings, QSignalBlocker, QSize, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QFrame, QHeaderView, QLabel, QTreeView, QWidget

from app import config
from app.core.api.courses import course_key, material_page_url
from app.ui.material_model import MaterialModel
from app.ui.widgets import CoursePicker, ElidedLabel, RoundedHeader, button, page_shell, row
from app.ui.theme import fmt_bytes

DEFAULT_DIR = str(config.DOWNLOAD_ROOT)


class CheckTree(QTreeView):
    node_clicked = Signal(object)

    def mouseReleaseEvent(self, event):
        pos = event.position().toPoint()
        index = self.indexAt(pos)
        if index.isValid() and event.button() == Qt.LeftButton:
            first = index.siblingAtColumn(0)
            if pos.x() >= self.visualRect(first).x():
                self.node_clicked.emit(first.internalPointer())
                return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Space and self.currentIndex().isValid():
            self.node_clicked.emit(self.currentIndex().internalPointer())
            return
        super().keyPressEvent(event)


class MaterialsPage(QWidget):
    download_requested = Signal(object)
    layer_requested = Signal(object, object, bool)  # course, Entry, force
    manage_requested = Signal()

    def __init__(self, toast=None, parent=None):
        super().__init__(parent)
        self._toast = toast or (lambda s: None)
        self._courses, self._models, self._model = [], defaultdict(MaterialModel), None
        self._settings = QSettings("eitech", "lms-helper")
        self.download_dir = self._settings.value("download/dir", DEFAULT_DIR)
        layout = page_shell(self, "资料下载", "点箭头展开，点行勾选。默认选中全部可下载资料，"
                            "包含尚未展开的文件夹。教师课件与未开放项自动排除。")
        self._picker = CoursePicker()
        self._picker.picked.connect(self._bind_current)
        self._picker.manage_requested.connect(self.manage_requested.emit)
        self._sel_all_btn = button("全选", self.select_all)
        self._refresh_btn = button("⟳  刷新", self._refresh_current, "刷新根目录和已展开的文件夹")
        browse = button("🌐 浏览器打开", self._open_in_browser, "在系统浏览器中打开当前课程的资料页")
        divider = QFrame(objectName="VLine")
        divider.setFixedSize(1, 22)
        directory = QFrame(objectName="DirBox", minimumWidth=280)
        self._dir_path = ElidedLabel(objectName="DirPath")
        row(QLabel("下载到", objectName="Muted"), (self._dir_path, 1),
            button("更改", self._pick_dir, "弹出系统目录选择对话框"),
            button("打开", self._open_dir, "在系统资源管理器中打开当前下载目录"),
            parent=directory, margins=(12, 6, 6, 6), spacing=8)
        layout.addLayout(row(self._picker, self._sel_all_btn, self._refresh_btn, browse, divider,
                             (directory, 1), spacing=10))

        self._tree = CheckTree(objectName="MatTree", uniformRowHeights=True, expandsOnDoubleClick=False,
                               selectionMode=QTreeView.NoSelection, iconSize=QSize(22, 22), frameShape=QFrame.NoFrame)
        self._tree.setHeader(RoundedHeader(self._tree))
        self._tree.expanded.connect(self._expanded)
        self._tree.collapsed.connect(self._collapsed)
        self._tree.node_clicked.connect(self._on_node_clicked)
        self._notice = QLabel(objectName="Muted", wordWrap=True, textFormat=Qt.PlainText)
        layout.addWidget(self._notice)
        layout.addWidget(self._tree, 1)
        foot = QFrame(objectName="Card")
        self._sum = QLabel(textFormat=Qt.RichText)
        self._size_hint = QLabel(objectName="Muted")
        self._dl_btn = button("开始下载 →", self._emit_download, style="Primary", enabled=False)
        row(self._sum, self._size_hint, None, self._dl_btn, parent=foot, margins=(20, 14, 20, 14), spacing=12)
        layout.addWidget(foot)
        self._update_dir_ui()
        self._bind_current()

    def set_courses(self, courses):
        prev = self.current_course()
        key = course_key(prev) if prev else None
        self._courses = list(courses)
        keys = [course_key(c) for c in self._courses]
        for unused in self._models.keys() - set(keys):
            del self._models[unused]
        self._picker.set_items([c.name for c in self._courses], keys.index(key) if key in keys else 0)
        self._bind_current()

    def current_course(self):
        index = self._picker.current_index()
        if 0 <= index < len(self._courses):
            return self._courses[index]

    def has_entry(self, course, entry):
        m = self._models.get(course_key(course))
        return m is not None and m.by_path.get(entry.path) is entry

    def _bind_current(self):
        if self._model:
            self._model.scroll = self._tree.verticalScrollBar().value()
        course = self.current_course()
        self._model = self._models[course_key(course)] if course else None
        self._tree.setModel(self._model)
        if self._model:
            header = self._tree.header()
            header.setResizeContentsPrecision(40)
            header.setSectionResizeMode(QHeaderView.ResizeToContents)
            header.setSectionResizeMode(0, QHeaderView.Stretch)
            self._restore(self._model.scroll)
            self._request(self._model.root)
        self._update_summary()

    def _restore(self, scroll):
        with QSignalBlocker(self._tree):
            for path in sorted(self._model.expanded, key=len):
                if entry := self._model.by_path.get(path):
                    self._tree.expand(self._model.index_for(entry))
            self._tree.verticalScrollBar().setValue(scroll)

    def _expanded(self, index):
        entry = self._model.entry(index)
        if entry.folder and entry.enabled:
            self._model.expanded.add(entry.path)
            self._request(entry)

    def _collapsed(self, index):
        self._model.expanded.discard(self._model.entry(index).path)

    def _request(self, e, force=False):
        if not e.folder or e.loading or not e.enabled:
            return
        if not force and e.loaded and not e.error and time.time() - e.fetched < config.LISTING_TTL:
            if e is self._model.root:
                self._request_expanded()
            return
        e.loading, e.error = True, ""
        self.layer_requested.emit(self.current_course(), e, force)
        self._update_summary()

    def _request_expanded(self):
        m = self._model
        for path in sorted(m.expanded, key=len):
            if all(path[:i] in m.expanded for i in range(1, len(path))):
                e = m.by_path.get(path)
                if e and e.folder:
                    self._request(e)

    def _refresh_current(self):
        if self._model:
            m = self._model
            if any(e.loading for e in m.by_path.values()):
                self._toast("目录正在刷新中")
                return
            for e in m.by_path.values():
                if e.folder:
                    e.fetched = 0
            self._request(m.root, True)

    def set_layer(self, key, entry, nodes, fetched, cached=False, error=""):
        m = self._models.get(key)
        if not m or m.by_path.get(entry.path) is not entry:
            return
        entry.loading, entry.error = cached, error
        current = m is self._model
        scroll = self._tree.verticalScrollBar().value() if current else 0
        with QSignalBlocker(self._tree):  # 重建与还原时不将 Qt 的展开信号当成用户操作
            changed = not error and m.apply(entry, nodes, 0 if cached else fetched)
        if current:
            if changed:
                self._restore(scroll)
            self._update_summary()
            if entry is m.root and not cached and not error:
                self._request_expanded()

    def _on_node_clicked(self, entry):
        self._model.toggle(entry)
        self._update_summary(checks_only=True)

    def select_all(self):
        if self._model:
            self._on_node_clicked(self._model.root)

    def _update_summary(self, checks_only=False):
        m = self._model
        root = m.root if m else None
        available = bool(root and root.loaded)
        if not root:
            text = "尚未选择课程，请在「管理课程」中添加关注课程。"
        elif root.error:
            text = root.error + "，点击「刷新」重试。" + (" 当前展示上次的目录。" if available else "")
        elif root.loading:
            text = "正在刷新，当前展示上次的目录…" if available else "正在加载根目录…"
        else:
            text = "" if root.children else "此课程暂无资料"
        self._notice.setText(text)
        self._notice.setVisible(bool(text))
        count, size, pending = m.selected(root) if available else (0, 0, 0)
        self._sum.setText(f"已选 <b>{count}</b> 个文件" + (f" + {pending} 个待展开目录" if pending else ""))
        self._size_hint.setText(f"已知大小约 {fmt_bytes(size)}" if size else "")
        self._dl_btn.setEnabled(bool(count or pending))
        self._sel_all_btn.setEnabled(bool(available and (root.total[0] or root.total[2])))
        self._sel_all_btn.setText("取消全选" if available and m.state(root) == Qt.Checked else "全选")
        self._refresh_btn.setEnabled(bool(root and not root.loading))
        view = self._tree.viewport()
        if checks_only:
            view.update(0, 0, self._tree.columnWidth(0), view.height())
        else:
            view.update()

    def _open_in_browser(self):
        if course := self.current_course():
            QDesktopServices.openUrl(QUrl(material_page_url(course)))
            self._toast(f"已在系统浏览器打开「{course.name}」资料页")

    def _update_dir_ui(self):
        self._dir_path.set_full_text(self.download_dir)

    def _pick_dir(self):
        chosen = QFileDialog.getExistingDirectory(self, "选择下载目录", self.download_dir)
        if chosen:
            self.download_dir = chosen
            self._settings.setValue("download/dir", chosen)
            self._update_dir_ui()
            self._toast("下载目录已更新，后续下载将保存到该目录")

    def _open_dir(self):
        os.makedirs(self.download_dir, exist_ok=True)    # 目录可能尚未创建（还没下载过）
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.download_dir))
        self._toast("已在资源管理器中打开下载目录")

    def _emit_download(self):
        if self._model and self._dl_btn.isEnabled():
            self.download_requested.emit(self._model.selection.copy())
