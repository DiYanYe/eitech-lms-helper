"""会话级请求调度。限速、取消、共享请求和风控状态覆盖所有工作线程。"""
import hashlib
import random
import threading
import time
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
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


@dataclass
class _Resource:
    lock: threading.Lock = field(default_factory=threading.Lock)
    loaded: float | None = None
    value: object = None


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
        self._stopped = threading.Event()
        self._local = threading.local()
        self._cache = defaultdict(_Resource)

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
        while (left := end - time.monotonic()) > 0:
            self.check()
            self._stopped.wait(min(.1, left))
        self.check()

    @contextmanager
    def _turn(self):
        """同一会话按到达顺序发起请求，避免后台连续查询长时间占用锁。"""
        ticket = object()
        with self._gate:
            self._waiting.append(ticket)
        try:
            with self._gate:
                while self._waiting[0] is not ticket:
                    self.check()
                    self._gate.wait(.1)
            self._wait(random.uniform(*config.REQUEST_DELAY))
            yield
        finally:
            with self._gate:
                self._waiting.remove(ticket)
                self._gate.notify_all()

    def invalidate(self, course_key):
        with self._gate:
            for key in list(self._cache):
                if key[0] == course_key:
                    del self._cache[key]

    def shared(self, key, ttl, load):
        """同一资源共用一把锁。刷新移除整个缓存项，在途请求只能写入旧对象。"""
        with self._gate:
            item = self._cache[key]
        while not item.lock.acquire(timeout=.1):
            self.check()
        try:
            self.check()
            if item.loaded is None or time.monotonic() - item.loaded >= ttl:
                value = load()
                self.check()
                item.value, item.loaded = value, time.monotonic()
            return item.value
        finally:
            item.lock.release()

    def _check_response(self, resp):
        if resp.status_code in (403, 412, 429):
            self.stop()
            raise RiskControlError(f"HTTP {resp.status_code}")
        location = resp.headers.get("location", "").lower()
        expired = any(s in location for s in ("passport2.chaoxing.com", "authserver", "/login"))
        if "text/html" in resp.headers.get("content-type", "").lower():
            resp.read()
            expired |= any(s in resp.text[:20000] for s in ("passport2.chaoxing.com", "统一身份认证"))
        if expired:
            self.stop()
            raise SessionExpiredError("登录已失效")

    def request(self, method: str, url: str, **kw) -> httpx.Response:
        follow = kw.pop("follow_redirects", False)
        for _ in range(10):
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

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def head(self, url, **kw):
        return self.request("HEAD", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    @contextmanager
    def stream(self, url, **kw):
        # 只让请求的发起和响应头检查占用调度锁，长文件写盘期间仍能浏览目录。
        with ExitStack() as stack:
            with self._turn():
                resp = stack.enter_context(self.client.stream("GET", url, **kw))
                self._check_response(resp)
                self.check()
            yield resp

    def close(self):
        self.stop()
        self.client.close()
