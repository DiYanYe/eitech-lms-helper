"""会话级请求调度。限速、取消、共享请求和风控状态覆盖所有工作线程。"""
import hashlib
import random
import threading
import time
from contextlib import contextmanager
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

import httpx

from app import config


class RiskControlError(Exception):
    """命中平台风控（412/403/429）。"""


class SessionExpiredError(Exception):
    """登录态失效。"""


class Cancelled(Exception):
    """仅中止当前工作，或响应其他线程发起的全局停止。"""


_EXPIRE_MARKERS = ("passport2.chaoxing.com", "统一身份认证")


class ChaoxingSession:
    def __init__(self, cookies: dict, *, transport=None):
        uid = str(cookies.get("_uid") or uuid4().hex)
        self.account = hashlib.sha256(uid.encode()).hexdigest()
        # 不将无域名的登录凭据随签名直链发送到存储域。
        jar = httpx.Cookies()
        for name, value in cookies.items():
            jar.set(name, value, domain=".chaoxing.com", path="/")
        self.client = httpx.Client(
            cookies=jar, transport=transport,
            headers={"User-Agent": config.UA, "Accept-Language": "zh-CN,zh;q=0.9",
                     "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"},
            timeout=config.HTTP_TIMEOUT, follow_redirects=False)
        self._gate = threading.Condition()
        self._waiting = []
        self._busy = False
        self._stopped = threading.Event()
        self._local = threading.local()
        self._cache_lock = threading.Lock()
        self._locks = {}
        self._cache = {}

    @property
    def stopped(self):
        return self._stopped.is_set()

    def stop(self):
        self._stopped.set()

    @contextmanager
    def cancellable(self, should_stop):
        previous = getattr(self._local, "cancel", None)
        self._local.cancel = should_stop
        try:
            self.check()
            yield
        finally:
            self._local.cancel = previous

    def check(self):
        cancel = getattr(self._local, "cancel", None)
        if self.stopped or (cancel and cancel()):
            raise Cancelled()

    def _wait(self, seconds):
        end = time.monotonic() + seconds
        while True:
            self.check()
            left = end - time.monotonic()
            if left <= 0:
                return
            self._stopped.wait(min(0.1, left))

    @contextmanager
    def _acquire(self, lock):
        while not lock.acquire(timeout=0.1):
            self.check()
        try:
            self.check()
            yield
        finally:
            lock.release()

    @contextmanager
    def _turn(self):
        """同一会话按到达顺序发起请求，避免后台连续查询长时间占用锁。"""
        ticket = object()
        with self._gate:
            self._waiting.append(ticket)
            try:
                while self._busy or self._waiting[0] is not ticket:
                    self.check()
                    self._gate.wait(.1)
                self._busy = True
            finally:
                self._waiting.remove(ticket)
                self._gate.notify_all()
        try:
            self._wait(random.uniform(*config.REQUEST_DELAY))
            yield
        finally:
            with self._gate:
                self._busy = False
                self._gate.notify_all()

    def invalidate(self, course_key):
        with self._cache_lock:
            for key in list(self._locks):
                if key[0] == course_key:
                    self._cache.pop(key, None)
                    self._locks.pop(key)

    def shared(self, key, ttl, load):
        """合并同一课程资源的在途请求。失效后，旧请求不能回填新缓存。"""
        with self._cache_lock:
            lock = self._locks.setdefault(key, threading.Lock())
        with self._acquire(lock):
            with self._cache_lock:
                hit = self._cache.get(key)
            if hit and time.monotonic() - hit[0] < ttl:
                return hit[1]
            value = load()
            self.check()
            with self._cache_lock:
                if self._locks.get(key) is lock:
                    self._cache[key] = (time.monotonic(), value)
            return value

    def _check_response(self, resp):
        if resp.status_code in (403, 412, 429):
            self.stop()
            raise RiskControlError(f"HTTP {resp.status_code}")
        location = resp.headers.get("location", "").lower()
        expired = any(s in location for s in ("passport2.chaoxing.com", "authserver", "/login"))
        if "text/html" in resp.headers.get("content-type", "").lower():
            if not resp.is_stream_consumed:
                resp.read()
            expired |= any(s in resp.text[:20000] for s in _EXPIRE_MARKERS)
        if expired:
            self.stop()
            raise SessionExpiredError("登录已失效")

    def request(self, method: str, url: str, **kw) -> httpx.Response:
        follow = kw.pop("follow_redirects", False)
        for hop in range(10):
            for attempt in range(3):
                try:
                    with self._turn():
                        # 先检查响应头。即使风控响应的正文传输中断，也不能进入网络重试。
                        with self.client.stream(method, url, **kw) as resp:
                            self._check_response(resp)
                            resp.read()
                            self.check()
                    break
                except httpx.TransportError:
                    if attempt == 2:
                        raise
                    self._wait(2 * (attempt + 1))
            if not follow or not resp.has_redirect_location:
                return resp
            url = urljoin(str(resp.url), resp.headers["location"])
            parsed = urlsplit(url)
            if parsed.scheme != "https" or not (parsed.hostname or "").endswith(".chaoxing.com"):
                raise ValueError("学习页面跳转地址无效")
        raise ValueError("学习页面跳转过多")

    def get(self, url: str, **kw) -> httpx.Response:
        return self.request("GET", url, **kw)

    def head(self, url: str, **kw) -> httpx.Response:
        return self.request("HEAD", url, **kw)

    def post(self, url: str, **kw) -> httpx.Response:
        return self.request("POST", url, **kw)

    @contextmanager
    def stream(self, url, **kw):
        # 只让请求的发起和响应头检查占用调度锁，长文件写盘期间仍能浏览目录。
        with self._turn():
            req = self.client.build_request("GET", url, **kw)
            resp = self.client.send(req, stream=True)
            try:
                self._check_response(resp)
                self.check()
            except BaseException:
                resp.close()
                raise
        try:
            yield resp
        finally:
            resp.close()

    def close(self):
        self.stop()
        self.client.close()
