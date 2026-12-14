"""离线回归。所有 HTTP 都走模拟传输，文件和数据库只在临时目录内创建。"""
import hashlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app import config
from app.core.api.courses import Course
from app.core.api.materials import MaterialNode
from app.core.downloader import DownloadReport, download_course
from app.core.session import ChaoxingSession, RiskControlError
from app.core.storage import Storage


def file(path="a.pdf", obj="obj1", when=1770000000, **kwargs):
    return MaterialNode(path.split("/")[-1], "pdf", path, obj, True, "3 MB",
                        path, remote_mtime=when, **kwargs)


class Sandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        delay = patch.object(config, "REQUEST_DELAY", (0., 0.))
        delay.start()
        self.addCleanup(delay.stop)
        self.course = Course("c", "group", "p", "course")
        self.db = Storage(self.root / "db.sqlite")
        self.addCleanup(self.db.close)
        self.body = b"a" * 3_400_000
        self.calls = []
        self.session = ChaoxingSession({}, transport=httpx.MockTransport(self.respond))
        self.addCleanup(self.session.close)

    def respond(self, request):
        self.calls.append(request.method)
        if request.url.host == "mooc1.chaoxing.com":
            return httpx.Response(302, headers={"location": "https://d0.cldisk.com/download/o"})
        self.assertEqual(request.headers.get("referer"), config.MOOC1 + "/")
        return httpx.Response(200, content=self.body)

    def sync(self, *nodes, **kwargs):
        results = download_course(self.session, self.course, nodes, self.db,
                                  config.STU_DATALIST, DownloadReport(), self.root, **kwargs)
        return [r.status for r in results]

    @property
    def dest(self):
        return self.root / self.course.name / "a.pdf"


class DownloadTests(Sandbox):
    def test_approximate_size_never_triggers_redownload(self):
        self.assertEqual(self.sync(file()), ["done"])
        self.assertEqual(self.sync(file()), ["skip_record"])
        self.assertEqual(self.calls, ["GET", "GET"])

    def test_missing_and_edited(self):
        self.sync(file())
        self.dest.unlink()
        self.assertEqual(self.sync(file()), ["done"])
        self.dest.write_bytes(b"my notes")
        self.assertEqual(self.sync(file(obj="obj2", when=1770000060)), ["conflict"])
        self.assertEqual(self.dest.read_bytes(), b"my notes")

    def test_same_object_two_paths_one_transfer(self):
        self.assertEqual(self.sync(file(), file("b/a.pdf")), ["done", "reused"])
        self.assertEqual(self.calls, ["GET", "GET"])
        self.assertEqual((self.dest.parent / "b/a.pdf").read_bytes(), self.body)

    def test_no_time_no_head(self):
        self.assertEqual(self.sync(file(when=None)), ["done"])
        self.assertEqual(self.sync(file(when=None)), ["skip_record"])
        self.assertEqual(self.calls, ["GET", "GET"])

    def test_forbidden_and_folder(self):
        node = file()
        node.is_down = False
        folder = file("folder")
        folder.node_type = "afolder"
        special = file("special")
        special.node_type = "tch-courseware"
        self.assertEqual(self.sync(node, folder, special), ["forbidden"] * 3)
        from app.core.downloader import resolve_direct_url
        for item in (node, folder, special):
            self.assertIsNone(resolve_direct_url(self.session, self.course, item, config.STU_DATALIST)[0])
        self.assertEqual(self.calls, [])

    def test_risk_header_interrupts_even_if_body_fails(self):
        calls = []

        class BrokenBody(httpx.SyncByteStream):
            def __iter__(self):
                raise httpx.ReadError("incomplete response")

        def respond(request):
            calls.append(request.method)
            return httpx.Response(429, stream=BrokenBody())

        session = ChaoxingSession({}, transport=httpx.MockTransport(respond))
        self.addCleanup(session.close)
        with self.assertRaises(RiskControlError):
            session.get(config.STU_DATALIST)
        self.assertTrue(session.stopped)
        self.assertEqual(calls, ["GET"])

    def test_unrelated_part_survives(self):
        other = self.root / "unrelated.part"
        other.write_bytes(b"keep")
        self.sync(file())
        self.assertEqual(other.read_bytes(), b"keep")

    def test_update_and_protect_disguised_edit(self):
        self.sync(file())
        self.body = b"v2"
        self.assertEqual(self.sync(file(obj="different")), ["updated"])
        self.assertEqual(self.dest.read_bytes(), b"v2")
        stamp = self.dest.stat().st_mtime_ns
        self.dest.write_bytes(b"me")
        os.utime(self.dest, ns=(stamp, stamp))
        self.assertEqual(self.sync(file(obj="newer", when=1770000060)), ["conflict"])
        self.assertEqual(self.dest.read_bytes(), b"me")

    def test_adopt_legacy_and_resume_missing(self):
        self.dest.parent.mkdir()
        self.dest.write_bytes(self.body)
        t = file().remote_mtime
        os.utime(self.dest, (t, t))
        self.db.mark_done("c", "a.pdf", self.dest, len(self.body), t)
        self.assertEqual(self.sync(file()), ["skip_exist"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.sync(file()), ["skip_record"])
        self.dest.unlink()
        self.assertEqual(self.sync(file()), ["done"])

    def test_old_directory_no_extra_copy(self):
        old = self.dest.parent / "资料" / "a.pdf"
        old.parent.mkdir(parents=True)
        old.write_bytes(self.body)
        t = file().remote_mtime
        os.utime(old, (t, t))
        self.db.mark_done("c", "a.pdf", old, len(self.body), t)
        self.assertEqual(self.sync(file()), ["skip_exist"])
        self.assertFalse(self.dest.exists())
        self.assertEqual(self.calls, [])

    def test_do_not_copy_tampered_source(self):
        self.sync(file())
        self.dest.write_bytes(b"X" * len(self.body))
        self.assertEqual(self.sync(file("renamed.pdf")), ["done"])
        self.assertEqual((self.dest.parent / "renamed.pdf").read_bytes(), self.body)

    def test_legacy_numbered_target_remains_bound_to_its_own_record(self):
        self.dest.parent.mkdir()
        self.dest.write_bytes(b"private notes")
        actual = self.dest.with_name("a(1).pdf")
        actual.write_bytes(self.body)
        t = file().remote_mtime
        os.utime(actual, (t, t))
        self.db.mark_done("c", "a.pdf", actual, len(self.body), t)
        self.assertEqual(self.sync(file()), ["skip_exist"])
        self.assertEqual(self.calls, [])
        for i in range(1, 3):
            self.body = f"change {i}".encode()
            node = file(obj=f"v{i}", when=t + 60 * i)
            self.assertEqual(self.sync(node), ["updated"])
            self.assertEqual(self.sync(node), ["skip_record"])
            self.assertEqual(actual.read_bytes(), self.body)
            self.assertEqual(self.dest.read_bytes(), b"private notes")
        self.assertEqual(len(self.calls), 4)

    def test_moved_download_root_does_not_use_unrelated_legacy_file(self):
        outside = self.root / "other" / self.course.name / "a.pdf"
        outside.parent.mkdir(parents=True)
        outside.write_bytes(b"unrelated")
        self.db.mark_done("c", "a.pdf", outside, outside.stat().st_size, file().remote_mtime)
        self.assertEqual(self.sync(file()), ["done"])
        self.assertEqual(outside.read_bytes(), b"unrelated")

    def test_adopt_only_exact_time(self):
        self.dest.parent.mkdir()
        self.dest.write_bytes(b"x" * (3 * 1024 ** 2))
        ns = file().remote_mtime * 10**9 + 500_000_000
        os.utime(self.dest, ns=(ns, ns))
        self.assertEqual(self.sync(file()), ["conflict"])
        self.assertFalse(self.calls)

    def test_missing_record_and_uncertain_file(self):
        self.dest.parent.mkdir()
        self.dest.write_bytes(b"do not lose")
        self.assertEqual(self.sync(file()), ["conflict"])
        self.assertEqual(self.calls, [])
        self.assertEqual(self.dest.read_bytes(), b"do not lose")

    def test_separate_classes(self):
        self.sync(file())
        self.course.clazz_id = "second"
        self.assertEqual(self.sync(file(obj="another")), ["conflict"])
        self.assertEqual(len(self.calls), 2)

    def test_truncated_update_and_next_file(self):
        self.sync(file())
        def respond(req):
            if "cldisk" in req.url.host and not getattr(self, "failed", False):
                self.failed = True
                return httpx.Response(200, content=b"short", headers={"content-length": "100"})
            return self.respond(req)
        other = ChaoxingSession({}, transport=httpx.MockTransport(respond))
        self.addCleanup(other.close)
        other.account = self.session.account
        self.session = other
        self.assertEqual(self.sync(file(obj="a2"), file("b", obj="b")), ["failed", "done"])
        self.assertEqual(self.dest.read_bytes(), self.body)
        self.assertFalse(list(self.root.rglob("*.part")))

    def test_cancel_in_stream(self):
        stop = []
        result = self.sync(file(), file("b"), should_stop=lambda: bool(stop),
                           on_progress=lambda *_: stop.append(1))
        self.assertEqual(result, ["cancelled", "cancelled"])
        self.assertFalse(self.dest.exists())
        self.assertFalse(list(self.root.rglob("*.part")))

    def test_stop_on_risk_at_either_stage(self):
        from app.core.session import Cancelled
        for status in (403, 412, 429):
            for at_file in (True, False):
                def respond(req):
                    if at_file and "cldisk" not in req.url.host:
                        return self.respond(req)
                    return httpx.Response(status)
                with self.subTest(status=status, at_file=at_file):
                    self.session = ChaoxingSession({}, transport=httpx.MockTransport(respond))
                    with self.assertRaises(RiskControlError):
                        self.sync(file(), file("b"))
                    with self.assertRaises(Cancelled):
                        self.session.get(config.STU_DATALIST)
                    self.session.close()
        self.assertFalse(self.dest.exists())

    def test_same_raw_time_next_year(self):
        self.sync(file(remote_time_text="09-01  22:05"))
        self.assertEqual(self.sync(file(when=1801536000, remote_time_text="09-01 22:05")), ["skip_record"])

    def test_legacy_schema_migrates_without_data_loss(self):
        db = self.root / "old.db"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE downloads(course_id,relative_path,local_path,bytes_total,status,updated_at)")
        con.execute("INSERT INTO downloads VALUES('c','a','b',1,'done','yesterday')")
        con.commit()
        con.close()
        store = Storage(db)
        self.addCleanup(store.close)
        self.assertIsNone(store.get_record("c", "a")["remote_mtime"])

    def test_batch_lookup(self):
        traces = []
        self.db.conn.set_trace_callback(traces.append)
        self.db.lookup(self.session.account, "c|group", list(map(str, range(1000))), list(map(str, range(1000))))
        self.assertEqual(len(traces), 5)
        self.assertTrue(all(s.startswith("SELECT") for s in traces))

    def test_selective_legacy_lookup(self):
        for name in ("a.pdf", "b.pdf"):
            self.db.mark_done("c", name, self.dest.parent / name, 20)
        _, old = self.db.lookup(self.session.account, "c|group", [], [], ["b.pdf"])
        self.assertEqual(list(old), ["b.pdf"])

    def test_hash_and_credentials_not_in_db(self):
        self.sync(file())
        row = self.db.conn.execute("SELECT * FROM file_index").fetchone()
        self.assertEqual(row["sha256"], hashlib.sha256(self.body).hexdigest())
        self.assertNotIn("cldisk", str(tuple(row)))

    def test_normalized_collision(self):
        self.assertEqual(self.sync(file("a:b"), file("a?b", obj="different")), ["conflict"] * 2)
        self.assertEqual(self.calls, [])

    def test_change_during_transfer(self):
        self.sync(file())
        def edit(*_):
            self.dest.write_bytes(b"kept")
        self.assertEqual(self.sync(file(obj="changed"), on_progress=edit), ["conflict"])
        self.assertEqual(self.dest.read_bytes(), b"kept")
        self.assertFalse(list(self.root.rglob("*.part")))

    def test_local_copy_in_new_directory(self):
        self.sync(file())
        self.root = self.root / "next"
        self.assertEqual(self.sync(file()), ["reused"])
        self.assertEqual(self.dest.read_bytes(), self.body)
        self.assertEqual(len(self.calls), 2)

    def test_bad_response_leaves_old_file(self):
        self.sync(file())
        def respond(req):
            if "cldisk" in req.url.host:
                return httpx.Response(200, text="bad", headers={"content-type": "text/html"})
            return self.respond(req)
        other = ChaoxingSession({}, transport=httpx.MockTransport(respond))
        self.addCleanup(other.close)
        other.account = self.session.account
        self.session = other
        self.assertEqual(self.sync(file(obj="changed")), ["failed"])
        self.assertEqual(self.dest.read_bytes(), self.body)
