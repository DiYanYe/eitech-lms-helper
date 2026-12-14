"""先按本地索引决策，确有需要才下载。校验成功后在目标目录内原子提交。"""
import hashlib
import os
import re
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from app import config
from app.core.api.courses import course_key
from app.core.api.materials import FOLDER_TYPE, selectable
from app.core.session import Cancelled, RiskControlError, SessionExpiredError
from app.utils import parse_size_text, path_key, sanitize_filename


@dataclass
class DownloadResult:
    relative_path: str
    status: str
    detail: str = ""
    bytes_written: int = 0


@dataclass
class DownloadReport:
    results: list = field(default_factory=list)


def _final_path(root, course_name, relative_path):
    parts = [sanitize_filename(p) for p in relative_path.split("/") if p]
    if not parts:
        raise ValueError("空文件名")
    return root.joinpath(sanitize_filename(course_name), *parts)


def _legacy_path(course_dir, dest, old):
    """只接受该课程原目录或旧「资料」层下、由 v1 同名冲突逻辑生成的精确别名。"""
    if not old:
        return dest
    recorded = Path(old["local_path"])
    legacy = course_dir / "资料" / dest.relative_to(course_dir)
    if recorded.parent not in (dest.parent, legacy.parent):
        return dest
    suffix = re.escape(dest.suffix)
    if not re.fullmatch(re.escape(dest.stem) + r"(?:\([1-9]\d*\)|_\d{10})?" + suffix,
                        recorded.name, re.IGNORECASE):
        return dest
    if recorded != dest and recorded.is_file():
        return recorded
    return dest


def _stamp(path):
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return st.st_size, st.st_mtime_ns, st.st_ino, st.st_dev


def _time_text(node):
    return " ".join(node.remote_time_text.split())


def _same_time(node, rec):
    # 同一个月日时分在次年解析出的年份会变，优先对比原文。
    text = _time_text(node)
    if text and rec.get("time_text"):
        return text == rec["time_text"]
    if text and rec["remote_mtime"] and not rec.get("time_text"):
        if text == datetime.fromtimestamp(rec["remote_mtime"]).strftime("%m-%d %H:%M"):
            return True
    return node.remote_mtime == rec["remote_mtime"]


def _plan_action(node, stamp, rec, verified=False):
    """纯决策。展示大小只用于辅助接纳历史文件，绝不单独触发覆盖。"""
    if stamp is None:
        return "fresh", ""
    if rec is None:
        hint = parse_size_text(node.size_text)
        matches = hint and abs(stamp[0] - hint) <= max(2048, hint * .05)
        if matches and stamp[0] > 0 and node.remote_mtime and stamp[1] == node.remote_mtime * 10**9:
            return "adopt", "已匹配本地文件的上传时间与大小"
        return "conflict", "已有同名文件，无法确认来源，保留本地文件"
    if not verified and (stamp[0] != rec["bytes_total"] or stamp[1] != rec["local_ns"]):
        return "conflict", "本地文件已修改，已保留"
    if rec["relative_path"] != node.relative_path:
        return "conflict", "不同资料映射到同一文件名，已保留原文件"
    if rec.get("legacy") and not rec["remote_mtime"]:
        return "adopt", "匹配历史记录"
    old_obj, new_obj = rec["object_id"], node.object_id
    same_time = _same_time(node, rec)
    if old_obj and new_obj and old_obj != new_obj:
        if node.data_id != rec["data_id"] and same_time:
            return "conflict", "同名资料的编号和内容均已变化，无法确认版本先后"
        if not same_time and (not node.remote_mtime or not rec["remote_mtime"]
                              or node.remote_mtime < rec["remote_mtime"]):
            return "conflict", "平台对象已变，无法确认版本先后"
        return "update", "平台文件对象已变更"
    if not same_time and node.remote_mtime and rec["remote_mtime"]:
        if node.remote_mtime > rec["remote_mtime"]:
            return "update", "平台有新版本"
        return "conflict", "平台时间倒退，已保留本地文件"
    if (old_obj and new_obj) or (node.data_id == rec["data_id"] and same_time and node.remote_mtime):
        return "skip_record", "下载记录与本地文件一致"
    return "conflict", "资料版本信息不足，已保留本地文件"


def resolve_direct_url(ses, course, node, referer):
    if not selectable(node) or node.node_type == FOLDER_TYPE:
        return None, "该项不可下载"
    resp = ses.get(config.DOWNLOAD_DATA, params={
        "dataId": node.data_id, "classId": course.clazz_id, "cpi": course.cpi,
        "courseId": course.course_id, "ut": "s"}, headers={"Referer": referer})
    if not resp.has_redirect_location:
        return None, f"平台未返回下载地址（HTTP {resp.status_code}）"
    url = urljoin(str(resp.url), resp.headers["location"])
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not (parsed.hostname or "").endswith(".cldisk.com"):
        return None, "下载地址不是预期的存储域"
    return url, ""


class _InvalidFile(Exception):
    pass


def _copy(chunks, out, check, progress=None, length=None):
    digest = hashlib.sha256()
    written = 0
    last = 0
    for chunk in chunks:
        check()
        if out is not None:
            out.write(chunk)
        digest.update(chunk)
        written += len(chunk)
        now = time.monotonic()
        if progress and (now - last >= .1 or written == length):
            progress(written, length or 0)
            last = now
    check()
    if written == 0 or (length is not None and written != length):
        raise _InvalidFile("文件为空或传输不完整")
    return written, digest.hexdigest()


def _read_local(path, out, check):
    with path.open("rb") as f:
        return _copy(iter(lambda: f.read(256 * 1024), b""), out, check)


def _download(ses, course, node, referer, out, check, progress):
    url, reason = resolve_direct_url(ses, course, node, referer)
    if not url:
        raise _InvalidFile(reason)
    check()
    headers = {"Referer": f"{config.MOOC1}/", "Accept-Encoding": "identity"}
    with ses.stream(url, headers=headers) as resp:
        mime = resp.headers.get("content-type", "").lower().split(";")[0]
        if resp.status_code != 200 or mime in ("text/html", "application/json", "application/xhtml+xml"):
            raise _InvalidFile(f"无效下载响应（HTTP {resp.status_code}）")
        size = resp.headers.get("content-length")
        if resp.headers.get("content-encoding", "identity") != "identity":
            size = None  # iter_bytes 已解码，不能与压缩长度比较
        return _copy(resp.iter_bytes(128 * 1024), out, check, progress,
                     int(size) if size is not None else None)


def _legacy_record(node, dest, old, stamp):
    """仅识别原位置且与旧基线吻合的文件。旧表没有账号/班级，不跨位置推断。"""
    if not old or not stamp or path_key(old["local_path"]) != path_key(dest):
        return None
    if old["bytes_total"] != stamp[0] or not stamp[0]:
        return None
    if old["remote_mtime"] is None:
        # v1 迁移前的条目只有实际字节数，无法确认本地原始修改时间。
        if node.remote_mtime is not None and stamp[1] // 10**9 != node.remote_mtime:
            return None
    elif stamp[1] != old["remote_mtime"] * 10**9:
        return None
    return dict(old, data_id=node.data_id, object_id="", local_ns=stamp[1],
                time_text="", sha256="", legacy=True)


def download_course(ses, course, files, storage, referer: str, report: DownloadReport,
                    root=None, on_result=None, on_progress=None, should_stop=None):
    root = Path(root or config.DOWNLOAD_ROOT).resolve()
    account, key = ses.account, course_key(course)
    files = list(files)
    course_dir = root / sanitize_filename(course.name)
    paths = [_final_path(root, course.name, n.relative_path) for n in files]
    targets = {}
    collisions = set()
    for n, dest in zip(files, paths):
        pk = path_key(dest)
        identity = n.data_id, n.relative_path
        if targets.setdefault(pk, identity) != identity:
            collisions.add(pk)
    records, legacy = storage.lookup(account, key, targets, [n.object_id for n in files],
                                     [n.relative_path for n in files])
    objects = defaultdict(dict)
    for pk, rec in records.items():
        if rec["object_id"] and rec["account"] == account:
            objects[rec["object_id"]][pk] = rec
    results, pending = [], []
    seen = set()

    def check():
        ses.check()
        if should_stop and should_stop():
            raise Cancelled()

    def flush():
        if pending:
            storage.save_records(pending)
            pending.clear()

    def remember(node, dest, stamp, digest, immediate=False):
        pk = path_key(dest)
        rec = dict(path_key=pk, account=account, course_key=key, data_id=node.data_id,
                   object_id=node.object_id, relative_path=node.relative_path,
                   local_path=str(dest), bytes_total=stamp[0], local_ns=stamp[1],
                   remote_mtime=node.remote_mtime, time_text=_time_text(node),
                   size_text=node.size_text, sha256=digest)
        pending.append(rec)
        if immediate or len(pending) >= 100:
            flush()
        records[pk] = rec
        if node.object_id:
            objects[node.object_id][pk] = rec

    def reuse(node, dest, out):
        # objectId 不是内容哈希。还需版本一致，且边复制边验证曾下载的 SHA-256。
        for pk, source in objects.get(node.object_id, {}).items():
            if (pk == path_key(dest) or records.get(pk) is not source or not source["sha256"]
                    or not _same_time(node, source) or source["size_text"] != node.size_text):
                continue
            src = Path(source["local_path"])
            try:
                if src.is_symlink() or src.stat().st_size != source["bytes_total"]:
                    continue
                count, digest = _read_local(src, out, check)
                if digest == source["sha256"]:
                    return count, digest
            except (OSError, _InvalidFile):
                pass
            out.seek(0)
            out.truncate()
        return None

    def handle(node, dest):
        rel = node.relative_path
        if node.special or not node.is_down or node.node_type in ("afolder", "tch-courseware"):
            return DownloadResult(rel, "forbidden", "目录或教师未开放下载")
        if not node.data_id:
            return DownloadResult(rel, "failed", "缺少资料编号")
        if path_key(dest) in collisions:
            return DownloadResult(rel, "conflict", "多项资料对应同一目标路径，请分别选择")
        old = legacy.get(rel)
        if path_key(dest) not in records and old:
            previous = _legacy_path(course_dir, dest, old)
            if previous != dest and path_key(previous) in targets:
                return DownloadResult(rel, "conflict", "历史保存位置与本批其他文件冲突")
            dest = previous
        if not dest.resolve().is_relative_to(root) or dest.is_symlink():
            return DownloadResult(rel, "conflict", "目标路径指向链接或下载目录外")
        pk = path_key(dest)
        identity = (node.data_id, pk, node.object_id, node.remote_mtime)
        if identity in seen:
            return DownloadResult(rel, "skip_record", "批次中已处理")
        seen.add(identity)
        stamp = _stamp(dest)
        rec = records.get(pk)
        if rec and (rec["account"], rec["course_key"]) != (account, key):
            if stamp:
                return DownloadResult(rel, "conflict", "其他课程或账号已使用此路径，请更改下载目录")
            rec = None
        historical = not rec
        if not rec:
            rec = _legacy_record(node, dest, old, stamp)
        verified = False
        if rec and stamp and rec["sha256"] and stamp[0] == rec["bytes_total"] and stamp[1] != rec["local_ns"]:
            verified = _read_local(dest, None, check)[1] == rec["sha256"]
        action, reason = _plan_action(node, stamp, rec, verified)
        if action in ("adopt", "skip_record"):
            if historical or verified:
                digest = rec["sha256"] if rec else ""
                if rec and rec.get("legacy") and rec["remote_mtime"] and node.object_id:
                    # 已有旧下载记录首次复用时仅需本地读取一次，无需重新联网。
                    digest = _read_local(dest, None, check)[1]
                remember(node, dest, stamp, digest)
            return DownloadResult(rel, "skip_exist" if historical else action, reason)
        if action == "conflict":
            return DownloadResult(rel, action, reason)
        if action == "update" and rec["sha256"] and not verified:
            if _read_local(dest, None, check)[1] != rec["sha256"]:
                return DownloadResult(rel, "conflict", "本地内容已修改，已保留")
        check()
        dest.parent.mkdir(parents=True, exist_ok=True)
        temp = tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".eitech-", suffix=".part", delete=False)
        part = Path(temp.name)
        try:
            with temp:
                copied = reuse(node, dest, temp)
                if copied:
                    count, digest = copied
                else:
                    progress = (lambda w, t: on_progress(node, w, t)) if on_progress else None
                    count, digest = _download(ses, course, node, referer, temp, check, progress)
            if node.remote_mtime is not None:
                os.utime(part, (node.remote_mtime, node.remote_mtime))
            check()
            if _stamp(dest) != stamp or dest.is_symlink() or not dest.resolve().is_relative_to(root):
                return DownloadResult(rel, "conflict", "处理期间目标文件有变化，已保留")
            if stamp is None:
                os.rename(part, dest)  # Windows：若有其他进程抢先创建目标，则失败而不覆盖
            else:
                os.replace(part, dest)
            remember(node, dest, _stamp(dest), digest, immediate=True)
            status = "reused" if copied else "updated" if action == "update" else "done"
            return DownloadResult(rel, status, "本地校验并复制" if copied else reason, count)
        finally:
            part.unlink(missing_ok=True)

    try:
        for node, dest in zip(files, paths):
            try:
                check()
                result = handle(node, dest)
            except (RiskControlError, SessionExpiredError):
                raise
            except Cancelled:
                result = DownloadResult(node.relative_path, "cancelled", "已取消")
            except (httpx.HTTPError, OSError, _InvalidFile, ValueError) as e:
                reason = str(e) if isinstance(e, _InvalidFile) else f"处理失败（{type(e).__name__}）"
                result = DownloadResult(node.relative_path, "failed", reason)
            results.append(result)
            if on_result:
                on_result(node, result)
    finally:
        flush()
        report.results.extend(results)
    return results
