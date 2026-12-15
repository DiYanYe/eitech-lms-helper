"""真实 LMS 验证。--no-download 仍会访问目标课程并写入本地报告。"""
import argparse
import sys
from collections import Counter
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import config
from app.core import browser, downloader
from app.core.api import courses, homework, materials
from app.core.session import ChaoxingSession, RiskControlError, SessionExpiredError
from app.core.storage import Storage

RESULTS, TODOS = [], []


def record(step, ok, summary):
    RESULTS.append((step, ok, summary))
    print(f"Step{step} {'PASS' if ok else 'FAIL'}  {summary}")


def verify_download(ses, course, files, base, report, db):
    def sync():
        return downloader.download_course(ses, course, files, db, base, report)

    results = sync()
    counts = Counter(r.status for r in results)
    done, skip, _ = downloader.result_counts(counts)
    for r in results:
        print(f"   {r.status:<12} {r.relative_path} {r.bytes_written or ''} {r.detail}")
        if r.status == "failed":
            TODOS.append(f"下载失败 {r.relative_path}（{r.detail}）")
    record(5, bool(files) and done + skip + counts["forbidden"] == len(files),
           f"成功 {done}（含更新 {counts['updated']}）/ 跳过 {skip} / 禁止 {counts['forbidden']} / 失败 {counts['failed']}")
    repeat = sync()
    ok = bool(repeat) and all(r.status.startswith("skip") or r.status == "forbidden" for r in repeat)
    record(6, ok, f"复跑 {len(repeat)} 个文件，全部跳过={'是' if ok else '否'}")


def write_report(args, course, tree, report, tasks):
    lines = [f"# MVP 验证报告 · {datetime.now():%Y-%m-%d %H:%M:%S}",
             f"- 参数 course={args.course}，no_download={args.no_download}，max_files={args.max_files}",
             f"- 课程 {course.name if course else '未定位'}", "\n## 步骤结果\n",
             "| 步骤 | 结果 | 摘要 |", "| --- | --- | --- |"]
    lines.extend(f"| Step{n} | {'PASS' if ok else 'FAIL'} | {msg} |" for n, ok, msg in RESULTS)
    if tree:
        lines.append("\n## 资料树摘要\n")
        lines.extend(f"- 目录 {n.relative_path}（子节点 {len(n.children)}）"
                     for n in tree.nodes if n.node_type == materials.FOLDER_TYPE)
    if report.results:
        lines.append("\n## 下载明细\n")
        lines.extend(f"- {r.status} {r.relative_path} {r.bytes_written} bytes {r.detail}" for r in report.results)
    if tasks is not None:
        lines.append("\n## 作业列表\n")
        lines.extend([f"- [{h.status or '无状态'}] {h.title}（{h.time_text or '无时间'}）" for h in tasks] or ["- 无作业"])
    if TODOS:
        lines.append("\n## TODO / 未决点\n")
        lines.extend(f"- {note}" for note in TODOS)
    config.REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with config.REPORT_PATH.open("a", encoding="utf-8") as out:
        out.write("\n".join(lines) + "\n\n---\n")
    print(f"报告已写入 {config.REPORT_PATH}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--course", default=config.TARGET_COURSE_NAME, help="目标课程名（模糊匹配）")
    parser.add_argument("--no-download", action="store_true", help="只验证链路，不下载")
    parser.add_argument("--max-files", type=int, default=0, help="最多下载 N 个文件，0=全部")
    args = parser.parse_args()
    RESULTS.clear()
    TODOS.clear()
    course = tree = tasks = None
    report = downloader.DownloadReport()
    step = 1
    try:
        with ExitStack() as stack:
            config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            config.DOWNLOAD_ROOT.mkdir(parents=True, exist_ok=True)
            cookies = browser.load_cookies()
            if cookies:
                record(1, True, "复用本地登录缓存")
            else:
                cookies, _ = browser.login_interactive()
                browser.save_cookies(cookies)
                record(1, "vc3" in cookies, "手动登录完成")
            if "vc3" not in cookies:
                return 1
            ses = ChaoxingSession(cookies)
            stack.callback(ses.close)
            step = 2
            all_courses = courses.fetch_course_list(ses)
            course = next((c for c in all_courses if args.course in c.name), None)
            if not course:
                record(2, False, f"共 {len(all_courses)} 门课，未找到名称含“{args.course}”的课程")
                for c in all_courses[:20]:
                    print(f"   - {c.name}")
                return 1
            record(2, True, f"共 {len(all_courses)} 门课，目标“{course.name}”（courseId={course.course_id}, clazzId={course.clazz_id}）")
            step = 0
            ctx = courses.open_study_page(ses, course)
            record(3, bool(ctx.stuenc and ctx.work_list_url),
                   f"学习页授权{'有效' if ctx.stuenc else '缺失'}，作业入口{'有效' if ctx.work_list_url else '缺失'}")
            tree = materials.fetch_tree(ses, course, ctx.stuenc)
            folders = sum(n.node_type == materials.FOLDER_TYPE for n in tree.nodes)
            files = [n for n in tree.nodes if n.node_type != materials.FOLDER_TYPE and not n.special]
            for n in sorted(tree.nodes, key=lambda n: n.relative_path):
                perm = " [禁下载]" if not n.is_down and n.node_type != materials.FOLDER_TYPE else ""
                print(f"{'    ' * n.relative_path.count('/')}|- [{n.node_type}] {n.name} {n.size_text or '-'}{perm}")
            complete = tree.totals_match and not (tree.todos and folders)
            record(4, bool(tree.nodes) and complete, f"文件夹 {folders} 个 / 文件 {len(files)} 个 / "
                   f"目录授权{'有' if tree.coursedata_enc else '无'} / 根目录 {tree.total_declared} 项")
            TODOS.extend(tree.todos)
            if args.no_download:
                for n in (5, 6):
                    record(n, True, "已跳过（--no-download）")
            elif complete:
                db = Storage()
                stack.callback(db.close)
                verify_download(ses, course, files[:args.max_files or None],
                                materials.root_url(course, ctx.stuenc), report, db)
            else:
                record(5, False, "目录不完整，未执行下载")
                return 3
            tasks = homework.fetch_homework(ses, ctx.work_list_url)
            for task in tasks:
                print(f"   [{task.status or '?'}] {task.title}  {task.time_text}")
            record(7, bool(tasks), f"共获取 {len(tasks)} 条作业")
            return int(any(not ok for _, ok, _ in RESULTS))
    except Exception as exc:
        if step == 2 and isinstance(exc, SessionExpiredError):
            browser.discard_cookies()
        stopped = isinstance(exc, (RiskControlError, SessionExpiredError))
        message = f"链路中止（{exc if stopped else type(exc).__name__}）"
        record(step, False, message)
        TODOS.append(message)
        return step or (2 if stopped else 3)
    finally:
        write_report(args, course, tree, report, tasks)


if __name__ == "__main__":
    sys.exit(main())
