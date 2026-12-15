"""检查上传时间列和存储响应头。只输出结构与时间线索，不输出原始 HTML 或签名。"""
import argparse
import re
import sys
from pathlib import Path

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import config
from app.core import downloader
from app.core.api import courses, materials as mat
from scripts._probe import bootstrap, hints, run

_FULL = re.compile(mat._TOOPEN_RE.pattern + r"(?:\s*,\s*'([^']*)')" * 3)


def inspect_rows(html, limit, root):
    rows = BeautifulSoup(html, "lxml").select("ul.dataBody_td")
    print(f"本层共 {len(rows)} 行，检查前 {min(limit, len(rows))} 行")
    for i, ul in enumerate(rows[:limit], 1):
        print(f"行 {i} ul 属性名 {sorted(ul.attrs)}")
        for li in ul.find_all("li"):
            print(f"  li class={li.get('class')} 属性名={sorted(li.attrs)}")
    hints(str(rows[0]) if rows else html, ("上传", "时间", "日期", "time", "date", "create", "update"))
    if root:
        for i, ul in enumerate(rows[:3], 1):
            m = _FULL.search(str(ul))
            positions = [j for j in (11, 12, 13) if m and re.fullmatch(r"\d{10}|\d{13}", m[j])]
            print(f"行 {i} toOpen 疑似时间戳位置 {positions if m else '未匹配'}")


def probe_cldisk(ses, course, node, base):
    print(f"响应头探测 {node.relative_path}")
    direct, reason = downloader.resolve_direct_url(ses, course, node, base)
    if not direct:
        print(f"地址获取失败，{reason}")
        return
    resp = ses.head(direct, headers={"Referer": config.MOOC1 + "/"})
    print(f"{direct.split('/')[2]}  HEAD HTTP {resp.status_code}")
    for key in ("last-modified", "etag", "content-length", "content-type", "content-disposition", "date", "accept-ranges"):
        print(f"    {key}  {resp.headers.get(key, '（无）')}")


def probe(ses, course_list, args):
    course = next((c for c in course_list if args.course in c.name), None)
    if not course:
        print(f"[FAIL] 未匹配到课程“{args.course}”，可选课程")
        for c in course_list:
            print(f"  - {c.name}（clazzId={c.clazz_id}）")
        return 2
    print(f"课程 {course.name}（{courses.course_key(course)}）")
    base = mat.root_url(course, courses.open_study_page(ses, course).stuenc)
    url, prefix = base, ""
    while True:
        html = mat.read_page(ses, url, base)
        if not prefix and "dataBody" not in html:
            print(f"[FAIL] 根层未返回 dataBody（长度 {len(html)}）")
            return 2
        inspect_rows(html, args.rows, not prefix)
        nodes, enc = mat.parse_datalist(html, prefix)
        allowed = [n for n in nodes if mat.selectable(n)]
        target = next((n for n in allowed if n.node_type != mat.FOLDER_TYPE), None)
        if target or prefix or not allowed or not enc:
            break
        folder = allowed[0]
        print(f"下钻文件夹「{folder.name}」（dataId={folder.data_id}）")
        url, prefix = mat._folder_url(base, folder, enc), folder.relative_path + "/"
    for n in nodes[:5]:
        print(f"{n.relative_path[:50]!r}  remote_time_text={n.remote_time_text!r} remote_mtime={n.remote_mtime}")
    if target:
        probe_cldisk(ses, course, target, base)
    else:
        print("未找到可下载文件，跳过 cldisk 探测")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--course", default=config.TARGET_COURSE_NAME, help="课程名（模糊匹配）")
    parser.add_argument("--rows", type=int, default=3, help="检查时间字段的行数")
    return run(bootstrap, probe, parser.parse_args())


if __name__ == "__main__":
    sys.exit(main())
