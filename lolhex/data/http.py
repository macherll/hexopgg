"""公开数据源的最小 HTTP 封装：超时、重试、限速。"""

from __future__ import annotations

import json
import threading
import time

import requests

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0 Safari/537.36"
)

_session = requests.Session()
_session.headers.update({"User-Agent": UA, "Accept": "application/json,*/*"})
_lock = threading.Lock()
_last_request = 0.0
# 两次请求之间至少间隔多少秒；所有数据源共用，保证低频。
MIN_INTERVAL = 0.35


class FetchError(RuntimeError):
    pass


def make_session(accept: str = "application/json,*/*;q=0.8", **extra_headers: str) -> requests.Session:
    """创建一个带默认 User-Agent 和 Accept 的独立 Session（供并发抓取线程复用连接）。"""
    s = requests.Session()
    headers = {"User-Agent": UA, "Accept": accept}
    headers.update(extra_headers)
    s.headers.update(headers)
    return s


def retry_after_seconds(resp: requests.Response, default: float, *, max_wait: float = 30.0) -> float:
    """解析 HTTP 429 的 Retry-After 秒数并限制上限，解析失败回退 default。"""
    raw = (resp.headers.get("Retry-After") or "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return min(val, max_wait)
        except ValueError:
            pass
    return default


class ThreadSessionPool:
    """按线程懒创建并托管 requests.Session，with 退出时统一关闭，避免连接泄漏。"""

    def __init__(self, factory):
        self._factory = factory
        self._tls = threading.local()
        self._lock = threading.Lock()
        self._sessions: list[requests.Session] = []

    def get(self) -> requests.Session:
        s = getattr(self._tls, "session", None)
        if s is None:
            s = self._factory()
            self._tls.session = s
            with self._lock:
                self._sessions.append(s)
        return s

    def close(self) -> None:
        with self._lock:
            sessions = list(self._sessions)
            self._sessions.clear()
        for s in sessions:
            try:
                s.close()
            except Exception:
                pass

    def __enter__(self) -> "ThreadSessionPool":
        return self

    def __exit__(self, *args) -> None:
        self.close()


def _throttle() -> None:
    global _last_request
    with _lock:
        wait = _last_request + MIN_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_request = time.monotonic()


def get(url: str, *, timeout: float = 20, retries: int = 2, referer: str | None = None) -> requests.Response:
    headers = {"Referer": referer} if referer else None
    last: Exception | None = None
    for attempt in range(retries + 1):
        _throttle()
        try:
            r = _session.get(url, timeout=timeout, headers=headers)
            if r.status_code == 200:
                return r
            last = FetchError(f"HTTP {r.status_code} {url}")
            if r.status_code in (403, 404):
                break
        except requests.RequestException as e:  # 连接错误、超时
            last = e
        time.sleep(0.8 * (attempt + 1))
    raise FetchError(str(last))


def get_json(url: str, **kw):
    r = get(url, **kw)
    # 腾讯部分 .js 文件本身就是 JSON；统一用 utf-8 解。
    return json.loads(r.content.decode("utf-8-sig"))


def fetch(url: str, *, timeout: float = 30, headers: dict | None = None, on_bytes=None, request=None) -> bytes:
    """边下边报进度的下载（更新文件、统计数据用）：每收到一块就调 on_bytes(这一块的字节数)。"""
    get_response = requests.get if request is None else request
    with get_response(url, headers=headers, timeout=timeout, stream=True) as r:
        r.raise_for_status()
        chunks = []
        for chunk in r.iter_content(64 * 1024):
            chunks.append(chunk)
            if on_bytes:
                on_bytes(len(chunk))
        return b"".join(chunks)


def head_ok(url: str, timeout: float = 10) -> bool:
    _throttle()
    try:
        r = _session.head(url, timeout=timeout, allow_redirects=True)
        return r.status_code == 200
    except requests.RequestException:
        return False
