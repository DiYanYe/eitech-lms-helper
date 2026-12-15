import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path
from functools import lru_cache

_ZERO_WIDTH = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_ILLEGAL = re.compile(r'[\\/:*?"<>|\r\n\t]')


def path_key(path):
    """统一 Windows 路径大小写、斜线和相对路径。"""
    return os.path.normcase(os.path.abspath(path))


def sanitize_filename(name: str, max_len: int = 150) -> str:
    """清洗文件/文件夹名中的 Windows 非法字符。"""
    name = _ZERO_WIDTH.sub("", name or "").strip()
    name = _ILLEGAL.sub("_", name).strip(" .")
    name = name[:max_len].rstrip(" .") or "未命名"
    if re.match(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", name, re.I):
        name = "_" + name
    return name


@lru_cache(maxsize=1024)
def parse_size_text(text: str):
    """把 '14KB' / '3MB' 等展示文本解析为近似字节数；无法解析返回 None。"""
    match = re.search(r"(\d+(?:\.\d+)?)\s*(GB|MB|KB|B)", text or "", re.I)
    if match:
        unit = ("B", "KB", "MB", "GB").index(match[2].upper())
        return int(float(match[1]) * 1024**unit)


def clean_text(s: str) -> str:
    return " ".join(_ZERO_WIDTH.sub("", s or "").split())


@contextmanager
def staged_file(dest):
    """独占创建同目录临时文件。调用方关闭句柄并提交，失败只清理本次写入。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".eitech-", suffix=".part", delete=False)
    part = Path(temp.name)
    try:
        with temp:
            yield temp, part
    finally:
        part.unlink(missing_ok=True)
