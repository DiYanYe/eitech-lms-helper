"""页面间共用的布局与控件。"""
import time

from PySide6.QtCore import QMargins, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QPainterPath, QRegion
from PySide6.QtWidgets import (
    QHBoxLayout, QHeaderView, QLabel, QListWidget, QMenu, QPushButton,
    QTableView, QVBoxLayout, QWidget,
)


def row(*items, parent=None, spacing=-1, margins=None):
    """None 表示弹性空白，(控件, 权重) 指定可伸展的控件。"""
    layout = QHBoxLayout(parent, spacing=spacing)
    if margins is not None:
        layout.setContentsMargins(*margins)
    for item in items:
        if item is None:
            layout.addStretch()
        elif isinstance(item, tuple):
            layout.addWidget(*item)
        else:
            layout.addWidget(item)
    return layout


def button(text, callback, tip="", style="Ghost", **options):
    return QPushButton(text, clicked=callback, toolTip=tip, objectName=style, **options)


def heading(parent, title, hint, margins, spacing=10):
    layout = QVBoxLayout(parent, contentsMargins=QMargins(*margins), spacing=spacing)
    layout.addWidget(QLabel(title, objectName="PageTitle"))
    layout.addWidget(QLabel(hint, objectName="Muted", wordWrap=True))
    return layout


def page_shell(widget, title, hint, max_width=1080):
    widget.setObjectName("Page")
    content = QWidget(maximumWidth=max_width)
    row(None, (content, 1), None, parent=widget, margins=(0, 0, 0, 0), spacing=0)
    return heading(content, title, hint, (28, 24, 28, 28), 12)


def item_list(name):
    return QListWidget(objectName=name, selectionMode=QListWidget.NoSelection, focusPolicy=Qt.NoFocus)


def bold(item, on=True):
    font = item.font()
    font.setBold(on)
    item.setFont(font)


def rounded_menu(parent, name):
    menu = QMenu(parent, objectName=name)
    menu.setWindowFlags(menu.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
    menu.setAttribute(Qt.WA_TranslucentBackground)
    return menu


class RoundedHeader(QHeaderView):
    """用部件级遮罩保留卡片上方两个圆角，样式引擎会重置 painter 裁剪。"""

    def __init__(self, parent=None, radius=13):
        super().__init__(Qt.Horizontal, parent)
        self._radius = radius

    def resizeEvent(self, event):
        super().resizeEvent(event)
        w, h, r = self.width(), self.height(), self._radius
        if min(w, h, r) > 0:
            path = QPainterPath()
            path.moveTo(0, h)
            path.lineTo(0, r)
            path.quadTo(0, 0, r, 0)
            path.lineTo(w - r, 0)
            path.quadTo(w, 0, w, r)
            path.lineTo(w, h)
            self.setMask(QRegion(path.toFillPolygon().toPolygon()))


def add_table(layout, table, stretch, precision=1000):
    header = RoundedHeader(table)
    table.setHorizontalHeader(header)
    header.setResizeContentsPrecision(precision)
    header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    header.setSectionResizeMode(QHeaderView.ResizeToContents)
    for col in stretch:
        header.setSectionResizeMode(col, QHeaderView.Stretch)
    table.verticalHeader().hide()
    table.setShowGrid(False)
    table.setEditTriggers(QTableView.NoEditTriggers)
    table.setSelectionBehavior(QTableView.SelectRows)
    table.setSelectionMode(QTableView.SingleSelection)
    layout.addWidget(table, 1)


class NavButton(QPushButton):
    def __init__(self, text, parent=None):
        super().__init__(text, parent, objectName="NavButton", checkable=True, cursor=Qt.PointingHandCursor)
        self._badge = QLabel("0", objectName="NavBadge", visible=False)
        row(None, self._badge, parent=self, margins=(0, 0, 12, 0)).setAlignment(self._badge, Qt.AlignVCenter)

    def set_badge(self, count):
        self._badge.setText(str(count))
        self._badge.setVisible(bool(count))


class UserChip(QWidget):
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent, cursor=Qt.PointingHandCursor)
        self.avatar = QLabel("?", objectName="Avatar", alignment=Qt.AlignCenter)
        self.avatar.setFixedSize(28, 28)
        self.name = QLabel("未登录", objectName="UserChipName")
        row(self.avatar, self.name, None, parent=self, margins=(8, 8, 8, 8), spacing=9)

    def set_user(self, display):
        self.avatar.setText(display[:1] or "?")
        self.name.setText(display)

    def mousePressEvent(self, event):
        self.clicked.emit()


class ElidedLabel(QLabel):
    def set_full_text(self, text):
        self.setToolTip(text)
        self._refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh()

    def _refresh(self):
        self.setText(self.fontMetrics().elidedText(self.toolTip(), Qt.ElideMiddle, max(self.width() - 2, 40)))


class ToastHost(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout = QVBoxLayout(self, contentsMargins=QMargins(0, 22, 24, 0), spacing=9)
        layout.setAlignment(Qt.AlignTop)
        layout.setSizeConstraint(QVBoxLayout.SetNoConstraint)

    def toast(self, text):
        label = QLabel(text, objectName="Toast")
        self.layout().insertWidget(0, label, 0, Qt.AlignRight)
        QTimer.singleShot(2600, label, label.deleteLater)


class CoursePicker(QPushButton):
    picked = Signal(int)
    manage_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent, objectName="Sel", cursor=Qt.PointingHandCursor, clicked=self.show_menu)
        self._closed_at = -1
        self.set_items([], -1)

    def set_items(self, items, index=0):
        self._items = list(items)
        self.set_index(index)

    def set_index(self, index):
        self._index = index
        name = self._items[index] if 0 <= index < len(self._items) else "选择课程"
        self.setText(f"{name}   ▾")

    def current_index(self):
        return self._index

    def show_menu(self):
        if time.monotonic() - self._closed_at < .3:  # 拦截关闭菜单后 Qt 重放的点击
            return
        menu = rounded_menu(self, "CourseMenu")
        menu.setMinimumWidth(max(self.width(), 200))
        for i, name in enumerate(self._items):
            current = i == self._index
            action = menu.addAction(("✓  " if current else "　  ") + name)
            action.setData(i)
            if current:
                bold(action)
        if self._items:
            menu.addSeparator()
        manage = menu.addAction("⚙  管理课程…")
        chosen = menu.exec(self.mapToGlobal(QPoint(0, self.height() + 4)))
        self._closed_at = time.monotonic()
        menu.deleteLater()
        if chosen is manage:
            self.manage_requested.emit()
        elif chosen and chosen.data() != self._index:
            self.set_index(chosen.data())
            self.picked.emit(self._index)
