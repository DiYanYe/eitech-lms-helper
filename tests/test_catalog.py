"""模拟学习页、资料分页和下载域。只使用虚构课程和临时目录。"""
import json
from concurrent.futures import ThreadPoolExecutor

import httpx

from app import config
from app.core.api import materials
from app.core.api.courses import course_key, open_study_page
from app.core.session import ChaoxingSession, SessionExpiredError
from test_sync import Sandbox


def row(i, name, kind="pdf", allowed=True, obj="shared"):
    return f"""<ul class="dataBody_td" type="{kind}" id="{i}" dataname="{name}"
              isdown="{int(allowed)}" objectid="{obj}">
              <li class="dataBody_size_stu">3 MB</li>
              <li class="dataBody_time_stu">09-22  22:42</li>
              <a onclick="toOpen('{name}','{kind}',{i},'','{obj}','',0,0,'6','private-enc')"></a></ul>"""


def page(*rows, pages=1):
    return f'<input id="totalPages" value="{pages}">' + "".join(rows)


class Site(Sandbox):
    def setUp(self):
        super().setUp()
        self.hits = []
        self.pages = {
            ("", "1"): page(row(1, "第一章", "afolder"), row(2, "第二章", "afolder"),
                            row(3, "绪论.pdf"), row(4, "只读.pdf", allowed=False),
                            row(5, "教师课件", "tch-courseware")),
            ("1", "1"): page(row(10, "练习.pdf"), pages=2),
            ("1", "2"): page(row(11, "答案.pdf")),
            ("2", "1"): page(row(12, "复习.pdf"))
        }
        self.catalog = materials.Catalog(self.session, self.course, self.db)

    def respond(self, request):
        path = request.url.path
        self.hits.append(path)
        if path.endswith("stucoursemiddle"):
            html = 'stuenc=' + "a" * 32 + '<input id="workEnc" value="' + "b" * 32 + '">'
        elif path.endswith("courselistdata"):
            html = ('<div class="course"><h3>course</h3><input class="courseId" value="c">'
                    '<input class="clazzId" value="group"><input class="curPersonId" value="p"></div>')
        elif path.endswith("work/list"):
            html = '<li data="/work/task?id=1"><p class="overHidden2">作业</p><p class="status">未交</p></li>'
        elif path.endswith("stu-datalist"):
            p = request.url.params
            html = self.pages[p.get("dataId", ""), p.get("pages", "1")]
        else:
            return super().respond(request)
        return httpx.Response(200, text=html, headers={"content-type": "text/html; charset=utf-8"})


class CatalogTests(Site):
    def test_root_only_and_cache(self):
        nodes = self.catalog.read()
        self.assertEqual(len(self.hits), 2)
        self.assertEqual(len(nodes), 5)
        self.assertEqual(nodes[0].children, [])
        self.assertEqual(self.catalog.snapshot(None)[1], nodes)
        self.catalog.read()
        self.assertEqual(len(self.hits), 2)
        payload = self.db.conn.execute("SELECT payload FROM listings").fetchone()[0]
        self.assertNotIn("private-enc", payload)
        self.assertNotIn("stuenc", payload)
        other = ChaoxingSession({}, transport=httpx.MockTransport(self.respond))
        self.addCleanup(other.close)
        self.assertIsNone(materials.Catalog(other, self.course, self.db).snapshot(None))

    def test_unopened_folder_and_paging(self):
        files = self.catalog.collect(materials.Selection())
        self.assertEqual([f.relative_path for f in files],
                         ["第一章/练习.pdf", "第一章/答案.pdf", "第二章/复习.pdf", "绪论.pdf"])
        self.assertEqual(len(self.hits), 5)

    def test_placeholder_object_id_does_not_merge_distinct_files(self):
        self.pages["", "1"] = page(row(1, "one.pdf", obj="null"), row(2, "two.pdf", obj="0"))
        files = self.catalog.collect(materials.Selection())
        self.assertEqual([n.object_id for n in files], ["", ""])
        self.assertEqual(self.sync(*files), ["done", "done"])
        self.assertEqual(len(self.calls), 4)

    def test_exclude_and_override(self):
        selection = materials.Selection()
        selection.set(("1",), False)
        selection.set(("2",), False)
        selection.set(("1", "11"), True)
        self.assertEqual([f.name for f in self.catalog.collect(selection)], ["答案.pdf", "绪论.pdf"])
        self.assertEqual(len(self.hits), 4)

    def test_singleflight_study_page(self):
        with ThreadPoolExecutor(max_workers=5) as p:
            list(p.map(lambda _: open_study_page(self.session, self.course), range(12)))
        self.assertEqual(len(self.hits), 1)

    def test_incomplete_pages_not_cached(self):
        self.pages["1", "2"] = self.pages["1", "1"]
        with self.assertRaises(ValueError):
            self.catalog.collect(materials.Selection())
        self.assertIsNone(self.catalog.snapshot(self.catalog.read()[0]))

    def test_permission_revoked_since_snapshot(self):
        self.catalog.read()
        self.pages["", "1"] = page(row(3, "绪论.pdf", allowed=False))
        self.session.invalidate(course_key(self.course))
        self.assertEqual(self.catalog.collect(materials.Selection()), [])

    def test_full_last_page_not_probed(self):
        self.pages["", "1"] = page(*(row(i, str(i)) for i in range(30)))
        self.assertEqual(len(self.catalog.read()), 30)
        self.assertEqual(len(self.hits), 2)

    def test_paging_attribute_order_and_timestamp_priority(self):
        self.pages["", "1"] = ("<input value='2' type='hidden' id='totalPages'>" +
                               row(1, "file").replace("<ul ", '<ul data-time="12-01 12:30" '))
        self.pages["", "2"] = page(row(2, "next"))
        nodes = self.catalog.read()
        self.assertEqual([n.name for n in nodes], ["file", "next"])
        self.assertEqual(nodes[0].remote_time_text, "09-22  22:42")

    def test_missing_page_field_falls_back_to_full_page_probe(self):
        self.pages["", "1"] = "".join(row(i, str(i)) for i in range(30))
        self.pages["", "2"] = row(30, "last")
        self.assertEqual(len(self.catalog.read()), 31)

    def test_invalid_page_count_fails_closed(self):
        self.pages["", "1"] = '<input id="totalPages" value="?">' + row(1, "file")
        with self.assertRaises(ValueError):
            self.catalog.read()
        self.assertIsNone(self.catalog.snapshot(None))

    def test_invalid_structure_and_json(self):
        self.pages["", "1"] = "<html>unknown</html>"
        with self.assertRaises(ValueError):
            self.catalog.read()
        self.pages["", "1"] = json.dumps({"data": page(row(1, "new"))})
        self.assertEqual(self.catalog.read()[0].name, "new")

    def test_session_expired(self):
        other = ChaoxingSession({}, transport=httpx.MockTransport(lambda _:
            httpx.Response(302, headers={"location": "https://passport2.chaoxing.com/login"})))
        self.addCleanup(other.close)
        with self.assertRaises(SessionExpiredError):
            other.get(config.STU_DATALIST)
        self.assertTrue(other.stopped)

    def test_cyclic_directory(self):
        self.pages["1", "1"] = page(row(1, "自引用", "afolder"))
        with self.assertRaises(ValueError):
            self.catalog.collect(materials.Selection())

    def test_tree_compatibility(self):
        ctx = open_study_page(self.session, self.course)
        tree = materials.fetch_tree(self.session, self.course, ctx.stuenc)
        self.assertTrue(tree.totals_match)
        self.assertEqual(tree.roots[0].children[1].relative_path, "第一章/答案.pdf")

    def test_diagnostics_skip_disabled_and_reuse_second_page(self):
        from contextlib import redirect_stdout
        import io
        from scripts import probe_pagination as probe
        self.pages["", "1"] = page(row(7, "只读", "afolder", allowed=False), row(1, "第一章", "afolder"))
        base = materials.root_url(self.course, "a" * 32)
        with redirect_stdout(io.StringIO()):
            layer, name = probe.find_paginated_layer(self.session, base, base, "course")
        self.assertEqual(name, "文件夹 第一章")
        candidate = probe.try_param(self.session, layer, "pages", base)
        nodes, count, _ = probe.paginate_all(self.session, layer, "pages", base,
                                              second=candidate["nodes"])
        self.assertEqual(count, 2)
        self.assertEqual(nodes[-1].relative_path, "第一章/答案.pdf")
        self.assertEqual(len(self.hits), 3)

    def test_diagnostics_never_scan_other_courses_by_default(self):
        from contextlib import redirect_stdout
        import io
        from unittest.mock import patch
        from scripts import probe_pagination as probe
        other = type(self.course)("other", "class", "1", "other")
        with patch.object(probe, "bootstrap", return_value=(self.session, [self.course, other])), \
                patch.object(probe, "deep_scan", return_value=None) as scan, \
                patch("sys.argv", ["probe_pagination.py", "--course", "course"]), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(probe.main(), 3)
        scan.assert_called_once_with(self.session, [self.course], set())

    def test_removed_cached_parent_not_requested(self):
        self.catalog.read()
        self.pages["", "1"] = page(row(1, "第一章", "afolder", allowed=False))
        self.session.invalidate(course_key(self.course))
        with self.assertRaises(ValueError):
            self.catalog.read_path(("1",))
        self.assertEqual(self.hits.count("/mooc2-ans/coursedata/stu-datalist"), 2)

    def test_verify_mvp_offline(self):
        import contextlib
        import io
        from unittest.mock import patch
        from scripts import verify_mvp
        report = self.root / "report.md"
        with patch.multiple(config, DB_PATH=self.root / "db.sqlite", DATA_DIR=self.root,
                            DOWNLOAD_ROOT=self.root, REPORT_PATH=report), \
                patch.object(verify_mvp.browser, "load_cookies", return_value={"vc3": True}), \
                patch.object(verify_mvp, "ChaoxingSession", return_value=self.session), \
                patch("sys.argv", ["verify_mvp.py", "--course", "course"]), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(verify_mvp.main(), 0)
        self.assertEqual(len(verify_mvp.RESULTS), 7)
        self.assertNotIn("private-enc", report.read_text(encoding="utf-8"))
        self.assertEqual(self.calls, ["GET", "GET"])
