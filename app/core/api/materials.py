# -*- coding: utf-8 -*-
"""“资料”区目录树采集（新版 mooc2-ans/coursedata/stu-datalist 接口）。

依据 2026-09-25 实测：
- 根页面：stu-datalist?courseid=&clazzid=&cpi=&ut=s&stuenc=（完整 HTML）
- 文件夹遍历：同端点 XHR：&dataName=&dataId=&type=1&parent=&flag=0&enc={coursedata-enc}
  &microTopicId=0&isAjax=isAjax（URL 不变，AJAX 加载）
- 行结构：ul.dataBody_td，属性 type/id(=dataId)/dataname/objectid/loadurl/url/isdown；
  大小文本在 li.dataBody_size_stu；coursedata-enc 在 onclick=toOpen(...) 第 10 个参数
"""
import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import quote

from bs4 import BeautifulSoup

from app import config
from app.core.api.courses import course_key, open_study_page
from app.core.session import ChaoxingSession

# toOpen('name','type',dataId,'loadurl','objectId','url',flag,source,'clazzid','enc','video_type','t','')
_TOOPEN_RE = re.compile(
    r"toOpen\(\s*'((?:[^'\\]|\\.)*)'\s*,\s*'([^']*)'\s*,\s*(\d+)\s*,"
    r"\s*'((?:[^'\\]|\\.)*)'\s*,\s*'((?:[^'\\]|\\.)*)'\s*,\s*'((?:[^'\\]|\\.)*)'\s*,"
    r"\s*(\d+)\s*,\s*(\d+)\s*,\s*'([^']*)'\s*,\s*'([^']*)'"
)
_TOTAL_RE = re.compile(r"当前页共\s*(\d+)\s*个")          # 注意：这是“每页条数”，不是该层总数
_CLICK = re.compile(r"toOpen\(")

# 平台上传时间（2026-09-28 探针实测：li.dataBody_time_stu，文本形如 "09-07  08:29"，无年份）
# 注意：日与时间之间用 [\sT]* 紧贴匹配，不能写成 \s*日? 后再接 [\sT]+（贪婪 \s* 会吞掉分隔空格，
#       导致时:分被丢弃、时间被解析成当天 0 点）
_DATE_FULL_RE = re.compile(
    r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})\s*日?[\sT]*"
    r"(\d{1,2}):(\d{2})(?::(\d{2}))?")
_DATE_SHORT_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*[-/月]\s*(\d{1,2})\s*日?[\sT]*"
    r"(\d{1,2}):(\d{2})(?::(\d{2}))?")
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
    total_declared: int       # 根页第 1 页条数（“当前页共 N 个”是每页计数，非该层总数）
    todos: list
    totals_match: bool = True  # 各层分页完整性对账（False = 达 MAX_PAGES 未终止，可能漏文件）
    pagination_param: str = ""  # 翻页参数名（2026-09-26 矩阵实证：pages；总页数取层内 totalPages 隐藏域）
    roots: list = field(default_factory=list)  # 树形根节点（children 已挂好，GUI 直接渲染）


def root_url(course, stuenc: str) -> str:
    return (f"{config.STU_DATALIST}?courseid={course.course_id}"
            f"&clazzid={course.clazz_id}&cpi={course.cpi}&ut=s&stuenc={stuenc}")


def _folder_url(base: str, folder: MaterialNode, enc: str) -> str:
    return (f"{base}&dataName={quote(folder.name, safe='')}&dataId={folder.data_id}"
            f"&type=1&parent=&flag=0&enc={enc}&microTopicId=0"
            f"&t={int(time.time() * 1000)}&isAjax=isAjax")


def _extract_html(resp_text: str) -> str:
    """遍历 XHR 响应可能是 HTML 片段或 JSON 包装，统一取出含 dataBody 的 HTML。"""
    text = (resp_text or "").strip()
    if not text.startswith(("{", "[")):
        return text
    try:
        obj = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return text
    if isinstance(obj, dict):
        for key in ("data", "html", "content", "result", "msg", "info"):
            val = obj.get(key)
            if isinstance(val, str) and "dataBody" in val:
                return val
        stack = list(obj.values())
        while stack:  # 兜底：深度搜第一个含标记的字符串
            cur = stack.pop()
            if isinstance(cur, dict):
                stack.extend(cur.values())
            elif isinstance(cur, str) and "dataBody" in cur:
                return cur
    return text


def _attr(attrs: dict, key: str, default: str = "") -> str:
    val = attrs.get(key, default)
    if isinstance(val, list):
        val = " ".join(val)
    return str(val).strip()


def _parse_time_text(text: str):
    """容错解析平台时间文本 → Unix 秒；解析失败返回 None。

    平台格式实测为 "09-07  08:29"（月-日 时:分，无年份）：
    无年份时按“当前年”推定，若落到未来（超出 1 天缓冲）则回退一年，
    保证跨年边界（如 1 月看到 12-30）仍解析为上一次的真实上传时间。
    """
    if not text:
        return None
    m = _DATE_FULL_RE.search(text)
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh, mm, ss = m.group(4), m.group(5), m.group(6)
    else:
        m = _DATE_SHORT_RE.search(text)
        if not m:
            return None
        year, month, day = datetime.now().year, int(m.group(1)), int(m.group(2))
        hh, mm, ss = m.group(3), m.group(4), m.group(5)
    try:
        dt = datetime(year, month, day, int(hh or 0), int(mm or 0), int(ss or 0))
    except ValueError:
        return None
    if not _DATE_FULL_RE.search(text) and dt.timestamp() > time.time() + 86400:
        try:
            dt = dt.replace(year=year - 1)
        except ValueError:   # 闰日回退
            return None
    return int(dt.timestamp())


def _extract_row_time(ul) -> tuple:
    """从资料行提取平台上传时间 → (epoch|None, 原文)。

    优先使用实测的上传时间列。无该列时才考虑行属性和其他时间列
    → 行全文日期正则兜底（先剔除文件名，避免文件名里的日期误判）。
    任何失败都返回 (None, "")，绝不影响主解析。
    """
    column = ul.find("li", class_="dataBody_time_stu")
    if column is not None:
        text = column.get_text(" ", strip=True)
        return _parse_time_text(text), text
    for key in ul.attrs:
        if key.startswith("data-") and _TIME_HINT_RE.search(key):
            text = _attr(ul.attrs, key)
            ts = _parse_time_text(text)
            if ts:
                return ts, text
    for li in ul.find_all("li"):
        if not _TIME_HINT_RE.search(" ".join(li.get("class") or [])):
            continue
        text = li.get_text(" ", strip=True)
        ts = _parse_time_text(text)
        if ts:
            return ts, text
    text = ul.get_text(" ", strip=True)
    name = _attr(ul.attrs, "dataname")
    if name:
        text = text.replace(name, " ")
    ts = _parse_time_text(text)
    if ts:
        return ts, _DATE_FULL_RE.search(text).group(0) if _DATE_FULL_RE.search(text) \
            else _DATE_SHORT_RE.search(text).group(0)
    return None, ""


def _object_id(value):
    value = value.strip()
    if value.lower() in {"null", "none", "undefined", "-1"} or not value.strip("0-"):
        return ""
    return value


def parse_datalist(html: str, parent_path: str = ""):
    """解析资料列表 HTML → (节点列表, coursedata_enc)。"""
    nodes, enc, _ = _parse_page(html, parent_path)
    return nodes, enc


def _parse_page(html, parent_path):
    soup = BeautifulSoup(html, "lxml")
    pages = soup.find("input", id="totalPages")
    declared = None
    if pages is not None:
        text = _attr(pages.attrs, "value")
        if not text.isdecimal():
            raise ValueError("无法识别资料列表的总页数")
        declared = int(text)
    nodes: list = []
    enc = ""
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
            loadurl = m.group(4).replace("\\'", "'")
            object_id = _object_id(m.group(5).replace("\\'", "'")) or object_id
            url = m.group(6).replace("\\'", "'")
            enc = enc or m.group(10)
        nodes.append(MaterialNode(
            name=name, node_type=ntype, data_id=data_id, object_id=object_id,
            is_down=is_down, size_text=size_text,
            relative_path=parent_path + name.replace("/", "_"),
            loadurl=loadurl, url=url, special=(ntype in SPECIAL_TYPES),
            remote_mtime=remote_ts, remote_time_text=remote_text,
        ))
    return nodes, enc, declared


def _fetch_paged(ses: ChaoxingSession, first_url: str, referer: str, parent_path: str = ""):
    """拉取一层的全部条目：第 1 页 + 按 totalPages 精确翻页。

    parent_path：子层调用时传入父目录前缀（保证 relative_path 保留目录结构）。
    返回 (nodes, enc, total_pages, complete)。
    - 翻页（2026-09-26 实证）：层 HTML 隐藏域 id="totalPages" 给出总页数，
      用 &pages=N 逐页取（pageSize=30）；totalPages 缺失时按满页兜底持续翻页
    - complete=False：达到 MAX_PAGES 仍未终止（调用方应告警，可能漏文件）
    """
    resp = ses.get(first_url, headers={"Referer": referer})
    resp.raise_for_status()
    html = _extract_html(resp.text)
    nodes, enc, declared = _parse_page(html, parent_path)
    total_pages = declared or 0
    seen = {n.data_id for n in nodes if n.data_id}
    complete = bool(nodes or declared is not None or any(
        marker in html for marker in ("暂无资料", "暂无数据", "没有资料", "空文件夹")))

    def fetch_page(page: int):
        nonlocal enc
        r = ses.get(f"{first_url}&{config.PAGES_PARAM}={page}",
                    headers={"Referer": referer})
        r.raise_for_status()
        page_nodes, page_enc = parse_datalist(_extract_html(r.text), parent_path)
        enc = enc or page_enc
        new = []
        for n in page_nodes:
            if n.data_id and n.data_id not in seen:
                seen.add(n.data_id)
                new.append(n)
        nodes.extend(new)
        return page_nodes, new

    if total_pages > 1:
        for page in range(2, min(total_pages, config.MAX_PAGES) + 1):
            _, new = fetch_page(page)
            if not new:
                complete = False
                break
        if total_pages > config.MAX_PAGES:
            complete = False
    elif declared is None and len(nodes) >= config.PAGE_SIZE:
        # 兜底：无 totalPages 域但满页 → 持续翻页直到不满页 / 无新行
        page = 1
        while page < config.MAX_PAGES:
            page += 1
            page_nodes, new = fetch_page(page)
            if not new or len(page_nodes) < config.PAGE_SIZE:
                break
        else:
            complete = False
    return nodes, enc, total_pages, complete


def fetch_tree(ses: ChaoxingSession, course, stuenc: str) -> MaterialTree:
    """递归拉取整棵资料树（文件夹逐级 XHR + 按 totalPages 翻页 + 完整性对账）。"""
    base = root_url(course, stuenc)
    roots, enc, _, root_complete = _fetch_paged(ses, base, base)
    todos: list = []
    if not enc:
        todos.append("根页面未提取到 coursedata-enc（toOpen 解析失败）")
    totals_match = root_complete
    if not root_complete:
        todos.append("根目录分页未完成")
    visited = set()

    all_nodes: list = []

    def walk(nodes: list):
        nonlocal totals_match
        for nd in nodes:
            all_nodes.append(nd)
            if nd.node_type == FOLDER_TYPE and nd.data_id and enc and nd.is_down:
                if nd.data_id in visited:
                    totals_match = False
                    todos.append("目录重复或循环，已停止该分支")
                    continue
                visited.add(nd.data_id)
                children, _, _tp, complete = _fetch_paged(
                    ses, _folder_url(base, nd, enc), base,
                    parent_path=f"{nd.relative_path}/")
                nd.children = children
                if not complete:
                    totals_match = False
                    todos.append(f"文件夹“{nd.relative_path}”翻页达 MAX_PAGES 上限仍未终止，"
                                 f"可能漏文件（解析 {len(children)} 条）")
                walk(children)
            # tch-courseware（教师课件）：产品决策不下载，不遍历、不记待办

    walk(roots)
    return MaterialTree(nodes=all_nodes, coursedata_enc=enc,
                        total_declared=len(roots), todos=todos,
                        totals_match=totals_match, pagination_param=config.PAGES_PARAM,
                        roots=roots)


def selectable(node):
    return bool(node.data_id and node.is_down and not node.special
                and node.node_type not in SPECIAL_TYPES)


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
        if not path:
            self.default = on
            self.rules.clear()
            return
        self.rules = {p: val for p, val in self.rules.items() if p[:len(path)] != path}
        if self.includes(path[:-1]) != on:
            self.rules[path] = on

    def descend(self, path):
        return self.includes(path) or any(v and p[:len(path)] == path for p, v in self.rules.items())


# 快照只存渲染所需字段。不得将 enc、直链、原始 HTML 或会话写入数据库。
_COLUMNS = ("name", "node_type", "data_id", "object_id", "is_down", "size_text",
            "relative_path", "special", "remote_mtime", "remote_time_text")


class Catalog:
    """同一门课的逐层查询。磁盘快照只供展示，下载从当前会话的列表解析。"""

    def __init__(self, session, course, storage):
        self.session = session
        self.course = course
        self.key = course_key(course)
        self.storage = storage
        self.base = ""
        self.enc = ""

    def _key(self, folder):
        return (self.session.account, self.key,
                f"{folder.data_id}|{folder.relative_path}" if folder else "")

    def snapshot(self, folder):
        if not self.storage:
            return None
        cached = self.storage.cached_layer(*self._key(folder))
        if cached:
            fetched, rows = cached
            return fetched, [MaterialNode(**{col: row[col] for col in _COLUMNS}) for row in rows]
        return None

    def read(self, folder=None):
        if folder and (not selectable(folder) or folder.node_type != FOLDER_TYPE):
            raise ValueError("无效的资料文件夹")
        if not self.base:
            ctx = open_study_page(self.session, self.course)
            self.base = root_url(self.course, ctx.stuenc)
        if folder and not self.enc:
            self.read()
            if not self.enc:
                raise ValueError("未获取到资料目录授权，请刷新课程")

        def fetch():
            url = _folder_url(self.base, folder, self.enc) if folder else self.base
            prefix = folder.relative_path + "/" if folder else ""
            rows, enc, _, complete = _fetch_paged(self.session, url, self.base, prefix)
            if not complete:
                raise ValueError("目录分页不完整，请刷新后重试")
            if not folder and not enc and any(n.node_type == FOLDER_TYPE and selectable(n) for n in rows):
                raise ValueError("资料目录授权缺失，请刷新课程")
            self.session.check()
            if self.storage:
                payload = [{col: getattr(n, col) for col in _COLUMNS} for n in rows]
                try:
                    self.storage.cache_layer(*self._key(folder), payload)
                except sqlite3.Error:
                    # 快照写入失败只影响下次首屏，下载索引的写入仍须严格检查。
                    self.storage = None
            return rows, enc

        shared_key = (self.key, "listing", self._key(folder)[2])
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
            if not folder or not selectable(folder) or folder.node_type != FOLDER_TYPE:
                raise ValueError("目录已变更，请刷新上级目录")
            nodes = self.read(folder)
        return nodes

    def collect(self, selection, progress=None):
        """只进入选中的分支，显式区分空文件夹与文件。目录循环不允许静默漏项。"""
        result, seen, folders = [], set(), set()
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
                    progress(len(folders), len(result))
                todo.extend((child, path) for child in reversed(self.read(node)))
            elif selection.includes(path) and (node.data_id, node.relative_path) not in seen:
                result.append(node)
                seen.add((node.data_id, node.relative_path))
        return result
