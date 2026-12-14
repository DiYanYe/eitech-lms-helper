"""逐层加载的资料模型。只为可见行获取图标、文字和勾选状态。"""
from datetime import datetime

from PySide6.QtCore import QAbstractItemModel, QModelIndex, Qt

from app.core.api.materials import FOLDER_TYPE, Selection, selectable
from app.ui.icons import file_icon
from app.utils import parse_size_text


def _fmt_time(node):
    text = " ".join(node.remote_time_text.split())
    if not text and node.remote_mtime:
        return datetime.fromtimestamp(node.remote_mtime).strftime("%m-%d %H:%M")
    return text


# 汇总分别为已知文件数、已知字节数、尚未展开的目录数。
ZERO = (0, 0, 0)
Role = Qt.ItemDataRole
ENABLED = Qt.ItemIsEnabled | Qt.ItemIsSelectable
DISABLED = Qt.NoItemFlags
LEAF = ENABLED | Qt.ItemNeverHasChildren


def _sum(values):
    n = size = pending = 0
    for count, length, unknown in values:
        n += count
        size += length
        pending += unknown
    return n, size, pending


class Entry:
    __slots__ = ("node", "parent", "row", "path", "folder", "enabled", "children",
                 "loaded", "fetched", "loading", "error", "total")

    def __init__(self, node=None, parent=None, row=0):
        self.node = node
        self.parent = parent
        self.row = row
        self.path = parent.path + (node.data_id,) if node else ()
        self.folder = not node or node.node_type == FOLDER_TYPE
        self.enabled = not node or selectable(node)
        self.children = []
        self.loaded = False
        self.fetched = 0
        self.loading = False
        self.error = ""
        if not self.enabled:
            self.total = ZERO
        elif self.folder:
            self.total = (0, 0, 1)
        else:
            self.total = (1, parse_size_text(node.size_text) or 0, 0)


class MaterialModel(QAbstractItemModel):
    def __init__(self):
        super().__init__()
        self.root = Entry()
        self.selection = Selection()
        self.expanded = set()
        self.by_path = {(): self.root}
        self.partial = {}
        self.scroll = 0

    def columnCount(self, parent=QModelIndex()):
        return 4

    def rowCount(self, parent=QModelIndex()):
        if parent.column() > 0:
            return 0
        return len(self.entry(parent).children)

    def headerData(self, section, orientation, role):
        if orientation == Qt.Horizontal and role == Role.DisplayRole:
            return ("文件", "大小", "上传时间", "说明")[section]
        return None

    def hasChildren(self, parent=QModelIndex()):
        e = self.entry(parent)
        return parent.column() <= 0 and e.enabled and e.folder and (not e.loaded or bool(e.children))

    def entry(self, index):
        return index.internalPointer() if index.isValid() else self.root

    def index(self, row, column, parent=QModelIndex()):
        entries = self.entry(parent).children
        if 0 <= row < len(entries) and 0 <= column < 4 and parent.column() <= 0:
            return self.createIndex(row, column, entries[row])
        return QModelIndex()

    def index_for(self, entry, col=0):
        if entry is None or entry is self.root:
            return QModelIndex()
        return self.createIndex(entry.row, col, entry)

    def parent(self, index):
        return self.index_for(self.entry(index).parent)

    def flags(self, index):
        e = self.entry(index)
        if not index.isValid() or not e.enabled:
            return DISABLED
        return ENABLED if e.folder else LEAF

    def selected(self, e):
        if e.path in self.partial:
            return self.partial[e.path]
        return e.total if self.selection.includes(e.path) else ZERO

    def state(self, e):
        chosen = self.selected(e)
        if chosen == ZERO:
            return Qt.Unchecked
        return Qt.Checked if chosen == e.total else Qt.PartiallyChecked

    def _summarize(self):
        # 没有例外的整棵子树用缓存总数，全选与清空无需遍历。
        parents = {path[:i] for path in self.selection.rules for i in range(len(path))}
        self.partial.clear()
        for path in sorted(parents, key=len, reverse=True):
            e = self.by_path.get(path)
            if e and e.loaded:
                self.partial[path] = _sum(self.selected(ch) for ch in e.children)

    def toggle(self, entry):
        if not entry.enabled or entry.total == ZERO:
            return
        self.selection.set(entry.path, self.state(entry) != Qt.Checked)
        self._summarize()

    def apply(self, entry, nodes, fetched):
        """仅替换该层。保留未变化子树及已展开目录，忽略失效节点。"""
        entry.fetched = fetched
        entry.error = ""
        if entry.loaded and [ch.node for ch in entry.children] == nodes:
            return False
        parent = self.index_for(entry)
        previous = {e.path: e for e in entry.children if e.folder and e.enabled}
        if entry.children:
            self.beginRemoveRows(parent, 0, len(entry.children) - 1)
            todo = entry.children[:]
            while todo:
                old = todo.pop()
                self.by_path.pop(old.path, None)
                todo.extend(old.children)
            entry.children = []
            self.endRemoveRows()
        entry.loaded = True
        if nodes:
            self.beginInsertRows(parent, 0, len(nodes) - 1)
            for row, node in enumerate(nodes):
                e = Entry(node, entry, row)
                old = previous.get(e.path)
                if old and e.enabled and e.folder and old.node.relative_path == node.relative_path:
                    old.row, old.node = row, node
                    e = old
                entry.children.append(e)
            todo = entry.children[:]
            while todo:
                child = todo.pop()
                if child.enabled:
                    self.by_path[child.path] = child
                todo.extend(child.children)
            self.endInsertRows()
        if previous and self.expanded:
            self.expanded = {path for path in self.expanded if path in self.by_path}
        old = entry.total
        entry.total = _sum(ch.total for ch in entry.children)
        delta = tuple(a - b for a, b in zip(entry.total, old))
        current = entry.parent
        while current:
            current.total = tuple(a + b for a, b in zip(current.total, delta))
            current = current.parent
        self._summarize()
        return True

    def data(self, index, role=Role.DisplayRole):
        if role not in (Role.DisplayRole, Role.CheckStateRole, Role.TextAlignmentRole, Role.DecorationRole, Role.ToolTipRole):
            return None
        if not index.isValid():
            return None
        e = index.internalPointer()
        n, col = e.node, index.column()
        if role == Role.DisplayRole:
            if col == 0:
                return ("📁 " if e.folder else "🔒 " if n.special else "") + n.name
            if col == 1:
                return n.size_text
            if col == 2:
                return _fmt_time(n)
            if n.special:
                return "教师课件 · 仅展示"
            if not e.enabled:
                return "教师未开放下载" if not n.is_down else "缺少编号"
            if e.folder:
                if e.error:
                    return "加载失败 · 重新展开"
                if e.loading:
                    return "正在刷新…" if e.loaded else "正在加载…"
                if not e.loaded:
                    return "展开加载"
                return f"{len(e.children)} 项" if e.children else "空文件夹"
            return n.node_type.upper()
        if role == Role.CheckStateRole and col == 0 and e.enabled and e.total != ZERO:
            return self.state(e)
        if role == Role.DecorationRole and col == 0 and e.enabled and not e.folder:
            return file_icon(n.node_type)
        if role == Role.TextAlignmentRole and col > 0:
            return Qt.AlignCenter
        if role == Role.ToolTipRole:
            return e.error or n.relative_path
        return None
