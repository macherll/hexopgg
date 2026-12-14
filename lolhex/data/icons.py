"""装备、召唤师技能的小图标：按需从腾讯 CDN 下载到本地，界面用本地文件显示。

界面线程只查本地文件，不等网络：没有就先返回 None（界面先显示文字），同时交给后台线程下载；
下载完成后 version 加一，界面据此重新渲染。
本地没有的先从内置的 item_icons.json（1.1.2，scripts/update_static.py 生成）解出来，连不上腾讯也有图标；
解出来的文件日期记成过期，联网时照样换成最新的。
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

from . import http

log = logging.getLogger(__name__)
MAX_AGE_S = 14 * 86400  # 图标很少变；两周后顺手重下一次，跟上版本改图
BUNDLED = Path(__file__).with_name("item_icons.json")
TENCENT_HOSTS = ("qq.com", "gtimg.cn", "gtimg.com")
_bundled: dict[str, dict[str, str]] | None = None


def _host_blocked(url: str, blocked_hosts: tuple[str, ...]) -> bool:
    if not blocked_hosts:
        return False
    u = ("https:" + url) if url.startswith("//") else url
    host = (urllib.parse.urlparse(u).hostname or "").lower()
    if not host:
        return False
    return any(host == b or host.endswith("." + b) for b in blocked_hosts)


def _to_png_bytes(content: bytes) -> bytes:
    """原样放行 PNG；对 CDN 返回的 WebP/JPEG 等格式自动转为 PNG 供 Qt 富文本显示。"""
    if content.startswith(b"\x89PNG"):
        return content
    try:
        from PIL import Image
        with Image.open(io.BytesIO(content)) as im:
            buf = io.BytesIO()
            im.convert("RGBA").save(buf, format="PNG")
            return buf.getvalue()
    except Exception as e:
        raise ValueError(f"非有效图片内容：{e}") from e


def bundled_icons(path: Path = BUNDLED) -> dict[str, dict[str, str]]:
    """内置图标 {kind: {key: PNG 的 base64}}；没有或坏了返回空。读一次就记住。"""
    global _bundled
    if _bundled is not None and path == BUNDLED:
        return _bundled
    try:
        d = json.loads(path.read_text(encoding="utf-8"))["icons"]
        out = {k: v for k, v in d.items() if isinstance(v, dict)}
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.info("内置图标读不到：%s", e)
        out = {}
    if path == BUNDLED:
        _bundled = out
    return out


class IconCache:
    def __init__(
        self,
        folder: Path,
        workers: int = 4,
        *,
        allow_network: bool = True,
        blocked_hosts: tuple[str, ...] = (),
    ):
        self.folder = folder
        self.version = 0
        self.allow_network = allow_network
        self.blocked_hosts = tuple(h.lower().lstrip(".") for h in blocked_hosts if h)
        self._pending: set[str] = set()
        self._failed: dict[str, float] = {}
        # Only successfully decoded bundled keys enter this set (bounded by the
        # reviewed snapshot). Compare cached bytes once per process, not per paint.
        self._bundled_ready: set[tuple[str, str]] = set()
        # 进程内缓存已确认存在的本地路径与 mtime，避免 Qt 主线程每次渲染都重复 stat 磁盘。
        self._path_cache: dict[tuple[str, str], tuple[str, float]] = {}
        self._lock = threading.Lock()
        self._tls = threading.local()
        self._sessions: list[requests.Session] = []
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="icons")

    def _session(self) -> requests.Session:
        s = getattr(self._tls, "session", None)
        if s is None:
            s = requests.Session()
            s.headers.update({"User-Agent": http.UA, "Accept": "image/*,*/*;q=0.8"})
            self._tls.session = s
            with self._lock:
                self._sessions.append(s)
        return s

    def close(self) -> None:
        self._pool.shutdown(wait=False)
        with self._lock:
            sessions = list(self._sessions)
            self._sessions.clear()
        for s in sessions:
            try:
                s.close()
            except Exception:
                pass

    def local(self, kind: str, key: str, url: str | None) -> str | None:
        """本地图标路径（给 Qt 富文本 <img> 用），还没有就后台下载并返回 None。"""
        if not key:
            return None
        skey = str(key)
        cache_key = (kind, skey)
        now = time.time()
        with self._lock:
            cached = self._path_cache.get(cache_key)
        if cached is not None:
            posix_path, mtime = cached
            if now - mtime < MAX_AGE_S:
                return posix_path
            if url and self.allow_network and not _host_blocked(url, self.blocked_hosts):
                self._fetch(self.folder / kind / f"{skey}.png", url, cache_key)
            return posix_path

        path = self.folder / kind / f"{skey}.png"
        if not self.allow_network and cache_key not in self._bundled_ready:
            changed = self._unpack(kind, skey, path)
            if changed is not None:
                self._bundled_ready.add(cache_key)
                if changed:
                    with self._lock:
                        self.version += 1
        exists = path.is_file()
        if not exists:
            unpacked = self._unpack(kind, skey, path)
            exists = unpacked is not None or path.is_file()
        mtime = 0.0
        if exists:
            try:
                mtime = path.stat().st_mtime
                posix_path = path.as_posix()
                with self._lock:
                    self._path_cache[cache_key] = (posix_path, mtime)
            except OSError:
                exists = False
        fresh = exists and (now - mtime < MAX_AGE_S)
        if not fresh and url and self.allow_network and not _host_blocked(url, self.blocked_hosts):
            self._fetch(path, url, cache_key)
        return path.as_posix() if exists else None

    @staticmethod
    def _unpack(kind: str, key: str, path: Path) -> bool | None:
        blob = (bundled_icons().get(kind) or {}).get(key)
        if not blob:
            return None
        try:
            body = base64.b64decode(blob)
            if path.is_file() and path.read_bytes() == body:
                return False
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(body)
            tmp.replace(path)
            old = time.time() - MAX_AGE_S - 1
            os.utime(path, (old, old))  # 记成过期：能联网时照样下最新的
            return True
        except (OSError, ValueError) as e:
            log.info("内置图标解不出 %s/%s：%s", kind, key, e)
            return None

    def _fetch(self, path: Path, url: str, cache_key: tuple[str, str]) -> None:
        tag = str(path)
        with self._lock:
            if tag in self._pending or time.time() - self._failed.get(tag, 0) < 600:
                return
            self._pending.add(tag)
        self._pool.submit(self._download, path, url, tag, cache_key)

    def _download(self, path: Path, url: str, tag: str, cache_key: tuple[str, str]) -> None:
        try:
            if url.startswith("//"):
                url = "https:" + url
            r = self._session().get(url, timeout=15)
            if r.status_code != 200 or not r.content:
                raise ValueError(f"HTTP {r.status_code}")
            png_bytes = _to_png_bytes(r.content)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
            tmp.write_bytes(png_bytes)
            tmp.replace(path)
            mtime = path.stat().st_mtime
            with self._lock:
                self._path_cache[cache_key] = (path.as_posix(), mtime)
                self.version += 1
        except Exception as e:
            log.info("图标下载失败 %s：%s", url, e)
            with self._lock:
                self._failed[tag] = time.time()
        finally:
            with self._lock:
                self._pending.discard(tag)
