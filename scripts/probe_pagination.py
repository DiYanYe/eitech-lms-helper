# -*- coding: utf-8 -*-
"""分页参数探针：实测确认 stu-datalist 的翻页参数名与作用范围。

用法：
  python scripts/probe_pagination.py                       # 探测默认课程（Python程序设计基础）
  python scripts/probe_pagination.py --course 课程名
  python scripts/probe_pagination.py --scan-all            # 显式允许跨课程找分页样本

流程：会话获取 → 课程列表 → 按 totalPages 找分页层 → 参数矩阵探测第 2 页 → 逐页对账。
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config  # noqa: E402
from app.core import browser  # noqa: E402
from app.core.api import courses as courses_api  # noqa: E402
from app.core.api import materials as materials_api  # noqa: E402
from app.core.session import ChaoxingSession, RiskControlError, SessionExpiredError  # noqa: E402

CANDIDATES = ["pages", "page", "pageNum", "currentPage", "pageIndex"]


def bootstrap():
    """返回 (ses, course_list)。Cookie 缓存优先；失效（SessionExpired）自动重登。"""
    cookies = browser.load_cookies()
    if cookies:
        ses = ChaoxingSession(cookies)
        try:
            return ses, courses_api.fetch_course_list(ses)
        except SessionExpiredError:
            ses.close()
            print("[1] 缓存 Cookie 已失效，请在弹出的 Edge 中重新登录...")
    cookies, _ua = browser.login_interactive()
    browser.save_cookies(cookies)
    ses = ChaoxingSession(cookies)
    print("[1] 重新登录成功，Cookie 已刷新缓存")
    return ses, courses_api.fetch_course_list(ses)


def fetch_layer(ses, url, referer, prefix=""):
    """拉取首屏并区分总页数与当前页行数。"""
    resp = ses.get(url, headers={"Referer": referer})
    resp.raise_for_status()
    html = materials_api._extract_html(resp.text)
    nodes, enc, pages = materials_api._parse_page(html, prefix)
    return {
        "url": url, "html": html, "nodes": nodes, "enc": enc, "prefix": prefix,
        "pages": pages, "candidate": pages > 1 if pages is not None else len(nodes) >= config.PAGE_SIZE,
        "ids": {n.data_id for n in nodes if n.data_id},
    }


def find_paginated_layer(ses, base, referer, course_name):
    """优先依据 totalPages，仅在缺失时用满页作为候选条件。"""
    from collections import deque
    root = fetch_layer(ses, base, referer)
    print(f"  [{course_name}] 根目录：首页 {len(root['nodes'])} 行")
    if root["candidate"]:
        return root, "根目录"
    if not root["enc"]:
        return None, "无目录授权"
    queue = deque((nd, nd.relative_path) for nd in root["nodes"]
                  if nd.node_type == materials_api.FOLDER_TYPE and materials_api.selectable(nd))
    visited = set()
    while queue:
        folder, path = queue.popleft()
        if folder.data_id in visited:
            continue
        visited.add(folder.data_id)
        url = materials_api._folder_url(base, folder, root["enc"])
        layer = fetch_layer(ses, url, referer, path + "/")
        print(f"  [{course_name}] {path}：首页 {len(layer['nodes'])} 行")
        if layer["candidate"]:
            return layer, f"文件夹 {path}"
        queue.extend((nd, nd.relative_path) for nd in layer["nodes"]
                     if nd.node_type == materials_api.FOLDER_TYPE and materials_api.selectable(nd))
    return None, "未找到分页层"


def try_param(ses, first, param, referer):
    """试一个参数名取第 2 页，返回判定结果。"""
    resp = ses.get(first["url"] + f"&{param}=2", headers={"Referer": referer})
    resp.raise_for_status()
    html = materials_api._extract_html(resp.text)
    nodes, _ = materials_api.parse_datalist(html, first["prefix"])
    new_ids = {n.data_id for n in nodes if n.data_id} - first["ids"]
    m = materials_api._TOTAL_RE.search(html)
    return {
        "param": param, "status": resp.status_code, "rows": len(nodes),
        "new": len(new_ids), "declared": int(m.group(1)) if m else 0,
        "valid": bool(new_ids), "nodes": nodes,
    }


def paginate_all(ses, first, param, referer, max_pages=None, second=None):
    """用确认的参数逐页抓全，直到出现不满页或无新行。返回 (全部节点, 实际页数, 终止原因)。"""
    nodes = list(first["nodes"])
    seen = set(first["ids"])
    max_pages = max_pages or config.MAX_PAGES
    pages = 1
    reason = "第 1 页未满页" if len(nodes) < config.PAGE_SIZE else ""
    for page in range(2, max_pages + 1):
        if page == 2 and second is not None:
            page_nodes = second
        else:
            resp = ses.get(first["url"] + f"&{param}={page}", headers={"Referer": referer})
            resp.raise_for_status()
            html = materials_api._extract_html(resp.text)
            page_nodes, _ = materials_api.parse_datalist(html, first["prefix"])
        new = [n for n in page_nodes if n.data_id and n.data_id not in seen]
        pages = page
        if not new:
            reason = "该页无新行（已抓全或参数失效）"
            break
        seen.update(n.data_id for n in new)
        nodes.extend(new)
        if first["pages"] and page >= first["pages"]:
            reason = "已达到声明页数"
            break
        if not first["pages"] and len(page_nodes) < config.PAGE_SIZE:
            reason = "末页不满页（正常终止）"
            break
    else:
        reason = f"达到 MAX_PAGES={max_pages} 上限（可能未抓全！）"
    return nodes, pages, reason


def deep_scan(ses, course_list, skip_ids):
    """逐课程 BFS 找第一个分页层。返回 (course, ctx, layer, desc) 或 None。"""
    for c in course_list:
        if c.clazz_id in skip_ids:
            print(f"  [跳过] {c.name}（{c.clazz_id}）")
            continue
        try:
            ctx = courses_api.open_study_page(ses, c)
            if not ctx.stuenc:
                print(f"  [跳过] {c.name}（{c.clazz_id}）：stuenc 缺失")
                continue
            base = materials_api.root_url(c, ctx.stuenc)
            layer, desc = find_paginated_layer(ses, base, base, f"{c.name}({c.clazz_id})")
        except (RiskControlError, SessionExpiredError):
            raise
        except Exception as e:
            print(f"  [跳过] {c.name}（{c.clazz_id}）：{type(e).__name__}")
            continue
        if layer:
            return c, ctx, layer, desc
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="stu-datalist 分页参数探针")
    ap.add_argument("--course", default="Python程序设计基础", help="课程名（模糊匹配，可命中多门）")
    ap.add_argument("--scan-all", action="store_true", help="跳过指定课程扫描，直接全量深扫")
    ap.add_argument("--skip", default="145747301,138254079,151451749",
                    help="深扫时跳过的 clazzId（逗号分隔；默认跳过两门 Python 课与计算机组成原理）")
    args = ap.parse_args()
    skip_ids = {s.strip() for s in args.skip.split(",") if s.strip()}

    try:
        ses, course_list = bootstrap()
    except Exception as e:
        print(f"[FAIL] 会话获取失败：{type(e).__name__}")
        return 1

    try:
        matched = course_list if args.scan_all else [c for c in course_list if args.course and args.course in c.name]
        found = deep_scan(ses, matched, skip_ids if args.scan_all else set())
        if not found:
            print("[结论] 指定范围内未找到分页样本。")
            return 3
        target, ctx, target_layer, target_desc = found
        print(f"[2] 分页层定位：{target.name} {target_desc}（首页 {len(target_layer['nodes'])} 行）")

        # ---------- 参数矩阵 ----------
        base = materials_api.root_url(target, ctx.stuenc)
        print(f"[3] 翻页控件线索（目标层 HTML 关键字扫描）：")
        for kw in ("showPage", "pager", "pagination", "pageNo", "totalPage",
                   "nextpage", "nextPage", "下一页", "尾页"):
            idx = target_layer["html"].find(kw)
            if idx > -1:
                print(f"  线索“{kw}”@{idx}")
        print("[3] 参数矩阵探测")
        results = []
        for param in CANDIDATES:
            r = try_param(ses, target_layer, param, base)
            results.append(r)
            print(f"  {param:<12} HTTP {r['status']}  行数 {r['rows']}  新增 {r['new']}  "
                  f"声明 {r['declared']}  {'← 有效' if r['valid'] else ''}")
        valid = [r for r in results if r["valid"]]
        if not valid:
            print("[FAIL] 参数矩阵全部无效。")
            return 4

        param = valid[0]["param"]
        print(f"[3] 结论：翻页参数 = &{param}=N")

        # ---------- 逐页抓全 ----------
        print("[4] 逐页抓取...")
        all_nodes, pages, reason = paginate_all(ses, target_layer, param, base, second=valid[0]["nodes"])
        print(f"  共 {pages} 页，抓到 {len(all_nodes)} 个节点；终止：{reason}")

        # ---------- 作用域验证 ----------
        print("[5] 作用域验证：参数在根目录完整页 / 文件夹 XHR 两种形态下是否一致")
        print(f"  目标层 URL 形态：{'文件夹 XHR（isAjax）' if 'isAjax' in target_layer['url'] else '根目录完整页'}")
        print("  （另一种形态的验证在修复复验时由 verify_mvp 全树对账覆盖）")

        print(f"\n===== 最终结论 =====")
        print(f"翻页参数：&{param}=N（N 从 2 开始）")
        print(f"样本课程：{target.name}（clazzId={target.clazz_id}）")
        expected = target_layer["pages"]
        print(f"对账：{len(all_nodes)} 项，页数 {pages}，声明页数 {expected or '未知'}")
        return 4 if (expected and (pages != expected or reason != "已达到声明页数")) else 0
    except RiskControlError as e:
        print(f"[FAIL] 命中风控，立即停止：{e}")
        return 2
    except SessionExpiredError as e:
        print(f"[FAIL] 登录态失效：{e}")
        return 1
    finally:
        ses.close()


if __name__ == "__main__":
    sys.exit(main())
