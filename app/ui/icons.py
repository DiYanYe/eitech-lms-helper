"""SVG 文件图标，缺失时按扩展名绘制徽章。"""
from functools import cache

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from app.config import ASSET_DIR

_TYPES = {ext: name for name, exts in (
    ("pdf", ["pdf"]), ("doc", ["doc", "docx"]), ("ppt", ["ppt", "pptx"]),
    ("video", ["mp4", "mov", "avi", "mkv", "flv"]), ("audio", ["mp3", "wav", "m4a", "flac", "aac"])
) for ext in exts}


@cache
def file_icon(ext):
    ext = (ext or "").lower()
    if ext in _TYPES:
        path = ASSET_DIR / f"filetype-{_TYPES[ext]}.svg"
        if path.exists() and (svg := QSvgRenderer(str(path))).isValid():
            pixmap = QPixmap(44, 44)
            pixmap.fill(Qt.transparent)
            with QPainter(pixmap) as painter:
                svg.render(painter)
            pixmap.setDevicePixelRatio(2)
            return QIcon(pixmap)
    return _badge((ext[:4] or "file").upper(), 44, 1, 10, 12, "#F1EFEA", "#6E6A62")


@cache
def app_icon():
    for name in ("logo.png", "logo.ico", "logo.svg"):
        path = ASSET_DIR / name
        if path.exists() and not (icon := QIcon(str(path))).isNull():
            return icon
    return _badge("东", 128, 2, 28, 72, "#92071C", "#FFFFFF")


def _badge(text, size, pad, radius, pixels, background, foreground):
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(background))
        painter.drawRoundedRect(pad, pad, size - 2 * pad, size - 2 * pad, radius, radius)
        painter.setPen(QColor(foreground))
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(pixels)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(pixmap.rect(), Qt.AlignCenter, text)
    pixmap.setDevicePixelRatio(2 if size == 44 else 1)
    return QIcon(pixmap)
