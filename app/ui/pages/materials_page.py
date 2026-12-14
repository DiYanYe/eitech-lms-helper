"""课程资料页。快照用于首屏，展开和下载只请求需要的目录。"""
import os
import time

from PySide6.QtCore import Qt, QSettings, QSize, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTreeView, QWidget,
)

from app import config
from app.core.api.courses import course_key, material_page_url
from app.ui.material_model import MaterialModel
from app.ui.widgets import CoursePicker, ElidedLabel, RoundedHeader, page_shell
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
        self._courses = []
        self._course_index = 0
        self._models = {}
        self._model = None
        self._restoring = False
        self._settings = QSettings("eitech", "lms-helper")
        self.download_dir = self._settings.value("download/dir", DEFAULT_DIR)

        lay = page_shell(
            self, "资料下载",
            "点箭头展开，点行勾选。默认选中全部可下载资料，"
            "包含尚未展开的文件夹。教师课件与未开放项自动排除。")

        # ---- 工具栏：课程 / 全选 / 浏览器打开 / 下载目录 ----
        bar = QHBoxLayout()
        bar.setSpacing(10)
        self._picker = CoursePicker()
        self._picker.picked.connect(self._on_course_changed)
        self._picker.manage_requested.connect(self.manage_requested.emit)
        bar.addWidget(self._picker)

        self._sel_all_btn = QPushButton("全选")
        self._sel_all_btn.setObjectName("Ghost")
        self._sel_all_btn.clicked.connect(self.select_all)
        bar.addWidget(self._sel_all_btn)

        self._refresh_btn = QPushButton("⟳  刷新")
        self._refresh_btn.setObjectName("Ghost")
        self._refresh_btn.setToolTip("刷新根目录和已展开的文件夹")
        self._refresh_btn.clicked.connect(self._refresh_current)
        bar.addWidget(self._refresh_btn)

        browse_btn = QPushButton("🌐 浏览器打开")
        browse_btn.setObjectName("Ghost")
        browse_btn.setToolTip("在系统浏览器中打开当前课程的资料页")
        browse_btn.clicked.connect(self._open_in_browser)
        bar.addWidget(browse_btn)

        divider = QFrame()
        divider.setObjectName("VLine")
        divider.setFixedSize(1, 22)
        bar.addWidget(divider)

        dir_box = QFrame()
        dir_box.setObjectName("DirBox")
        dir_box.setMinimumWidth(280)
        dir_lay = QHBoxLayout(dir_box)
        dir_lay.setContentsMargins(12, 6, 6, 6)
        dir_lay.setSpacing(8)
        dir_label = QLabel("下载到")
        dir_label.setObjectName("Muted")
        dir_lay.addWidget(dir_label)
        self._dir_path = ElidedLabel()
        self._dir_path.setObjectName("DirPath")
        dir_lay.addWidget(self._dir_path, 1)
        change_btn = QPushButton("更改")
        change_btn.setObjectName("Ghost")
        change_btn.setToolTip("弹出系统目录选择对话框")
        change_btn.clicked.connect(self._pick_dir)
        dir_lay.addWidget(change_btn)
        open_btn = QPushButton("打开")
        open_btn.setObjectName("Ghost")
        open_btn.setToolTip("在系统资源管理器中打开当前下载目录")
        open_btn.clicked.connect(self._open_dir)
        dir_lay.addWidget(open_btn)
        bar.addWidget(dir_box, 1)
        lay.addLayout(bar)

        # ---- 资料树 ----
        self._tree = CheckTree()
        self._tree.setObjectName("MatTree")   # theme.py 按名注入数据列左右留白
        self._tree.setHeader(RoundedHeader(self._tree))
        self._tree.setUniformRowHeights(True)
        self._tree.setExpandsOnDoubleClick(False)
        self._tree.expanded.connect(self._expanded)
        self._tree.collapsed.connect(self._collapsed)
        self._tree.setSelectionMode(QTreeView.NoSelection)
        self._tree.setIconSize(QSize(22, 22))
        self._tree.setFrameShape(QFrame.NoFrame)
        self._tree.node_clicked.connect(self._on_node_clicked)
        self._notice = QLabel()
        self._notice.setObjectName("Muted")
        self._notice.setWordWrap(True)
        self._notice.setTextFormat(Qt.PlainText)
        lay.addWidget(self._notice)
        lay.addWidget(self._tree, 1)
        # ---- 底部结算栏 ----
        foot = QFrame()
        foot.setObjectName("Card")
        foot_lay = QHBoxLayout(foot)
        foot_lay.setContentsMargins(20, 14, 20, 14)
        foot_lay.setSpacing(12)
        self._sum = QLabel("已选 <b>0</b> 个文件")
        self._sum.setTextFormat(Qt.TextFormat.RichText)
        foot_lay.addWidget(self._sum)
        self._size_hint = QLabel("")
        self._size_hint.setObjectName("Muted")
        foot_lay.addWidget(self._size_hint)
        foot_lay.addStretch(1)
        self._dl_btn = QPushButton("开始下载 →")
        self._dl_btn.setObjectName("Primary")
        self._dl_btn.setEnabled(False)
        self._dl_btn.clicked.connect(self._emit_download)
        foot_lay.addWidget(self._dl_btn)
        lay.addWidget(foot)

        self._update_dir_ui()
        self._bind_current()

    def set_courses(self, courses):
        prev = self.current_course()
        key = course_key(prev) if prev else None
        self._courses = list(courses)
        keys = [course_key(c) for c in courses]
        self._models = {k: m for k, m in self._models.items() if k in keys}
        self._course_index = keys.index(key) if key in keys else 0
        self._picker.set_items([c.name for c in courses], self._course_index)
        self._bind_current()

    def current_course(self):
        if 0 <= self._course_index < len(self._courses):
            return self._courses[self._course_index]

    def _on_course_changed(self, index):
        self._course_index = index
        self._bind_current()

    def has_entry(self, course, entry):
        m = self._models.get(course_key(course))
        return m is not None and m.by_path.get(entry.path) is entry

    def _bind_current(self):
        if self._model:
            self._model.scroll = self._tree.verticalScrollBar().value()
        course = self.current_course()
        if not course:
            self._tree.setModel(None)
            self._model = None
            self._update_summary()
            return
        key = course_key(course)
        if key not in self._models:
            self._models[key] = MaterialModel()
        self._model = self._models[key]
        self._tree.setModel(self._model)
        header = self._tree.header()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setResizeContentsPrecision(40)
        for col in (1, 2, 3):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self._restore(self._model.scroll)
        self._request(self._model.root)
        self._update_summary()

    def _restore(self, scroll):
        self._restoring = True
        try:
            for path in sorted(self._model.expanded, key=len):
                e = self._model.by_path.get(path)
                if e:
                    self._tree.expand(self._model.index_for(e))
            self._tree.verticalScrollBar().setValue(scroll)
        finally:
            self._restoring = False

    def _expanded(self, index):
        if not self._restoring:
            e = self._model.entry(index)
            if not e.folder or not e.enabled:
                return
            self._model.expanded.add(e.path)
            self._request(e)

    def _collapsed(self, index):
        if not self._restoring:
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
        entry.loading = cached
        entry.error = error
        current = m is self._model
        scroll = self._tree.verticalScrollBar().value() if current else 0
        changed = False
        if not error:
            self._restoring = True
            try:
                changed = m.apply(entry, nodes, 0 if cached else fetched)
            finally:
                self._restoring = False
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
        elif not root.children:
            text = "此课程暂无资料"
        else:
            text = ""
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
        course = self.current_course()
        if course is None:
            return
        QDesktopServices.openUrl(QUrl(material_page_url(course)))
        self._toast(f"已在系统浏览器打开「{course.name}」资料页")

    def _update_dir_ui(self):
        self._dir_path.set_full_text(self.download_dir)

    def _pick_dir(self):
        chosen = QFileDialog.getExistingDirectory(self, "选择下载目录", self.download_dir)
        if not chosen:
            return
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
