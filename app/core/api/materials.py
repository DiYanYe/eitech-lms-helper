"""按层读取资料，只有当前会话返回的目录可用于下载。"""
import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import quote

from bs4 import BeautifulSoup

from app import config
from app.core.api.courses import course_key, material_page_url, now_ms, open_study_page
from app.core.session import ChaoxingSession

# toOpen('name','type',dataId,'loadurl','objectId','url',flag,source,'clazzid','enc','video_type','t','')
_TOOPEN_RE = re.compile(
    r"toOpen\(\s*'((?:[^'\\]|\\.)*)'\s*,\s*'([^']*)'\s*,\s*(\d+)\s*,"
    r"\s*'((?:[^'\\]|\\.)*)'\s*,\s*'((?:[^'\\]|\\.)*)'\s*,\s*'((?:[^'\\]|\\.)*)'\s*,"
    r"\s*(\d+)\s*,\s*(\d+)\s*,\s*'([^']*)'\s*,\s*'([^']*)'"
)
_TOTAL_RE = re.compile(r"当前页共\s*(\d+)\s*个")          # 注意：这是“每页条数”，不是该层总数
_CLICK = re.compile(r"toOpen\(")

_MONTH_TIME = (r"(\d{1,2})\s*[-/月]\s*(\d{1,2})\s*日?[\sT]*"
               r"(\d{1,2}):(\d{2})(?::(\d{2}))?")
_DATE_FULL_RE = re.compile(r"(\d{4})\s*[-/年]\s*" + _MONTH_TIME)
_DATE_SHORT_RE = re.compile(r"(?<!\d)" + _MONTH_TIME)
_TIME_HINT_RE = re.compile(r"time|date|upload|create", re.I)

FOLDER_TYPE = "afolder"
SPECIAL_TYPES = {"tch-courseware"}  # “教师课件”目录：产品决策不下载，仅列出不遍历


@dataclass
class MaterialNode:
    name: str
    node_type: str            # afolder/pdf/pptx/docx/tch-courseware/mp4...
    data_id: str
    object_id: str
    is_down: bool             # 教师是否允许下载（isdown 属性；0=平台不提供下载按钮）
    size_text: str
    relative_path: str        # 相对“资料”根的路径（含文件名，/ 分隔）
    loadurl: str = field(default="", repr=False, compare=False)
    url: str = field(default="", repr=False, compare=False)
    special: bool = False
    remote_mtime: int = None  # 平台上传时间（Unix 秒；解析失败为 None）
    remote_time_text: str = ""  # 平台时间原文（用于排查/展示）
    children: list = field(default_factory=list)


@dataclass
class MaterialTree:
    nodes: list               # 展平的全部节点（含文件夹）
    coursedata_enc: str
    total_declared: int       # 根目录合并分页后的条数
    todos: list
    totals_match: bool = True  # 各层分页完整性对账（False = 达 MAX_PAGES 未终止，可能漏文件）
    pagination_param: str = ""  # 翻页参数名（2026-09-26 矩阵实证：pages；总页数取层内 totalPages 隐藏域）
    roots: list = field(default_factory=list)


def root_url(course, stuenc):
    return f"{material_page_url(course)}&stuenc={stuenc}"


def _folder_url(base: str, folder: MaterialNode, enc: str) -> str:
    return (f"{base}&dataName={quote(folder.name, safe='')}&dataId={folder.data_id}"
            f"&type=1&parent=&flag=0&enc={enc}&microTopicId=0"
            f"&t={now_ms()}&isAjax=isAjax")


def _extract_html(resp_text: str) -> str:
    """遍历 XHR 响应可能是 HTML 片段或 JSON 包装，统一取出含 dataBody 的 HTML。"""
    text = (resp_text or "").strip()
    if not text.startswith(("{", "[")):
        return text
    try:
        obj = json.loads(text)
    except ValueError:
        return text
    if not isinstance(obj, dict):
        return text
    # 优先检查约定字段，再从嵌套的响应里找资料列表。
    for key in ("data", "html", "content", "result", "msg", "info"):
        value = obj.get(key)
        if isinstance(value, str) and "dataBody" in value:
            return value
    stack = list(obj.values())
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            stack.extend(cur.values())
        elif isinstance(cur, str) and "dataBody" in cur:
            return cur
    return text


def _attr(attrs, key, default=""):
    val = attrs.get(key, default)
    return (" ".join(val) if isinstance(val, list) else str(val)).strip()


def _parse_time_text(text):
    """省略年份时，超过明天的日期推为去年；保留原文供跨年比较。"""
    full = _DATE_FULL_RE.search(text or "")
    match = full or _DATE_SHORT_RE.search(text or "")
    if match:
        year = int(full[1]) if full else datetime.now().year
        try:
            dt = datetime(year, *map(int, match.groups("0")[-5:]))
            if not full and dt.timestamp() > time.time() + 86400:
                dt = dt.replace(year=year - 1)
            return int(dt.timestamp())
        except ValueError:
            return None


def _extract_row_time(ul):
    if (column := ul.find("li", class_="dataBody_time_stu")) is not None:
        text = column.get_text(" ", strip=True)
        return _parse_time_text(text), text
    hints = [_attr(ul.attrs, k) for k in ul.attrs if k.startswith("data-") and _TIME_HINT_RE.search(k)]
    hints.extend(li.get_text(" ", strip=True) for li in ul.find_all("li", class_=_TIME_HINT_RE))
    for text in hints:
        if ts := _parse_time_text(text):
            return ts, text
    text = ul.get_text(" ", strip=True)
    if name := _attr(ul.attrs, "dataname"):
        text = text.replace(name, " ")
    if ts := _parse_time_text(text):
        return ts, (_DATE_FULL_RE.search(text) or _DATE_SHORT_RE.search(text))[0]
    return None, ""


def _object_id(value):
    value = value.strip()
    if value.lower() in {"null", "none", "undefined", "-1"} or not value.strip("0-"):
        return ""
    return value


def parse_datalist(html: str, parent_path: str = ""):
    """解析资料列表 HTML → (节点列表, coursedata_enc)。"""
    return _parse_page(html, parent_path)[:2]


def _parse_page(html, parent_path):
    soup = BeautifulSoup(html, "lxml")
    pages = soup.find("input", id="totalPages")
    text = _attr(pages.attrs, "value") if pages is not None else None
    if text is not None and not text.isdecimal():
        raise ValueError("无法识别资料列表的总页数")
    declared = int(text) if text else None
    nodes, enc = [], ""
    for ul in soup.select("ul.dataBody_td"):
        attrs = ul.attrs
        ntype = _attr(attrs, "type")
        data_id = _attr(attrs, "id")
        name = _attr(attrs, "dataname") or "未命名"
        is_down = _attr(attrs, "isdown", "1" if ntype == FOLDER_TYPE else "0") == "1"
        size_li = ul.find("li", class_="dataBody_size_stu")
        size_text = size_li.get_text(" ", strip=True) if size_li else ""
        remote_ts, remote_text = _extract_row_time(ul)
        object_id = _object_id(_attr(attrs, "objectid"))
        loadurl = url = ""
        click = ul.get("onclick") or ""
        if "toOpen" not in click:
            target = ul.find(attrs={"onclick": _CLICK})
            click = target.get("onclick") if target else (str(ul) if not enc else "")
        m = _TOOPEN_RE.search(click)
        if m:
            loadurl, obj, url = (v.replace("\\'", "'") for v in m.group(4, 5, 6))
            object_id = _object_id(obj) or object_id
            enc = enc or m[10]
        nodes.append(MaterialNode(name, ntype, data_id, object_id, is_down, size_text,
                                  parent_path + name.replace("/", "_"), loadurl, url,
                                  ntype in SPECIAL_TYPES, remote_ts, remote_text))
    return nodes, enc, declared


def read_page(ses, url, referer):
    resp = ses.get(url, headers={"Referer": referer})
    resp.raise_for_status()
    return _extract_html(resp.text)


def paginate(ses, url, referer, prefix, first, declared, param, limit, second=None):
    """层内按 ID 去重。只有缺少 totalPages 时才用满页探测。探针可复用第二页。"""
    nodes, seen = list(first), {n.data_id for n in first}
    enc = ""
    if declared is None and len(first) < config.PAGE_SIZE:
        return nodes, enc, 1, True, "第 1 页未满页"
    if declared is not None and declared <= 1:
        return nodes, enc, 1, True, "已达到声明页数"
    for page in range(2, limit + 1):
        if page == 2 and second is not None:
            rows = second
        else:
            html = read_page(ses, f"{url}&{param}={page}", referer)
            rows, token = parse_datalist(html, prefix)
            enc = enc or token
        before = len(nodes)
        for node in rows:
            if node.data_id and node.data_id not in seen:
                nodes.append(node)
                seen.add(node.data_id)
        if len(nodes) == before:
            return nodes, enc, page, declared is None, "该页无新行"
        if page == declared:
            return nodes, enc, page, True, "已达到声明页数"
        if declared is None and len(rows) < config.PAGE_SIZE:
            return nodes, enc, page, True, "末页不满页"
    return nodes, enc, limit, False, f"达到 MAX_PAGES={limit} 上限"


def _fetch_paged(ses, first_url, referer, parent_path=""):
    html = read_page(ses, first_url, referer)
    first, enc, pages = _parse_page(html, parent_path)
    if not first and pages is None and not any(s in html for s in ("暂无资料", "暂无数据", "没有资料", "空文件夹")):
        return [], enc, 0, False
    rows, token, _, complete, _ = paginate(ses, first_url, referer, parent_path, first, pages,
                                           config.PAGES_PARAM, config.MAX_PAGES)
    return rows, enc or token, pages or 0, complete


def fetch_tree(ses: ChaoxingSession, course, stuenc: str) -> MaterialTree:
    """仅供命令行验证与基准。桌面端使用 Catalog。"""
    base = root_url(course, stuenc)
    roots, enc, _, complete = _fetch_paged(ses, base, base)
    tree = MaterialTree([], enc, len(roots), [], complete, config.PAGES_PARAM, roots)
    if not enc:
        tree.todos.append("根页面未提取到 coursedata-enc（toOpen 解析失败）")
    if not complete:
        tree.todos.append("根目录分页未完成")
    visited = set()
    todo = list(reversed(roots))
    while todo:
        node = todo.pop()
        tree.nodes.append(node)
        if not enc or not can_expand(node):
            continue
        if node.data_id in visited:
            tree.totals_match = False
            tree.todos.append("目录重复或循环，已停止该分支")
            continue
        visited.add(node.data_id)
        url = _folder_url(base, node, enc)
        node.children, _, _, complete = _fetch_paged(ses, url, base, node.relative_path + "/")
        if not complete:
            tree.totals_match = False
            tree.todos.append(f"文件夹“{node.relative_path}”分页不完整")
        todo.extend(reversed(node.children))
    return tree


def selectable(node):
    return bool(node.data_id and node.is_down and not node.special and node.node_type not in SPECIAL_TYPES)


def can_expand(node):
    return node.node_type == FOLDER_TYPE and selectable(node)


@dataclass
class Selection:
    """课程内按资料 ID 路径记勾选例外。未知子节点继承最近一级规则。"""
    default: bool = True
    rules: dict = field(default_factory=dict)

    def copy(self):
        return Selection(self.default, self.rules.copy())

    def includes(self, path):
        while path:
            if path in self.rules:
                return self.rules[path]
            path = path[:-1]
        return self.default

    def set(self, path, on):
        self.rules = {p: val for p, val in self.rules.items() if p[:len(path)] != path}
        if not path:
            self.default = on
        elif self.includes(path[:-1]) != on:
            self.rules[path] = on

    def descend(self, path):
        return self.includes(path) or any(v and p[:len(path)] == path for p, v in self.rules.items())


# 快照只存渲染所需字段。不得将 enc、直链、原始 HTML 或会话写入数据库。
_COLUMNS = ("name", "node_type", "data_id", "object_id", "is_down", "size_text",
            "relative_path", "special", "remote_mtime", "remote_time_text")


class Catalog:
    """同一门课的逐层查询。磁盘快照只供展示，下载从当前会话的列表解析。"""

    def __init__(self, session, course, storage):
        self.session, self.course, self.storage = session, course, storage
        self.key = course_key(course)
        self.base = self.enc = ""

    def _key(self, folder):
        return (self.session.account, self.key,
                f"{folder.data_id}|{folder.relative_path}" if folder else "")

    def snapshot(self, folder):
        cached = self.storage and self.storage.cached_layer(*self._key(folder))
        if cached:
            fetched, rows = cached
            return fetched, [MaterialNode(**{col: row[col] for col in _COLUMNS}) for row in rows]

    def read(self, folder=None):
        if folder and not can_expand(folder):
            raise ValueError("无效的资料文件夹")
        if not self.base:
            self.base = root_url(self.course, open_study_page(self.session, self.course).stuenc)
        if folder and not self.enc:
            self.read()
            if not self.enc:
                raise ValueError("未获取到资料目录授权，请刷新课程")

        cache_key = self._key(folder)

        def fetch():
            url = _folder_url(self.base, folder, self.enc) if folder else self.base
            prefix = folder.relative_path + "/" if folder else ""
            rows, enc, _, complete = _fetch_paged(self.session, url, self.base, prefix)
            if not complete:
                raise ValueError("目录分页不完整，请刷新后重试")
            if not folder and not enc and any(map(can_expand, rows)):
                raise ValueError("资料目录授权缺失，请刷新课程")
            self.session.check()
            if self.storage:
                payload = [{col: getattr(n, col) for col in _COLUMNS} for n in rows]
                try:
                    self.storage.cache_layer(*cache_key, payload)
                except sqlite3.Error:
                    # 快照写入失败只影响下次首屏，下载索引的写入仍须严格检查。
                    self.storage = None
            return rows, enc

        shared_key = (self.key, "listing", cache_key[2])
        nodes, enc = self.session.shared(shared_key, config.LISTING_TTL, fetch)
        if not folder:
            self.enc = enc
        return nodes

    def read_path(self, path):
        # 展开缓存中的目录时逐级核对新列表，已被移除或禁用的旧目录不能继续访问。
        if len(set(path)) != len(path):
            raise ValueError("检测到目录循环，请刷新课程")
        nodes = self.read()
        for data_id in path:
            folder = next((n for n in nodes if n.data_id == data_id), None)
            if not folder or not can_expand(folder):
                raise ValueError("目录已变更，请刷新上级目录")
            nodes = self.read(folder)
        return nodes

    def collect(self, selection, progress=None):
        """只进入选中的分支，显式区分空文件夹与文件。目录循环不允许静默漏项。"""
        files, folders = {}, set()
        todo = [(node, ()) for node in reversed(self.read())]
        while todo:
            self.session.check()
            node, parent = todo.pop()
            if not selectable(node):
                continue
            path = parent + (node.data_id,)
            if node.node_type == FOLDER_TYPE:
                if not selection.descend(path):
                    continue
                if node.data_id in folders:
                    raise ValueError("检测到重复的文件夹，请刷新后重试")
                folders.add(node.data_id)
                if progress:
                    progress(len(folders), len(files))
                todo.extend((child, path) for child in reversed(self.read(node)))
            elif selection.includes(path):
                files.setdefault((node.data_id, node.relative_path), node)
        return list(files.values())
