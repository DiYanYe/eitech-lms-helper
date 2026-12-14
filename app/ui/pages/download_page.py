"""单队列顺序派发。待解析的选择占一行，解析后由轻量表格模型展示进度。"""
from collections import Counter
from dataclasses import dataclass

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout, QHeaderView, QLabel, QPushButton, QStyledItemDelegate,
    QTableView, QWidget,
)

from app.ui.icons import file_icon
from app.ui.theme import status_label
from app.ui.widgets import RoundedHeader, page_shell, stat_card


Role = Qt.ItemDataRole


@dataclass(slots=True)
class Task:
    name: str
    size: str = ""
    kind: str = ""
    status: str = "queued"
    detail: str = ""
    progress: int = 0


def _tasks(files):
    return [Task(node.relative_path, node.size_text, node.node_type) for node in files]


class TaskTable(QAbstractTableModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []
        self.counts = Counter()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 4

    def headerData(self, section, orientation, role):
        if orientation == Qt.Horizontal and role == Role.DisplayRole:
            return ("文件", "大小", "状态", "进度")[section]
        return None

    def data(self, index, role=Role.DisplayRole):
        if not index.isValid():
            return None
        row, col = self.rows[index.row()], index.column()
        if role == Role.DisplayRole:
            if col == 2:
                return "● " + status_label(row.status)[0]
            return (row.name, row.size or "—", "", "")[col]
        if role == Role.ToolTipRole:
            return row.detail or row.name
        if role == Role.DecorationRole and col == 0 and row.kind:
            return file_icon(row.kind)
        if role == Role.ForegroundRole:
            if col == 1:
                return QColor("#8A8378")
            if col == 2:
                return QColor(status_label(row.status)[1])
        return None

    def clear(self):
        self.beginResetModel()
        self.rows.clear()
        self.counts.clear()
        self.endResetModel()

    def insert(self, row, tasks):
        if tasks:
            self.beginInsertRows(QModelIndex(), row, row + len(tasks) - 1)
            self.rows[row:row] = tasks
            self.counts.update(t.status for t in tasks)
            self.endInsertRows()

    def update_status(self, row, status, detail=""):
        task = self.rows[row]
        self.counts[task.status] -= 1
        self.counts[status] += 1
        if status == "conflict":
            detail += "。请先备份并移走原文件，或更换下载目录后再试。"
        task.status, task.detail = status, detail
        if status in ("done", "updated", "reused"):
            task.progress = 100
        self.dataChanged.emit(self.index(row, 2), self.index(row, 3))


class ProgressDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        task = index.model().rows[index.row()]
        painter.save()
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        painter.setPen(Qt.NoPen)
        width = max(1, option.rect.width() - 22)
        rect = QRectF(option.rect.left() + 10, option.rect.center().y() - 4, width, 8)
        painter.setBrush(QColor("#336E6A62"))
        painter.drawRoundedRect(rect, 4, 4)
        if task.progress:
            painter.setBrush(QColor("#FDB837" if task.status == "running" else "#9BA79B"))
            rect.setWidth(width * (min(task.progress, 100) if task.progress >= 0 else 20) / 100)
            painter.drawRoundedRect(rect, 4, 4)
        painter.restore()


class DownloadPage(QWidget):
    tasks_changed = Signal(int)      # 进行中的任务数（导航徽标）
    session_expired = Signal()       # 下载线程转发：会话失效
    risk_stopped = Signal(str)       # 下载线程转发：命中风控

    def __init__(self, toast=None, parent=None):
        super().__init__(parent)
        self._toast = toast or (lambda s: None)
        self._worker = None
        self._queue = []
        self._completed = set()
        self._offset = 0           # 运行中任务在表格中的行偏移（信号 row 为 worker 内部索引）
        self._active_files = 0     # 运行中任务的文件数（导航徽标用）

        lay = page_shell(
            self, "下载管理",
            "先核对所选目录，再顺序下载。将鼠标移到状态上可查看跳过或冲突原因。")

        # ---- 统计卡 ----
        grid = QHBoxLayout()
        grid.setSpacing(14)
        self._stats = {}
        for key, caption, color in (("total", "任务总数", None),
                                    ("done", "完成", "#6E6A62"),
                                    ("skip", "跳过", "#6E6A62"),
                                    ("other", "需处理 / 取消", "#92071C")):
            card, value = stat_card(caption)
            if color:
                value.setStyleSheet(f"color:{color};")
            grid.addWidget(card)
            self._stats[key] = value
        lay.addLayout(grid)

        # ---- 任务表 ----
        self._table = QTableView()
        self._model = TaskTable(self)
        self._table.setModel(self._model)
        self._table.setItemDelegateForColumn(3, ProgressDelegate(self._table))
        header = RoundedHeader(self._table)
        self._table.setHorizontalHeader(header)
        header.setResizeContentsPrecision(30)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self._table.verticalHeader().setVisible(False)
        self._table.setShowGrid(False)
        self._table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self._table.setIconSize(QSize(22, 22))
        lay.addWidget(self._table, 1)

        # ---- 底部提示 / 取消 ----
        bottom = QHBoxLayout()
        self._hint = QLabel("等待任务…从「资料下载」页选择文件后开始")
        self._hint.setObjectName("Muted")
        bottom.addWidget(self._hint)
        bottom.addStretch(1)
        self._cancel_btn = QPushButton("取消全部")
        self._cancel_btn.setObjectName("DangerGhost")
        self._cancel_btn.hide()
        self._cancel_btn.clicked.connect(self._cancel)
        bottom.addWidget(self._cancel_btn)
        lay.addLayout(bottom)

    def start_tasks(self, files, worker, name=""):
        identity = getattr(worker, "request_key", None)
        if identity and any(getattr(w, "request_key", None) == identity
                            for w in [self._worker] + [e["worker"] for e in self._queue]):
            self._toast("相同的任务正在处理，已合并")
            return
        if self._worker is None:
            self._completed.clear()
            self._model.clear()
        tasks = _tasks(files) if files else [Task(name or "正在核对资料")]
        entry = dict(worker=worker, start_row=self._model.rowCount(), count=len(tasks))
        self._model.insert(entry["start_row"], tasks)
        if self._worker is not None:
            self._queue.append(entry)
            self._toast("当前任务完成后自动接续")
        else:
            self._launch(entry)
        self._cancel_btn.show()
        self._cancel_btn.setEnabled(True)
        self._update_stats()
        self._emit_badge()

    def _launch(self, entry):
        self._offset = entry["start_row"]
        self._active_files = entry["count"]
        worker = self._worker = entry["worker"]
        if hasattr(worker, "planned"):
            worker.previous = self._completed.copy()
            worker.planned.connect(self._planned)
            worker.discovery.connect(self._on_discovery)
            self._model.update_status(self._offset, "scanning")
            self._hint.setText("正在核对目录和下载权限…")
        else:
            self._hint.setText("正在下载…")
        worker.task_started.connect(self._on_started)
        worker.task_progress.connect(self._on_progress)
        worker.task_finished.connect(self._on_finished)
        worker.all_finished.connect(self._on_all_finished)
        worker.session_expired.connect(self._on_session_stopped)
        worker.risk_stopped.connect(self._on_risk_stopped)
        worker.start()

    def _on_discovery(self, message):
        if self._worker and self.sender() is self._worker:
            self._hint.setText(message)

    def _planned(self, nodes):
        if not self._worker or self.sender() is not self._worker:
            return
        tasks = _tasks(nodes)
        i = self._offset
        self._model.update_status(i, "queued")
        self._model.rows[i] = tasks[0]
        self._model.dataChanged.emit(self._model.index(i, 0), self._model.index(i, 3))
        self._model.insert(i + 1, tasks[1:])
        self._active_files = len(nodes)
        for entry in self._queue:
            entry["start_row"] += len(nodes) - 1
        self._hint.setText(f"正在处理 {len(nodes)} 个文件…")
        self._update_stats()
        self._emit_badge()

    def has_active_downloads(self):
        return self._worker is not None or bool(self._queue)

    def shutdown(self, wait=True):
        self._queue.clear()
        worker = self._worker
        if worker:
            worker.request_stop()
            if wait:
                worker.wait()
        self._worker = None
        self._active_files = 0
        self._model.clear()
        self._update_stats()
        self._cancel_btn.hide()
        self._hint.setText("等待任务…")
        self.tasks_changed.emit(0)
        return worker

    def _cancel(self):
        self.stop_tasks("已取消")

    def stop_tasks(self, reason, keys=None):
        def matches(worker):
            return keys is None or getattr(worker, "key", None) in keys

        if self._worker and matches(self._worker):
            self._worker.request_stop()
            self._hint.setText("正在停止…")
        for entry in self._queue[:]:
            if matches(entry["worker"]):
                for row in range(entry["start_row"], entry["start_row"] + entry["count"]):
                    self._model.update_status(row, "cancelled", reason)
                self._queue.remove(entry)
        if keys is None:
            self._cancel_btn.setEnabled(False)
        self._update_stats()

    def _emit_badge(self):
        self.tasks_changed.emit(self._active_files + sum(e["count"] for e in self._queue))

    def _on_started(self, row):
        if self._worker and self.sender() is self._worker:
            self._model.update_status(row + self._offset, "running")

    def _on_progress(self, row, percent):
        if self._worker and self.sender() is self._worker:
            row += self._offset
            self._model.rows[row].progress = percent
            index = self._model.index(row, 3)
            self._model.dataChanged.emit(index, index)

    def _on_finished(self, row, status, detail):
        if self._worker and self.sender() is self._worker:
            self._model.update_status(row + self._offset, status, detail)
            self._update_stats()

    def _on_session_stopped(self):
        if self._worker and self.sender() is self._worker:
            self.stop_tasks("会话失效")
            self.session_expired.emit()

    def _on_risk_stopped(self, message):
        if self._worker and self.sender() is self._worker:
            self.stop_tasks("命中风控")
            self.risk_stopped.emit(message)

    def _on_all_finished(self, done, skipped, other):
        if self.sender() is not self._worker or not self._worker:
            return
        self._worker.wait()
        self._completed.update(getattr(self._worker, "completed", ()))
        self._worker = None
        if self._queue:
            self._launch(self._queue.pop(0))
            self._emit_badge()
            return
        self._active_files = 0
        self._update_stats()
        self._cancel_btn.hide()
        n = {key: label.text() for key, label in self._stats.items()}
        self._hint.setText(f"本轮任务已结束，完成 {n['done']} · 跳过 {n['skip']} · 需处理或取消 {n['other']}")
        self._toast(self._hint.text())
        self.tasks_changed.emit(0)

    def _update_stats(self):
        counts = self._model.counts
        done = sum(counts[s] for s in ("done", "updated", "reused"))
        skip = sum(v for s, v in counts.items() if s.startswith("skip"))
        other = sum(counts[s] for s in ("conflict", "forbidden", "failed", "cancelled"))
        self._stats["total"].setText(str(self._model.rowCount()))
        self._stats["done"].setText(str(done))
        self._stats["skip"].setText(str(skip))
        self._stats["other"].setText(str(other))
