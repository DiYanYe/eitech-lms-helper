from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QLabel, QListWidgetItem

from app.core.api.courses import course_key
from app.ui.widgets import button, heading, item_list, row


class CourseManageDialog(QDialog):
    def __init__(self, courses, selected_keys, parent=None):
        super().__init__(parent, objectName="CourseManager", windowTitle="管理课程")
        self.setMinimumSize(480, 540)
        layout = heading(self, "选择需要关注的课程",
                         "只查询已关注课程的作业，选中课程后加载资料目录。\n"
                         "取消关注会停止该课任务，保留磁盘上的目录快照、下载记录和文件。", (28, 24, 28, 20))
        self._list = item_list("CourseList")
        self._items = []
        for course in courses:
            key = course_key(course)
            item = QListWidgetItem(course.name, self._list)
            item.setCheckState(Qt.Checked if key in selected_keys else Qt.Unchecked)
            self._items.append((item, key))
        layout.addWidget(self._list, 1)
        self._count = QLabel(objectName="Muted")
        layout.addLayout(row(self._count, None, button("取消", self.reject), button("保存", self.accept, style="Primary")))
        self._list.itemChanged.connect(self._sync_count)
        self._sync_count()

    def _sync_count(self):
        self._count.setText(f"已选 {len(self.selected_keys())} 门课程")

    def selected_keys(self):
        return {key for item, key in self._items if item.checkState() == Qt.Checked}


class CloseConfirmDialog(QDialog):
    def __init__(self, downloading, tray_available, parent=None):
        super().__init__(parent, objectName="CloseAsk", windowTitle="关闭窗口", minimumWidth=430)
        self.choice = None
        text = "可以将程序最小化到系统托盘在后台继续运行，也可以完全退出程序。"
        if downloading:
            text += "\n当前有下载任务进行中，最小化到托盘后下载将继续。"
        layout = heading(self, self.windowTitle(), text, (28, 24, 28, 20))
        self._remember = QCheckBox("记住我的选择，以后不再询问")
        layout.addWidget(self._remember)
        layout.addSpacing(6)
        tray = button("最小化到托盘", lambda: self._done("tray"), style="Primary", default=True)
        layout.addLayout(row(None, button("完全退出", lambda: self._done("exit")), tray))
        if not tray_available:
            tray.hide()

    def _done(self, choice):
        self.choice = choice
        self.accept()

    def remember(self):
        return self._remember.isChecked()
