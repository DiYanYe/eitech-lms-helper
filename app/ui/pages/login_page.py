from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QFrame, QLabel, QWidget

from app.ui.widgets import bold, button, heading, item_list, row
from app.ui.workers import LoginWorker, wait_on_exit


class LoginPage(QWidget):
    login_success = Signal(object, str)

    def __init__(self, parent=None):
        super().__init__(parent, objectName="Page")
        self._worker, self._auto = None, False
        card = QFrame(objectName="Card")
        card.setFixedWidth(640)
        outer = row(None, card, None, parent=self, margins=(0, 0, 0, 0))
        outer.setAlignment(card, Qt.AlignVCenter)
        layout = heading(card, "登录超星学习通（校园版）",
                         "点击下方按钮将打开 Edge 或 Chrome 浏览器（自动检测），跳转学校统一身份认证（CAS）手动完成登录\n"
                         "（重新登录同样会打开浏览器，不会复用本地缓存）；启动时会先用本地缓存自动尝试。\n"
                         "登录成功后会话 Cookie 以 DPAPI 加密缓存，仅当前 Windows 用户可解密，失效后自动重新引导。",
                         (36, 32, 36, 28))
        layout.addSpacing(6)
        self._steps = item_list("LoginSteps")
        self._steps.addItems(LoginWorker.STEPS)
        self._on_step()
        layout.addWidget(self._steps)
        self._banner = QLabel(objectName="Banner", wordWrap=True)
        self._banner.hide()
        layout.addWidget(self._banner)
        self._btn = button("启动浏览器登录", self.start, style="Primary")
        layout.addLayout(row(None, self._btn, None))

    def start(self):
        self._begin(False)

    def start_auto(self):
        self._begin(True)

    def _begin(self, auto):
        if self._worker:
            if self._worker.isRunning():
                return
            self._worker.wait()
            self._worker.deleteLater()
        self._auto = auto
        self._btn.setEnabled(False)
        self._btn.setText("正在自动登录…" if auto else "正在登录…")
        self._banner.hide()
        self._on_step()
        worker = self._worker = LoginWorker(self, auto=auto)
        worker.step_changed.connect(self._on_step)
        worker.login_success.connect(self._on_success)
        worker.login_failed.connect(self._on_failed)
        worker.start()

    def _on_step(self, idx=-1, state=""):
        for i, text in enumerate(LoginWorker.STEPS):
            item = self._steps.item(i)
            done = i < idx or (i == idx and state == "done")
            mark = "✔" if done else "…" if i == idx else str(i + 1)
            item.setText(f"{mark}   {text}")
            item.setForeground(QColor("#241A1D" if i <= idx else "#8A8378"))
            bold(item, done)

    def _finish(self, label, message):
        self._auto = False
        self._btn.setEnabled(True)
        self._btn.setText(label)
        self._banner.setText(message)
        self._banner.show()

    def _on_success(self, session, display_name):
        self._finish("重新登录", f"登录成功：{display_name}。会话 Cookie 已加密缓存（DPAPI）。")
        self.login_success.emit(session, display_name)

    def _on_failed(self, message):
        hint = f"自动登录未成功：{message}，请点击下方按钮手动登录" if self._auto else f"登录未完成：{message}"
        self._finish("启动浏览器登录", hint)

    def shutdown(self):
        if self._worker and self._worker.isRunning():
            self._worker.request_stop()
            wait_on_exit(self._worker)
