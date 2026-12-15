"""分组头占四列，只有作业行可以双击。"""
from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import QLabel, QTableWidget, QTableWidgetItem, QWidget

from app.ui.theme import status_label
from app.ui.widgets import add_table, bold, button, page_shell, row

_ORDER = {"未交": 0, "待批阅": 1, "已提交": 2}
_TINT = {"未交": (146, 7, 28, 16), "待批阅": (253, 184, 55, 36)}


class HomeworkPage(QWidget):
    counts_changed = Signal(int)
    refresh_requested = Signal()

    def __init__(self, toast=None, parent=None):
        super().__init__(parent)
        self._toast = toast or (lambda s: None)
        self._rows, self._displayed = [], []
        layout = page_shell(self, "作业列表",
                            "按状态分组：未交作业置顶，其余按“等待中 → 无需动作 → 其他”排列；"
                            "双击任意作业直接在浏览器中打开作业页面（红=需立即行动，琥珀=等待中，灰=无需动作）")
        self._refresh_btn = button("⟳  刷新", self.refresh_requested.emit, "重新拉取全部已选课程的作业列表")
        layout.addLayout(row(None, self._refresh_btn))
        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(["课程", "作业", "状态", "时间"])
        self._table.itemDoubleClicked.connect(self._on_double_click)
        add_table(layout, self._table, (1,))
        self._summary = QLabel(objectName="Muted")
        layout.addWidget(self._summary)

    def set_refreshing(self, on):
        self._refresh_btn.setEnabled(not on)
        self._refresh_btn.setText("正在刷新…" if on else "⟳  刷新")

    def set_data(self, data):
        groups = {}
        for course, items in data.items():
            for hw in items:
                groups.setdefault(hw.status or "其他", []).append((course, hw))

        # 每次刷新详情链接，只在显示内容改变时更新单元格。
        self._rows, display = [], []
        for status in sorted(groups, key=lambda s: (_ORDER.get(s, 99), s)):
            self._rows.append(None)
            display.append((status, len(groups[status])))
            self._rows.extend(groups[status])
            display.extend((name, hw.title, hw.status, hw.time_text) for name, hw in groups[status])
        if display != self._displayed:
            self._render(display)
        pending, reviewing = len(groups.get("未交", ())), len(groups.get("待批阅", ()))
        self._summary.setText(f"共 {len(display) - len(groups)} 项作业 · 未交 {pending} · 待批阅 {reviewing}。"
                              "提示：双击行在浏览器中打开")
        self.counts_changed.emit(pending)

    def _render(self, display):
        table = self._table
        table.setUpdatesEnabled(False)
        try:
            table.clearSpans()
            table.setRowCount(len(display))
            for i, values in enumerate(display):
                if self._rows[i] is None:
                    status, count = values
                    text, color = status_label(status)
                    item = QTableWidgetItem(f"●  {text} · {count} 项")
                    bold(item)
                    item.setForeground(QColor(color))
                    if status in _TINT:
                        item.setBackground(QColor(*_TINT[status]))
                    item.setFlags(Qt.ItemIsEnabled)
                    table.setItem(i, 0, item)
                    table.setSpan(i, 0, 1, 4)
                elif i >= len(self._displayed) or self._displayed[i] != values:
                    course, title, status, time = values
                    text, color = status_label(status)
                    for col, value in enumerate((course, title, "● " + text, time)):
                        item = QTableWidgetItem(value)
                        if col != 1:
                            item.setForeground(QColor(color if col == 2 else "#8A8378"))
                        table.setItem(i, col, item)
            self._displayed = display
        finally:
            table.setUpdatesEnabled(True)

    def _on_double_click(self, item):
        i = item.row()
        if 0 <= i < len(self._rows) and self._rows[i]:
            _, hw = self._rows[i]
            QDesktopServices.openUrl(QUrl(hw.task_url))
            self._toast(f"已在系统浏览器打开作业「{hw.title}」")
