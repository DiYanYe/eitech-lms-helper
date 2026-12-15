"""全局 Qt 样式与状态色。"""
from app import config

# 勾选态指示器内的白色对勾（assets/ 目录素材；文件缺失时优雅退化为纯红底色块）
_CHECK_SVG = (config.ASSET_DIR / "check-white.svg").as_posix()

_APP_QSS = """
* { font-family: 'Microsoft YaHei UI', 'Microsoft YaHei', sans-serif; outline: none; }
QWidget#Page, QDialog#CourseManager, QDialog#CloseAsk { background: #FAF7F4; }

/* 侧边栏 */
QWidget#Sidebar { background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #3A030B, stop:1 #1D0106); }
QLabel#Brand { color: #F7EDEA; font-size: 16px; font-weight: 700; }
QLabel#BrandDot { background: #FDB837; border-radius: 5px; }
QLabel#BrandSub { color: rgba(247,237,234,128); font-size: 11px; }
QPushButton#NavButton {
    color: rgba(247,237,234,185); background: transparent; border: none;
    text-align: left; padding: 10px 12px; border-radius: 9px; font-size: 13px;
}
QPushButton#NavButton:hover { background: rgba(255,255,255,15); }
QPushButton#NavButton:checked {
    background: rgba(253,184,55,33); color: #FDB837; font-weight: 600;
    border-left: 3px solid #FDB837; padding-left: 9px;
}
QLabel#NavBadge { background: #92071C; color: white; font-size: 11px; font-weight: 600; border-radius: 9px; padding: 1px 7px; }
QLabel#DemoBadge {
    color: rgba(253,184,55,217); background: rgba(253,184,55,13); font-size: 11px;
    border: 1px solid rgba(253,184,55,77); border-radius: 8px; padding: 7px 10px;
}
QLabel#Avatar { background: rgba(253,184,55,38); color: #FDB837; border-radius: 14px; font-size: 12px; font-weight: 700; }
QLabel#UserChipName { color: rgba(247,237,234,153); font-size: 12px; }

/* 共用面板和按钮 */
QLabel#PageTitle { font-size: 20px; font-weight: 700; color: #241A1D; }
QLabel#Muted { color: #8A8378; font-size: 12.5px; }
QLabel#StatValue { font-size: 22px; font-weight: 800; color: #241A1D; }
QFrame#Card, QFrame#DirBox, QPushButton#Ghost, QPushButton#Sel,
QMenu#CourseMenu, QMenu#TrayMenu, QTreeView, QTableView, QListWidget#CourseList {
    background: white; border: 1px solid rgba(170,169,161,107); border-radius: 9px;
}
QFrame#Card, QTreeView, QTableView { border-radius: 14px; }
QFrame#VLine { background: rgba(170,169,161,107); }
QLabel#Banner {
    background: rgba(146,7,28,20); color: #92071C;
    border: 1px solid rgba(146,7,28,46); border-radius: 10px;
    padding: 12px 16px; font-size: 13.5px;
}
QLabel#Toast {
    background: #2B060F; color: #F7EDEA; font-size: 13px;
    border-left: 3px solid #FDB837; border-radius: 10px; padding: 11px 18px;
}

QPushButton#Primary, QPushButton#Ghost, QPushButton#DangerGhost, QPushButton#Sel {
    font-weight: 600; border-radius: 9px;
}
QPushButton#Primary { background: #92071C; color: white; border: none; padding: 9px 20px; font-size: 13.5px; }
QPushButton#Primary:hover { background: #7A0617; }
QPushButton#Primary:disabled { background: rgba(170,169,161,128); }
QPushButton#Ghost, QPushButton#DangerGhost { padding: 8px 16px; font-size: 13px; }
QPushButton#Ghost { color: #5C534E; }
QPushButton#Ghost:hover { border-color: #92071C; color: #92071C; }
QPushButton#DangerGhost { background: rgba(146,7,28,20); color: #92071C; border: none; }
QPushButton#DangerGhost:hover { background: rgba(146,7,28,31); }
QPushButton#Sel { padding: 8px 14px; color: #241A1D; }
QPushButton#Sel:hover { border-color: #92071C; }
QMenu#CourseMenu, QMenu#TrayMenu { border-radius: 10px; padding: 6px; }
QMenu#CourseMenu::item, QMenu#TrayMenu::item {
    background: transparent; color: #241A1D; padding: 9px 26px 9px 14px; border-radius: 8px; font-size: 13.5px;
}
QMenu#CourseMenu::item:selected, QMenu#TrayMenu::item:selected { background: rgba(146,7,28,20); color: #92071C; font-weight: 600; }
QMenu#CourseMenu::separator, QMenu#TrayMenu::separator { height: 1px; background: rgba(170,169,161,51); margin: 4px 8px; }
QLabel#DirPath { color: #241A1D; font-family: 'Consolas'; font-size: 12px; }

/* 表格和列表 */
QTreeView, QTableView, QListWidget#CourseList { font-size: 13.5px; color: #241A1D; }
QHeaderView::section {
    background: #FAF7F4; color: #8A8378; border: none;
    border-bottom: 1px solid rgba(170,169,161,107);
    padding: 8px; font-weight: 600; font-size: 11.5px;
}
QTreeView#MatTree::item { padding: 5px 12px; }
QTreeView::item:hover, QTableView::item:hover, QListWidget#CourseList::item:hover { background: rgba(146,7,28,10); }
QTreeView::item:selected { background: transparent; color: #241A1D; }
QTableView::item { padding: 8px 6px; border-bottom: 1px solid rgba(170,169,161,51); }
QTableView::item:selected { background: rgba(253,184,55,46); color: #241A1D; }

QListWidget#LoginSteps { background: transparent; border: none; font-size: 13.5px; color: #5C534E; }
QListWidget#LoginSteps::item { padding: 6px 2px; }
QListWidget#CourseList { border-radius: 12px; padding: 6px; }
QListWidget#CourseList::item { padding: 7px 8px; border-radius: 8px; margin: 1px 2px; }
QTreeView#MatTree::indicator, QListWidget#CourseList::indicator, QCheckBox::indicator {
    width: 17px; height: 17px; border: 1.5px solid #B5AEA5; border-radius: 5px; background: #FFFFFF;
}
QTreeView#MatTree::indicator, QListWidget#CourseList::indicator { margin-right: 4px; }
QTreeView#MatTree::indicator:hover, QListWidget#CourseList::indicator:hover, QCheckBox::indicator:hover {
    border-color: #92071C;
}
QTreeView#MatTree::indicator:checked, QListWidget#CourseList::indicator:checked, QCheckBox::indicator:checked {
    background: #92071C; border-color: #92071C; image: url("%%CHECK%%");
}
QTreeView#MatTree::indicator:indeterminate { background: #FDB837; border-color: #B67A13; }

/* ---------- 滚动条（全局细圆角，替换原生粗矩形） ---------- */
QScrollBar { background: transparent; margin: 2px; }
QScrollBar:vertical { width: 9px; }
QScrollBar:horizontal { height: 9px; }
QScrollBar::handle { background: rgba(170,169,161,150); border-radius: 4px; }
QScrollBar::handle:vertical { min-height: 28px; }
QScrollBar::handle:horizontal { min-width: 28px; }
QScrollBar::handle:hover { background: #8A8378; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
"""

APP_QSS = _APP_QSS.replace("%%CHECK%%", _CHECK_SVG)


_NEUTRAL, _ATTENTION, _ACTIVE = "#6E6A62", "#92071C", "#7A5200"
_STATUS = {
    "queued": ("排队中", _NEUTRAL), "scanning": ("核对目录", _ACTIVE), "running": ("下载中", _ACTIVE),
    "done": ("完成", _NEUTRAL), "reused": ("已复用", _NEUTRAL), "updated": ("已更新", _ACTIVE),
    "conflict": ("待确认", _ATTENTION), "failed": ("失败", _ATTENTION), "forbidden": ("禁止下载", _ATTENTION),
    "cancelled": ("已取消", _NEUTRAL), "skip_empty": ("跳过（无新增）", _NEUTRAL),
    "skip_record": ("跳过（记录）", _NEUTRAL), "skip_exist": ("跳过（已存在）", _NEUTRAL),
    "未交": ("未交", _ATTENTION), "待批阅": ("待批阅", _ACTIVE),
}


def status_label(status):
    return _STATUS.get(status, (status, _NEUTRAL))


def fmt_bytes(n) -> str:
    """字节数 → 人类可读大小文本。"""
    if not n:
        return ""
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
