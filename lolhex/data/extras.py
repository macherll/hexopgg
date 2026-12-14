"""补充数据源：aramgg 高胜率单件装备与三海克斯组合 + hks.hhaef.com 多流派/特色玩法攻略。

用于补齐 OP.GG 出装页仅展示外服前几套主流出装的盲区（例如国服流行的 AD 爆杀塞拉斯、
毁坏仪式暴击书亚索/永恩、AP 男枪、皇子多流派等），且完全容错：若该接口暂时不可达，
不影响 OP.GG 主数据的正常同步与使用。
"""

from __future__ import annotations

import logging
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import requests

from . import http

log = logging.getLogger(__name__)

EXTRA_BASE = "https://hks.hhaef.com"
ITEMS_URL = EXTRA_BASE + "/api/data/items"
CHAMPION_URL = EXTRA_BASE + "/api/data/champions/{hid}"
GUIDES_LIST_URL = EXTRA_BASE + "/api/content/guides"
GUIDE_DETAIL_URL = EXTRA_BASE + "/api/content/guides/{slug}"
GUIDE_WEB_URL = EXTRA_BASE + "/guide/{slug}"

_BJT = timezone(timedelta(hours=8))
_MIN_ITEM_GAMES = 150
_MIN_ITEM_PICK = 0.025
_MAX_ITEMS_PER_HERO = 14
_MAX_COMBOS_PER_HERO = 5
_MAX_GUIDES_PER_HERO = 3
_ENTITY_TAG_RE = re.compile(r"\{\{(?:champion|item|augment):\d+\}\}")


def unwrap_icon_url(raw: str | None) -> str:
    """将 /api/media?url=... 代理路径还原为直连 CDN 图标地址。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    if "url=" in s and s.startswith("/api/media"):
        parsed = urllib.parse.urlparse(s)
        qs = urllib.parse.parse_qs(parsed.query)
        target = (qs.get("url") or [""])[0]
        if target:
            return target
    if s.startswith("/"):
        return EXTRA_BASE + s
    return s


def _make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": http.UA,
        "Accept": "application/json",
    })
    return s


def _retry_after_seconds(resp: requests.Response, default: float) -> float:
    raw = (resp.headers.get("Retry-After") or "").strip()
    if raw:
        try:
            val = float(raw)
            if val > 0:
                return min(val, 30.0)
        except ValueError:
            pass
    return default


def _get_json(session: requests.Session, url: str, *, timeout: float = 15, retries: int = 2):
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            r = session.get(url, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            last = http.FetchError(f"HTTP {r.status_code} {url}")
            if r.status_code in (403, 404):
                break
            if r.status_code == 429:
                time.sleep(_retry_after_seconds(r, 1.0 * (2 ** attempt)))
                continue
        except (requests.RequestException, ValueError) as e:
            last = e
        if attempt < retries:
            time.sleep(0.35 * (attempt + 1))
    raise http.FetchError(str(last))


def parse_items_catalog(payload: dict) -> dict[str, dict]:
    """解析全量海克斯大乱斗装备元数据（含毁坏仪式、暴食胫甲等模式专属装备）。"""
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return {}
    out: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("id") is None:
            continue
        iid = str(row["id"])
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        out[iid] = {
            "id": iid,
            "name": name,
            "icon": unwrap_icon_url(row.get("iconUrl")),
        }
    return out


def parse_champion_detail(payload: dict) -> tuple[list[dict], list[dict]]:
    """解析单英雄详情 JSON，返回 (high_win_items, augment_combos)。"""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return [], []

    raw_items = data.get("items") or []
    qualified: list[dict] = []
    fallback: list[dict] = []
    for row in raw_items:
        if not isinstance(row, dict) or row.get("id") is None:
            continue
        st = row.get("stats") or {}
        wr = st.get("winRate")
        pr = st.get("pickRate")
        games = st.get("games") or 0
        if not isinstance(wr, (int, float)) or not (0.0 <= wr <= 1.0):
            continue
        entry = {
            "item": str(row["id"]),
            "win": round(float(wr), 4),
            "pick": round(float(pr), 4) if isinstance(pr, (int, float)) else None,
            "games": int(games),
            "boots": bool(row.get("isBoots")),
        }
        fallback.append(entry)
        if games >= _MIN_ITEM_GAMES and (pr is None or pr >= _MIN_ITEM_PICK):
            qualified.append(entry)

    items = qualified or fallback
    items.sort(key=lambda x: (-x["win"], -(x.get("pick") or 0), -x["games"]))
    items = items[:_MAX_ITEMS_PER_HERO]

    combos: list[dict] = []
    for trio in data.get("augmentTrios") or []:
        if not isinstance(trio, dict):
            continue
        aids = [str(x) for x in (trio.get("augmentIds") or []) if x is not None]
        if len(aids) < 2:
            continue
        st = trio.get("stats") or {}
        wr = st.get("winRate")
        games = int(trio.get("games") or st.get("games") or 0)
        if not isinstance(wr, (int, float)) or not (0.0 <= wr <= 1.0):
            continue
        combos.append({
            "augments": aids,
            "win": round(float(wr), 4),
            "games": games,
        })
    combos.sort(key=lambda x: (-x["win"], -x["games"]))
    combos = combos[:_MAX_COMBOS_PER_HERO]
    return items, combos


def _clean_guide_text(text: str | None) -> str:
    s = _ENTITY_TAG_RE.sub("", str(text or ""))
    return re.sub(r"\s+", " ", s).strip()


def _guide_dedup_key(title: str) -> str:
    # 同一篇攻略有时会存在日期格式略异的重复条目，按核心中文词去重
    clean = re.sub(r"[·\-—：:｜|\s0-9\.a-zA-Z]+", "", title or "")
    return clean[:12] or (title or "").strip().lower()


def select_focused_guides(articles: list[dict]) -> list[dict]:
    """筛选面向具体 1~3 个英雄的玩法/流派攻略，每个英雄保留最新且去重后的前 N 篇。"""
    candidates = []
    for a in articles or []:
        if not isinstance(a, dict) or a.get("category") != "攻略":
            continue
        slug = str(a.get("slug") or "").strip()
        title = str(a.get("title") or "").strip()
        cids = [str(c) for c in (a.get("relatedChampionIds") or []) if c is not None]
        if not slug or not title or not (1 <= len(cids) <= 3):
            continue
        candidates.append({
            "slug": slug,
            "title": title,
            "summary": _clean_guide_text(a.get("summary")),
            "date": str(a.get("date") or ""),
            "champions": cids,
            "augments": [str(x) for x in (a.get("relatedAugmentIds") or []) if x is not None][:6],
        })

    # 按日期降序，单英雄专属攻略优先于多英雄攻略
    candidates.sort(key=lambda x: (x["date"], -len(x["champions"])), reverse=True)
    per_hero_count: dict[str, int] = {}
    per_hero_seen: dict[str, set[str]] = {}
    selected: dict[str, dict] = {}
    for art in candidates:
        dk = _guide_dedup_key(art["title"])
        keep_for = []
        for hid in art["champions"]:
            if per_hero_count.get(hid, 0) >= _MAX_GUIDES_PER_HERO:
                continue
            seen = per_hero_seen.setdefault(hid, set())
            if dk in seen:
                continue
            seen.add(dk)
            per_hero_count[hid] = per_hero_count.get(hid, 0) + 1
            keep_for.append(hid)
        if keep_for:
            selected[art["slug"]] = {**art, "target_heroes": keep_for}
    return list(selected.values())


def parse_guide_detail(article: dict, detail: dict | None) -> dict:
    """结合攻略详情补全核心出装 ID 与海克斯 ID，生成轻量展示卡片。"""
    det = detail if isinstance(detail, dict) else {}
    raw_items = det.get("relatedItemIds") or []
    raw_augs = det.get("relatedAugmentIds") or article.get("augments") or []
    return {
        "title": str(det.get("title") or article.get("title") or "").strip(),
        "summary": _clean_guide_text(det.get("summary") or article.get("summary")),
        "date": str(det.get("updatedAt") or det.get("date") or article.get("date") or "")[:10],
        "items": [str(x) for x in raw_items if x is not None][:6],
        "augments": [str(x) for x in raw_augs if x is not None][:6],
        "url": GUIDE_WEB_URL.format(slug=article["slug"]),
    }


def fetch_extras(
    hero_ids: list[str],
    *,
    max_workers: int = 12,
    timeout: float = 15,
    progress=None,
    cancel=None,
) -> dict:
    """并发抓取 aramgg 高胜率装备/三海克斯组合与 hks.hhaef.com 多流派攻略。"""
    with _make_session() as session:
        items_catalog = parse_items_catalog(_get_json(session, ITEMS_URL, timeout=timeout))
        guides_raw = _get_json(session, GUIDES_LIST_URL, timeout=timeout)
    focused_guides = select_focused_guides((guides_raw or {}).get("articles") or [])

    hero_items: dict[str, list[dict]] = {}
    hero_combos: dict[str, list[dict]] = {}
    hero_guides: dict[str, list[dict]] = {}
    lock = threading.Lock()

    total_tasks = len(hero_ids) + len(focused_guides)
    done_tasks = 0
    if progress:
        progress(0, total_tasks)

    def step_done():
        nonlocal done_tasks
        with lock:
            done_tasks += 1
            cur = done_tasks
        if progress:
            progress(cur, total_tasks)

    tls = threading.local()
    created_sessions: list[requests.Session] = []

    def thread_session() -> requests.Session:
        s = getattr(tls, "session", None)
        if s is None:
            s = _make_session()
            tls.session = s
            with lock:
                created_sessions.append(s)
        return s

    def fetch_one_hero(hid: str) -> None:
        if cancel and cancel():
            return
        try:
            payload = _get_json(thread_session(), CHAMPION_URL.format(hid=hid), timeout=timeout, retries=1)
            its, cmbs = parse_champion_detail(payload)
            with lock:
                if its:
                    hero_items[str(hid)] = its
                if cmbs:
                    hero_combos[str(hid)] = cmbs
        except Exception as e:
            log.debug("aramgg 英雄补充数据跳过 %s: %s", hid, e)
        finally:
            step_done()

    def fetch_one_guide(art: dict) -> None:
        if cancel and cancel():
            return
        try:
            detail = _get_json(thread_session(), GUIDE_DETAIL_URL.format(slug=art["slug"]), timeout=timeout, retries=1)
        except Exception as e:
            log.debug("hhaef 攻略详情跳过 %s: %s", art["slug"], e)
            detail = None
        finally:
            step_done()
        card = parse_guide_detail(art, detail)
        if not card["title"]:
            return
        with lock:
            for hid in art.get("target_heroes") or []:
                hero_guides.setdefault(str(hid), []).append(card)

    try:
        with ThreadPoolExecutor(max_workers=max(1, min(max_workers, 8))) as pool:
            futs = [pool.submit(fetch_one_hero, str(hid)) for hid in hero_ids]
            futs += [pool.submit(fetch_one_guide, art) for art in focused_guides]
            for fut in as_completed(futs):
                try:
                    fut.result()
                except Exception as e:
                    log.debug("补充数据抓取异常：%s", e)
    finally:
        for s in created_sessions:
            try:
                s.close()
            except Exception:
                pass

    for rows in hero_guides.values():
        rows.sort(key=lambda r: r.get("date") or "", reverse=True)

    return {
        "source": "aramgg+hhaef",
        "fetched_at": datetime.now(_BJT).isoformat(timespec="seconds"),
        "items": items_catalog,
        "hero_items": hero_items,
        "hero_combos": hero_combos,
        "hero_guides": hero_guides,
    }
