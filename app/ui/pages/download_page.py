"""单队列顺序派发。待解析的选择占一行，解析后由轻量表格模型展示进度。"""
from collections import Counter
from dataclasses import dataclass

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QPersistentModelIndex, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QFrame, QLabel, QStyledItemDelegate, QTableView, QVBoxLayout, QWidget

from app.core.downloader import SUCCESS, result_counts
from app.ui.icons import file_icon
from app.ui.theme import status_label
from app.ui.workers import request_stop
from app.ui.widgets import add_table, button, page_shell, row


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
        self.rows, self.counts = [], Counter()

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
            return (row.name, row.size or "—", "● " + status_label(row.status)[0], "")[col]
        if role == Role.ToolTipRole:
            return row.detail or row.name
        if role == Role.DecorationRole and col == 0 and row.kind:
            return file_icon(row.kind)
        if role == Role.ForegroundRole and col in (1, 2):
            return QColor("#8A8378" if col == 1 else status_label(row.status)[1])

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
        if status in SUCCESS:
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


@dataclass
class Batch:
    worker: object
    first: QPersistentModelIndex  # 插入已解析的文件行时，Qt 会同步移动后续批次的起点。
    count: int


class DownloadPage(QWidget):
    tasks_changed = Signal(int)      # 进行中的任务数（导航徽标）
    session_expired = Signal()       # 下载线程转发：会话失效
    risk_stopped = Signal(str)       # 下载线程转发：命中风控

    def __init__(self, toast=None, parent=None):
        super().__init__(parent)
        self._toast = toast or (lambda s: None)
        self._active, self._queue, self._completed = None, [], set()
        layout = page_shell(self, "下载管理", "先核对所选目录，再顺序下载。将鼠标移到状态上可查看跳过或冲突原因。")
        self._stats = {}
        cards = row(spacing=14)
        for key, text in (("total", "任务总数"), ("done", "完成"), ("skip", "跳过"), ("other", "需处理 / 取消")):
            card = QFrame(objectName="Card")
            column = QVBoxLayout(card, spacing=2)
            column.setContentsMargins(18, 14, 18, 14)
            value = self._stats[key] = QLabel("0", objectName="StatValue")
            if key != "total":
                value.setStyleSheet("color:#92071C;" if key == "other" else "color:#6E6A62;")
            column.addWidget(value)
            column.addWidget(QLabel(text, objectName="Muted"))
            cards.addWidget(card)
        layout.addLayout(cards)
        self._table = QTableView(iconSize=QSize(22, 22))
        self._model = TaskTable(self)
        self._table.setModel(self._model)
        self._table.setItemDelegateForColumn(3, ProgressDelegate(self._table))
        add_table(layout, self._table, (0, 3), 30)
        self._hint = QLabel("等待任务…从「资料下载」页选择文件后开始", objectName="Muted")
        self._cancel_btn = button("取消全部", self._cancel, style="DangerGhost")
        self._cancel_btn.hide()
        layout.addLayout(row(self._hint, None, self._cancel_btn))

    def start_tasks(self, files, worker, name=""):
        identity = getattr(worker, "request_key", None)
        if identity and any(b and getattr(b.worker, "request_key", None) == identity
                            for b in (self._active, *self._queue)):
            self._toast("相同的任务正在处理，已合并")
            return
        if not self._active:
            self._completed.clear()
            self._model.clear()
        tasks = _tasks(files) if files else [Task(name or "正在核对资料")]
        start = self._model.rowCount()
        self._model.insert(start, tasks)
        self._queue.append(Batch(worker, QPersistentModelIndex(self._model.index(start, 0)), len(tasks)))
        self._cancel_btn.setEnabled(True)
        self._cancel_btn.show()
        if self._active:
            self._toast("当前任务完成后自动接续")
        else:
            self._launch()
        self._emit_badge()

    def _launch(self):
        self._active = self._queue.pop(0)
        worker = self._active.worker
        if hasattr(worker, "planned"):
            worker.previous = self._completed.copy()
            worker.planned.connect(self._planned)
            worker.discovery.connect(self._on_discovery)
            self._model.update_status(self._active.first.row(), "scanning")
            self._hint.setText("正在核对目录和下载权限…")
        else:
            self._hint.setText("正在下载…")
        worker.task_started.connect(self._status)
        worker.task_progress.connect(self._on_progress)
        worker.task_finished.connect(self._status)
        worker.all_finished.connect(self._on_all_finished)
        worker.session_expired.connect(self._stopped)
        worker.risk_stopped.connect(self._stopped)
        worker.start()

    def _current(self):
        return self._active and self.sender() is self._active.worker

    def _on_discovery(self, message):
        if self._current():
            self._hint.setText(message)

    def _planned(self, nodes):
        if not self._current():
            return
        tasks, model = _tasks(nodes), self._model
        i = self._active.first.row()
        model.update_status(i, "queued")
        model.rows[i] = tasks[0]
        model.dataChanged.emit(model.index(i, 0), model.index(i, 3))
        model.insert(i + 1, tasks[1:])
        self._active.count = len(nodes)
        self._hint.setText(f"正在处理 {len(nodes)} 个文件…")
        self._emit_badge()

    def has_active_downloads(self):
        return self._active is not None or bool(self._queue)

    def shutdown(self, wait=True):
        worker = self._active.worker if self._active else None
        self._active = None
        self._queue.clear()
        request_stop(worker)
        if worker and wait:
            worker.wait()
        self._model.clear()
        self._cancel_btn.hide()
        self._hint.setText("等待任务…")
        self._emit_badge()
        return worker

    def _cancel(self):
        self.stop_tasks("已取消")

    def stop_tasks(self, reason, keys=None):
        def matches(batch):
            return keys is None or getattr(batch.worker, "key", None) in keys

        if self._active and matches(self._active):
            request_stop(self._active.worker)
            self._hint.setText("正在停止…")
        for batch in self._queue[:]:
            if matches(batch):
                start = batch.first.row()
                for i in range(start, start + batch.count):
                    self._model.update_status(i, "cancelled", reason)
                self._queue.remove(batch)
        if keys is None:
            self._cancel_btn.setEnabled(False)
        self._update_stats()

    def _emit_badge(self):
        self._update_stats()
        self.tasks_changed.emit(sum(b.count for b in (self._active, *self._queue) if b))

    def _status(self, row, status="running", detail=""):
        if self._current():
            self._model.update_status(row + self._active.first.row(), status, detail)
            if status != "running":
                self._update_stats()

    def _on_progress(self, row, percent):
        if self._current():
            row += self._active.first.row()
            self._model.rows[row].progress = percent
            index = self._model.index(row, 3)
            self._model.dataChanged.emit(index, index)

    def _stopped(self, message=None):
        if self._current():
            if message is None:
                self.stop_tasks("会话失效")
                self.session_expired.emit()
            else:
                self.stop_tasks("命中风控")
                self.risk_stopped.emit(message)

    def _on_all_finished(self):
        if not self._current():
            return
        worker = self._active.worker
        worker.wait()
        self._completed.update(getattr(worker, "completed", ()))
        self._active = None
        if self._queue:
            self._launch()
        else:
            self._cancel_btn.hide()
            done, skip, other = self._update_stats()
            self._hint.setText(f"本轮任务已结束，完成 {done} · 跳过 {skip} · 需处理或取消 {other}")
            self._toast(self._hint.text())
            self.tasks_changed.emit(0)
            return
        self._emit_badge()

    def _update_stats(self):
        done, skip, other = result_counts(self._model.counts)
        for key, value in (("total", self._model.rowCount()), ("done", done), ("skip", skip), ("other", other)):
            self._stats[key].setText(str(value))
        return done, skip, other
