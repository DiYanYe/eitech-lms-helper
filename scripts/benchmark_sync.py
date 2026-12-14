"""可重复的离线基准。不连接 LMS、不读写实际下载记录。"""
import os
import random
import sys
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter, time
from unittest.mock import patch

import httpx

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from app.core.api.courses import Course, open_study_page
from app.core.api.materials import Catalog, MaterialNode, fetch_tree
from app.core.session import ChaoxingSession
from app.core.storage import Storage
from app.ui.pages.materials_page import MaterialsPage
from app.ui.pages.download_page import DownloadPage, _tasks
from app.ui.theme import APP_QSS


def node(i, folder=False):
    kind = "afolder" if folder else "pdf"
    return MaterialNode(f"{kind}-{i}", kind, f"{kind}{i}", str(i), True, "3 MB",
                        f"folder/{i}.pdf", remote_time_text="09-22 22:42")


def compare_loading(app, page, store, course, key):
    """模拟相同课程的两条路径，保留真实限速。选课列表已取得，网络往返耗时不计。"""
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path.endswith("stucoursemiddle"):
            return httpx.Response(200, text="stuenc=" + "a" * 32)
        parent = request.url.params.get("dataId")
        kind = "pdf" if parent else "afolder"
        ids = [100 + int(parent)] if parent else range(1, 21)
        rows = "".join(
            f"""<ul class="dataBody_td" id="{i}" dataname="item{i}" type="{kind}" isdown="1">
            <a onclick="toOpen('name','{kind}',{i},'','obj{i}','',0,0,'2','mock')"></a></ul>"""
            for i in ids)
        return httpx.Response(200, text='<input id="totalPages" value="1">' + rows)

    for mode in ("eager", "root", "snapshot"):
        page.set_courses([])
        app.processEvents()
        calls.clear()
        random.seed(42)  # 两条模拟链路使用相同的前两次随机等待。
        session = ChaoxingSession({}, transport=httpx.MockTransport(respond))
        session.account = "benchmark"
        try:
            catalog = Catalog(session, course, store)
            start = perf_counter()
            page.set_courses([course])
            if mode == "eager":
                ctx = open_study_page(session, course)
                roots = fetch_tree(session, course, ctx.stuenc).roots
            elif mode == "root":
                roots = catalog.read()
            else:
                _, roots = catalog.snapshot(None)
            assert len(roots) == 20
            page.set_layer(key, page._model.root, roots, time(), cached=mode == "snapshot")
            if mode == "eager":
                for child in page._model.root.children:
                    page._model.apply(child, child.node.children, time())
                page._tree.expandAll()
            app.processEvents()
            elapsed = (perf_counter() - start) * 1000
            print(f"20 folders, {mode}: {len(calls)} calls before first display, {elapsed:.2f} ms",
                  flush=True)
        finally:
            session.close()


def main():
    app = QApplication(["benchmark"])
    app.setStyle("Fusion")
    app.setStyleSheet(APP_QSS)
    app.setFont(QFont("Microsoft YaHei UI", 10))
    with patch("app.ui.pages.materials_page.QSettings") as settings:
        settings.return_value.value.side_effect = lambda k, v: v
        page = MaterialsPage()
    down = DownloadPage()
    for p in (page, down):
        p.setAttribute(Qt.WA_DontShowOnScreen)
        p.resize(970, 740)
        p.show()
        app.processEvents()

    def measure(action, rounds=7):
        times = []
        for _ in range(rounds):
            start = perf_counter()
            action()
            app.processEvents()
            times.append((perf_counter() - start) * 1000)
        return round(median(times), 2)

    course = Course("1", "2", "3", "test")
    files = [node(i) for i in range(5000)]
    folders = [node(i, True) for i in range(200)]
    key = "1|2"

    def populate_tree():
        page.set_courses([])
        page.set_courses([course])
        m = page._model
        page.set_layer(key, m.root, folders, time())
        for i, f in enumerate(m.root.children):
            m.apply(f, files[i * 25:(i + 1) * 25], time())
        page._tree.expandAll()
        page._update_summary()

    def populate_tasks():
        down._model.clear()
        down._model.insert(0, _tasks(files[:1000]))
        down._update_stats()

    populate_tree()
    app.processEvents()
    print("5000 files, 200 folders, rebuild and expand (ms):", measure(populate_tree, 3))
    print("5000 files, toggle all (ms):", measure(page.select_all))
    print("1000 download rows (ms):", measure(populate_tasks))
    with tempfile.TemporaryDirectory() as tmp:
        store = Storage(Path(tmp) / "benchmark.db")
        keys = list(map(str, range(1000)))
        statements = []
        store.conn.set_trace_callback(statements.append)
        store.lookup("test", key, keys, keys)
        print("1000 paths + 1000 objects, SQL statements:", len(statements))
        store.conn.set_trace_callback(None)
        store.cache_layer("test", key, "", [vars(n) for n in folders[:20]])

        def cached():
            page.set_courses([])
            page.set_courses([course])
            _, rows = store.cached_layer("test", key, "")
            page.set_layer(key, page._model.root, [MaterialNode(**n) for n in rows], time(), cached=True)

        print("20 cached folders, SQLite read + first render (ms):", measure(cached))
        if "--with-delay" in sys.argv:
            compare_loading(app, page, store, course, key)
        store.close()
    page.close()
    down.close()


if __name__ == "__main__":
    main()
