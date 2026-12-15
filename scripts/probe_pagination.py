"""定位有分页的目录，验证参数并对账。默认只在指定课程范围内查找。"""
import argparse
import sys
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import config
from app.core.api import courses, materials as mat
from app.core.session import RiskControlError, SessionExpiredError
from scripts._probe import bootstrap, hints, run

CANDIDATES = ("pages", "page", "pageNum", "currentPage", "pageIndex")


def find_paginated_layer(ses, base, referer, course_name):
    queue, visited, enc = deque([None]), set(), ""
    while queue:
        folder = queue.popleft()
        if folder and folder.data_id in visited:
            continue
        if folder:
            visited.add(folder.data_id)
        url = mat._folder_url(base, folder, enc) if folder else base
        prefix = folder.relative_path + "/" if folder else ""
        name = f"文件夹 {folder.relative_path}" if folder else "根目录"
        html = mat.read_page(ses, url, referer)
        nodes, token, pages = mat._parse_page(html, prefix)
        print(f"  [{course_name}] {name}，首页 {len(nodes)} 行")
        if (pages > 1 if pages is not None else len(nodes) >= config.PAGE_SIZE):
            return dict(url=url, html=html, nodes=nodes, enc=token, prefix=prefix, pages=pages,
                        ids={n.data_id for n in nodes if n.data_id}, candidate=True), name
        if not folder:
            enc = token
            if not enc:
                return None, "无目录授权"
        queue.extend(n for n in nodes if mat.can_expand(n))
    return None, "未找到分页层"


def try_param(ses, first, param, referer):
    resp = ses.get(f"{first['url']}&{param}=2", headers={"Referer": referer})
    resp.raise_for_status()
    html = mat._extract_html(resp.text)
    nodes, _ = mat.parse_datalist(html, first["prefix"])
    new = {n.data_id for n in nodes if n.data_id} - first["ids"]
    count = mat._TOTAL_RE.search(html)
    return dict(param=param, status=resp.status_code, rows=len(nodes), new=len(new),
                declared=int(count[1]) if count else 0, valid=bool(new), nodes=nodes)


def paginate_all(ses, first, param, referer, max_pages=None, second=None):
    nodes, _, pages, _, reason = mat.paginate(ses, first["url"], referer, first["prefix"], first["nodes"],
                                             first["pages"], param, max_pages or config.MAX_PAGES, second)
    return nodes, pages, reason


def deep_scan(ses, course_list, skip_ids):
    for course in course_list:
        if course.clazz_id in skip_ids:
            print(f"  [跳过] {course.name}（{course.clazz_id}）")
            continue
        try:
            ctx = courses.open_study_page(ses, course)
            base = mat.root_url(course, ctx.stuenc)
            layer, name = find_paginated_layer(ses, base, base, course.name)
            if layer:
                return course, ctx, layer, name
        except (RiskControlError, SessionExpiredError):
            raise
        except Exception as exc:
            print(f"  [跳过] {course.name}（{course.clazz_id}） {type(exc).__name__}")


def probe(ses, course_list, args):
    matched = course_list if args.scan_all else [c for c in course_list if args.course and args.course in c.name]
    skip = {s.strip() for s in args.skip.split(",") if s.strip()} if args.scan_all else set()
    found = deep_scan(ses, matched, skip)
    if not found:
        print("[结论] 指定范围内未找到分页样本。")
        return 3
    course, ctx, layer, name = found
    base = mat.root_url(course, ctx.stuenc)
    print(f"分页层 {course.name}（{course.clazz_id}）{name}，{'文件夹 XHR' if layer['prefix'] else '根目录完整页'}")
    hints(layer["html"], ("showPage", "pager", "pagination", "pageNo", "totalPage", "nextpage", "nextPage", "下一页", "尾页"))
    valid = None
    for param in CANDIDATES:
        result = try_param(ses, layer, param, base)
        print(f"{param:<12} HTTP {result['status']}  行数 {result['rows']}  新增 {result['new']}  "
              f"声明 {result['declared']}  {'← 有效' if result['valid'] else ''}")
        if result["valid"] and not valid:
            valid = result
    if not valid:
        print("[FAIL] 参数矩阵全部无效。")
        return 4
    nodes, count, reason = paginate_all(ses, layer, valid["param"], base, second=valid["nodes"])
    print(f"翻页参数 &{valid['param']}=N，共 {len(nodes)} 项，页数 {count}，声明页数 {layer['pages'] or '未知'}，{reason}")
    return 4 if layer["pages"] and (count != layer["pages"] or reason != "已达到声明页数") else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--course", default="Python程序设计基础", help="课程名（模糊匹配，可命中多门）")
    parser.add_argument("--scan-all", action="store_true", help="扩大到全部课程搜索样本")
    parser.add_argument("--skip", default="145747301,138254079,151451749", help="全量查找时跳过的班级 ID，逗号分隔")
    return run(bootstrap, probe, parser.parse_args())


if __name__ == "__main__":
    sys.exit(main())
