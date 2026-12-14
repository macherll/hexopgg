"""OP.GG 海克斯大乱斗（ARAM: Mayhem）数据源与本地缓存。

直接解析 OP.GG 页面内嵌的 Next.js RSC 数据（self.__next_f），无需浏览器驱动：
- 英雄梯队总榜：https://op.gg/zh-cn/lol/modes/aram-mayhem
- 单英雄海克斯强化：https://op.gg/zh-cn/lol/modes/aram-mayhem/<key>/augments
- 单英雄出装与加点：https://op.gg/zh-cn/lol/modes/aram-mayhem/<key>/build
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from ..config import atomic_write_text
from . import http
from .store import DataStore, _read

log = logging.getLogger(__name__)

OPGG_BASE = "https://op.gg/zh-cn/lol/modes/aram-mayhem"
OPGG_AUGMENTS_URL = OPGG_BASE + "/{key}/augments"
OPGG_BUILD_URL = OPGG_BASE + "/{key}/build"

BUNDLED_OPGG_DIR = Path(__file__).with_name("opgg_bundled")
OPGG_DATA_FILE = "opgg_data.json"
SCHEMA_VERSION = 1
SYNC_EVERY_S = 12 * 3600

RARITY_MAP = {1: "silver", 4: "gold", 8: "prismatic"}
TIER_LABELS = {0: "OP", 1: "T1", 2: "T2", 3: "T3", 4: "T4", 5: "T5"}
TIER_CN = {0: "OP", 1: "T1", 2: "T2", 3: "T3", 4: "T4", 5: "T5"}

_NEXT_F_RE = re.compile(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_PATCH_IMG_RE = re.compile(r"/meta/images/lol/(\d+\.\d+)\.\d+/")
_PATCH_TITLE_RE = re.compile(r"(\d+\.\d+)\s*版本")

_BJT = timezone(timedelta(hours=8))


def tier_label(tier: int | None) -> str:
    if tier in TIER_LABELS:
        return TIER_LABELS[tier]
    return ""


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    s = str(text).replace("<br />", "\n").replace("<br/>", "\n").replace("<br>", "\n")
    s = _TAG_RE.sub("", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def extract_next_chunks(html: str) -> list[str]:
    """提取 Next.js App Router 内嵌的 RSC 数据片段并解码转义字符串。"""
    out: list[str] = []
    for raw in _NEXT_F_RE.findall(html or ""):
        try:
            out.append(json.loads('"' + raw + '"'))
        except ValueError:
            continue
    return out


def _extract_patch(html: str) -> str:
    m = _PATCH_IMG_RE.search(html or "")
    if m:
        return m.group(1)
    m = _PATCH_TITLE_RE.search(html or "")
    return m.group(1) if m else ""


def _parse_json_at(text: str, start_marker: str):
    idx = text.find(start_marker)
    if idx == -1:
        return None
    dec = json.JSONDecoder()
    obj, _ = dec.raw_decode(text[idx:])
    return obj


def parse_modes_page(html: str) -> dict:
    """解析 OP.GG 海克斯大乱斗总榜页：版本、173 英雄列表（tier/rank）、全英雄海克斯总表。"""
    patch = _extract_patch(html)
    heroes: dict[str, dict] = {}
    global_augments: dict[str, dict] = {}
    augment_meta: dict[str, dict] = {}

    for chunk in extract_next_chunks(html):
        if not heroes and '"champion_id"' in chunk and '"tier"' in chunk:
            arr = _parse_json_at(chunk, '[{"key":')
            if isinstance(arr, list):
                for row in arr:
                    if not isinstance(row, dict) or "champion_id" not in row:
                        continue
                    hid = str(row["champion_id"])
                    heroes[hid] = {
                        "id": hid,
                        "key": str(row.get("key") or "").lower(),
                        "name": str(row.get("name") or ""),
                        "tier": int(row["tier"]) if isinstance(row.get("tier"), (int, float)) else None,
                        "rank": int(row["rank"]) if isinstance(row.get("rank"), (int, float)) else None,
                    }
        if not global_augments and '"performance"' in chunk and '"popular"' in chunk and '"champion_ids"' in chunk:
            obj = _parse_json_at(chunk, '{"data":')
            data = obj.get("data") if isinstance(obj, dict) else None
            if isinstance(data, list):
                for order, row in enumerate(data, 1):
                    if not isinstance(row, dict) or "id" not in row:
                        continue
                    aid = str(row["id"])
                    tier = row.get("tier")
                    perf = row.get("performance")
                    pop = row.get("popular")
                    rarity = RARITY_MAP.get(row.get("rarity"))
                    global_augments[aid] = {
                        "tier": int(tier) if isinstance(tier, (int, float)) else 5,
                        "perf": round(float(perf), 2) if isinstance(perf, (int, float)) else 0.0,
                        "pop": round(float(pop), 2) if isinstance(pop, (int, float)) else 0.0,
                        "order": order,
                        "named": bool(row.get("name")),
                    }
                    if row.get("name"):
                        augment_meta[aid] = {
                            "id": aid,
                            "name": str(row["name"]).strip(),
                            "en": str(row.get("key") or ""),
                            "rarity": rarity or "unknown",
                            "desc": strip_html(row.get("desc")),
                        }
    if not heroes:
        raise ValueError("OP.GG 总榜页未解析到英雄列表")
    return {
        "patch": patch,
        "heroes": heroes,
        "global_augments": global_augments,
        "augment_meta": augment_meta,
    }


def parse_hero_augments_page(html: str) -> tuple[dict[str, dict], dict[str, dict]]:
    """解析单英雄海克斯页，返回 (hero_augments_by_id, discovered_augment_meta)。"""
    augs: dict[str, dict] = {}
    meta: dict[str, dict] = {}
    for chunk in extract_next_chunks(html):
        if '"performance"' not in chunk or '"popular"' not in chunk:
            continue
        obj = _parse_json_at(chunk, '{"data":')
        data = obj.get("data") if isinstance(obj, dict) else None
        if not isinstance(data, list) or not data:
            continue
        # 确保是单英雄海克斯列表（不带 champion_ids）
        if any(isinstance(r, dict) and "champion_ids" in r for r in data[:5]):
            continue
        order = 0
        for row in data:
            if not isinstance(row, dict) or "id" not in row:
                continue
            aid = str(row["id"])
            named = bool(row.get("name"))
            if named:
                order += 1
            tier = row.get("tier")
            perf = row.get("performance")
            pop = row.get("popular")
            rarity = RARITY_MAP.get(row.get("rarity"))
            augs[aid] = {
                "tier": int(tier) if isinstance(tier, (int, float)) else 5,
                "perf": round(float(perf), 2) if isinstance(perf, (int, float)) else 0.0,
                "pop": round(float(pop), 2) if isinstance(pop, (int, float)) else 0.0,
                "order": order if named else 1000 + len(augs),
                "named": named,
            }
            if rarity:
                augs[aid]["rarity"] = rarity
            if named:
                meta[aid] = {
                    "id": aid,
                    "name": str(row["name"]).strip(),
                    "en": str(row.get("key") or ""),
                    "rarity": rarity or "unknown",
                    "desc": strip_html(row.get("desc")),
                }
        if augs:
            return augs, meta
    return augs, meta


def _item_ids_in(text: str) -> list[str]:
    return re.findall(r'"metaType":"item","metaId":(\d+)', text)


def parse_hero_build_page(html: str) -> dict:
    """解析单英雄出装页：召唤师技能、技能主副加点、出门装、鞋子、核心三件套。"""
    chunks = extract_next_chunks(html)
    spells: list[list[str]] = []
    skills: list[str] = []
    start: list[list[str]] = []
    boots: list[str] = []
    core: list[list[str]] = []

    for chunk in chunks:
        if "SummonerSpells Table" in chunk:
            pair = re.findall(r'"metaId":(\d+),"metaType":"spell"', chunk)
            if len(pair) == 2 and pair not in spells:
                spells.append(pair)
        if "SkillOrder Table" in chunk and not skills:
            raw_skills = re.findall(r'"metaType":"skill","metaId":"[^"]+","extraData":"([QWER])"', chunk)
            for s in raw_skills:
                if s in "QWE" and s not in skills:
                    skills.append(s)
        if "starter_items_" in chunk or "boots_" in chunk or "core_items_" in chunk:
            # 按行标记切段提取每一组装备 ID
            markers = list(re.finditer(r'"(starter_items|boots|core_items)_(\d+)"', chunk))
            for i, m in enumerate(markers):
                kind = m.group(1)
                end = markers[i + 1].start() if i + 1 < len(markers) else len(chunk)
                seg = chunk[m.start():end]
                if kind == "core_items":
                    # Builds Table chunk 88 末尾可能只有 core_items_0，后面行在独立 chunk；
                    # 同一 chunk 内同时有 starter/boots 时需在 Builds Table 处正确切片
                    pass
                ids = _item_ids_in(seg)
                if not ids:
                    continue
                if kind == "starter_items" and ids not in start:
                    start.append(ids)
                elif kind == "boots":
                    for iid in ids:
                        if iid not in boots:
                            boots.append(iid)
                elif kind == "core_items" and len(ids) >= 2 and ids[:3] not in core:
                    core.append(ids[:3])

    out: dict = {}
    if spells:
        out["spells"] = spells[:3]
    if skills:
        out["skills"] = skills[:3]
    if start:
        out["start"] = start[:2]
    if boots:
        out["boots"] = boots[:3]
    if core:
        out["core"] = core[:3]
    return out


def _make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": http.UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    return s


def _fetch_html(session: requests.Session, url: str, *, timeout: float = 20, retries: int = 2) -> str:
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            r = session.get(url, timeout=timeout)
            if r.status_code == 200:
                return r.text
            last = http.FetchError(f"HTTP {r.status_code} {url}")
            if r.status_code in (403, 404):
                break
        except requests.RequestException as e:
            last = e
        time.sleep(0.5 * (attempt + 1))
    raise http.FetchError(str(last))


def fetch_full_dataset(
    *,
    include_builds: bool = True,
    include_extras: bool = True,
    max_workers: int = 10,
    timeout: float = 20,
    progress=None,
    cancel=None,
) -> dict:
    """并发抓取 OP.GG 全部海克斯大乱斗英雄的海克斯梯队/表现分/选取率与出装，并可选附带补充数据。"""
    session = _make_session()
    modes_html = _fetch_html(session, OPGG_BASE, timeout=timeout)
    base = parse_modes_page(modes_html)
    heroes = base["heroes"]
    augment_meta = dict(base["augment_meta"])
    hero_augments: dict[str, dict[str, dict]] = {}
    hero_builds: dict[str, dict] = {}
    lock = threading.Lock()

    opgg_tasks = len(heroes) * (2 if include_builds else 1)
    est_extra_tasks = len(heroes) + 90 if include_extras else 0
    total_tasks = opgg_tasks + est_extra_tasks
    done_tasks = 0
    if progress:
        progress(0, total_tasks)

    def step_done():
        nonlocal done_tasks
        with lock:
            done_tasks += 1
            cur = done_tasks
        if progress:
            progress(min(cur, total_tasks), total_tasks)

    tls = threading.local()

    def thread_session() -> requests.Session:
        s = getattr(tls, "session", None)
        if s is None:
            s = _make_session()
            tls.session = s
        return s

    def fetch_hero(hid: str, key: str) -> None:
        if cancel and cancel():
            return
        local_session = thread_session()
        try:
            aug_html = _fetch_html(local_session, OPGG_AUGMENTS_URL.format(key=key), timeout=timeout)
            augs, meta = parse_hero_augments_page(aug_html)
            with lock:
                if augs:
                    hero_augments[hid] = augs
                for aid, m in meta.items():
                    if aid not in augment_meta or (not augment_meta[aid].get("desc") and m.get("desc")):
                        augment_meta[aid] = m
        finally:
            step_done()
        if include_builds and not (cancel and cancel()):
            try:
                bld_html = _fetch_html(local_session, OPGG_BUILD_URL.format(key=key), timeout=timeout)
                bld = parse_hero_build_page(bld_html)
                if bld:
                    with lock:
                        hero_builds[hid] = bld
            except Exception as e:
                log.debug("OP.GG 出装抓取跳过 %s (%s): %s", key, hid, e)
            finally:
                step_done()

    failed: list[str] = []
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(fetch_hero, hid, h["key"]): hid for hid, h in heroes.items() if h.get("key")}
        for fut in as_completed(futures):
            hid = futures[fut]
            try:
                fut.result()
            except Exception as e:
                failed.append(f"{hid}:{e}")

    if len(hero_augments) < max(1, int(len(heroes) * 0.8)):
        raise http.FetchError(f"OP.GG 抓取成功英雄过少（{len(hero_augments)}/{len(heroes)}），已放弃覆盖：{'; '.join(failed[:3])}")
    if failed:
        log.warning("OP.GG 部分英雄抓取出错（%d/%d）：%s", len(failed), len(heroes), "; ".join(failed[:5]))

    extras_data: dict | None = None
    if include_extras and not (cancel and cancel()):
        try:
            from . import extras

            def on_extra_progress(d: int, t: int) -> None:
                if progress:
                    progress(opgg_tasks + d, opgg_tasks + t)

            extras_data = extras.fetch_extras(
                list(heroes.keys()),
                max_workers=max_workers,
                timeout=min(timeout, 15),
                progress=on_extra_progress,
                cancel=cancel,
            )
        except Exception as e:
            log.warning("补充数据（aramgg/hhaef）抓取跳过，仅保留 OP.GG 主数据：%s", e)

    out = {
        "schema_version": SCHEMA_VERSION,
        "source": "opgg",
        "patch": base["patch"],
        "fetched_at": datetime.now(_BJT).isoformat(timespec="seconds"),
        "fetched_ts": int(time.time()),
        "heroes": heroes,
        "augments": augment_meta,
        "global_augments": base["global_augments"],
        "hero_augments": hero_augments,
        "hero_builds": hero_builds,
    }
    if extras_data:
        out["extras"] = extras_data
    return out


def validate_dataset(data: dict) -> dict:
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("OP.GG 数据格式版本不支持")
    if data.get("source") != "opgg":
        raise ValueError("OP.GG 数据来源标记不对")
    heroes = data.get("heroes")
    hero_augs = data.get("hero_augments")
    if not isinstance(heroes, dict) or len(heroes) < 50:
        raise ValueError("OP.GG 英雄表为空或不完整")
    if not isinstance(hero_augs, dict) or len(hero_augs) < 50:
        raise ValueError("OP.GG 英雄海克斯表为空或不完整")
    return data


def _patch_tuple(patch: str | None) -> tuple[int, ...]:
    parts = [p for p in str(patch or "").split(".") if p.isdigit()]
    return tuple(int(p) for p in parts[:3])


def _dataset_sort_key(data: dict) -> tuple:
    return (_patch_tuple(data.get("patch")), int(data.get("fetched_ts") or 0), str(data.get("fetched_at") or ""))


def _load_valid(path: Path) -> dict | None:
    d = _read(path)
    if not d:
        return None
    try:
        return validate_dataset(d)
    except ValueError as e:
        log.warning("OP.GG 数据 %s 校验失败：%s", path, e)
        return None


def opgg_score(tier: int | None, perf: float | None, pop: float | None) -> float:
    """将 OP.GG 的 tier (0=OP..5=T5)、performance、popular 换算为单调综合分（10~99）。

    保证高梯队永远高于低梯队（tier 0 > 1 > 2 > 3 > 4 > 5），同梯队内结合表现分与选取率排序。
    """
    t = 5 if tier is None else max(0, min(5, int(tier)))
    base = (5 - t) * 15.0 + 10.0  # 0->85, 1->70, 2->55, 3->40, 4->25, 5->10
    p_val = float(perf) if isinstance(perf, (int, float)) else 75.0
    pop_val = float(pop) if isinstance(pop, (int, float)) else 0.0
    perf_bonus = max(0.0, min(9.0, (p_val - 50.0) / 60.0 * 9.0))
    pop_bonus = max(0.0, min(4.9, pop_val * 0.8))
    return round(base + perf_bonus + pop_bonus, 2)


class OpggStore(DataStore):
    """以 OP.GG 海克斯大乱斗为核心数据源的本地存储与自动更新器。"""

    def __init__(
        self,
        root: Path,
        refresh_hours: float = 6.0,
        bundled: Path | None = None,
        check_updates: bool = True,
        sync_hours: float = 12.0,
    ):
        super().__init__(root, refresh_hours, managed=False)
        self.bundled = Path(bundled or BUNDLED_OPGG_DIR)
        self.opgg_dir = self.root / "opgg"
        self.check_updates = check_updates
        self.sync_every_s = sync_hours * 3600
        self.hold = lambda: False
        self.activation_guard = lambda: self._lock
        self.opgg_data: dict | None = None
        self.dataset_origin: str | None = None
        self.data_updated_at: float | None = None
        self.sync_error: str | None = None
        self.sync_progress: dict | None = None
        self.data_note: dict | None = None
        self.data_offer: dict | None = None
        self._last_sync = 0.0
        self._sync_lock = threading.Lock()
        self.reload_dataset()

    def reload_dataset(self) -> bool:
        bundled_d = _load_valid(self.bundled / OPGG_DATA_FILE)
        cached_d = _load_valid(self.opgg_dir / OPGG_DATA_FILE)
        chosen, origin = None, None
        if cached_d and bundled_d:
            if _dataset_sort_key(cached_d) >= _dataset_sort_key(bundled_d):
                chosen, origin = cached_d, "downloaded"
            else:
                chosen, origin = bundled_d, "bundled"
        elif cached_d:
            chosen, origin = cached_d, "downloaded"
        elif bundled_d:
            chosen, origin = bundled_d, "bundled"
        if self.hold():
            return False
        with self.activation_guard():
            if self.hold():
                return False
            prev_ts = (self.opgg_data or {}).get("fetched_ts")
            self.opgg_data = chosen
            self.dataset_origin = origin
            self._merged_augments_cache = None
            self._merged_items_cache = None
            self._apply_ranks()
            return bool(chosen and chosen.get("fetched_ts") != prev_ts)

    @property
    def items(self) -> dict[str, dict]:
        base = super().items
        extra_items = ((self.opgg_data or {}).get("extras") or {}).get("items") or {}
        if not extra_items:
            return base
        key = (id(base), id(extra_items))
        cached = getattr(self, "_merged_items_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        merged = dict(base)
        for iid, row in extra_items.items():
            if iid not in merged:
                merged[iid] = {"id": iid, "name": row.get("name") or iid, "icon": row.get("icon") or ""}
            else:
                cur = merged[iid]
                if not cur.get("icon") and row.get("icon"):
                    merged[iid] = {**cur, "icon": row["icon"]}
        self._merged_items_cache = (key, merged)
        return merged

    @property
    def augments(self) -> dict[str, dict]:
        base = super().augments
        opgg_meta = (self.opgg_data or {}).get("augments") or {}
        key = (id(base), id(opgg_meta))
        cached = getattr(self, "_merged_augments_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        merged = dict(base)
        for aid, row in opgg_meta.items():
            if aid not in merged:
                merged[aid] = {
                    "id": aid,
                    "name": row.get("name") or aid,
                    "en": row.get("en") or "",
                    "rarity": row.get("rarity") or "unknown",
                    "desc": row.get("desc") or "",
                    "icon": "",
                    "modes": ["KIWI"],
                    "source": "opgg",
                }
            else:
                cur = merged[aid]
                if (not cur.get("rarity") or cur.get("rarity") == "unknown") and row.get("rarity") not in (None, "unknown"):
                    merged[aid] = {**cur, "rarity": row["rarity"]}
        self._merged_augments_cache = (key, merged)
        return merged

    def _apply_ranks(self) -> None:
        if not self.opgg_data:
            self.ranks = {}
            return
        heroes = self.opgg_data.get("heroes") or {}
        total_heroes = len(heroes)
        hero_ranks = {}
        for hid, h in heroes.items():
            t = h.get("tier")
            r = h.get("rank")
            hero_ranks[hid] = {
                "tier": t,
                "tier_label": f"T{t}" if t is not None else "",
                "rank": r,
                "total": total_heroes,
            }
        global_augs = {}
        for aid, a in (self.opgg_data.get("global_augments") or {}).items():
            global_augs[aid] = {
                "tier": a.get("tier"),
                "tier_label": tier_label(a.get("tier")),
                "perf": a.get("perf"),
                "pop": a.get("pop"),
                "order": a.get("order"),
                "score": opgg_score(a.get("tier"), a.get("perf"), a.get("pop")),
            }
        self.ranks = {
            "source": "opgg",
            "patch": self.opgg_data.get("patch") or "",
            "heroes": hero_ranks,
            "augments": global_augs,
        }

    def opgg_hero_augments(self, hero_id: str) -> dict[str, dict]:
        if not self.opgg_data:
            return {}
        return (self.opgg_data.get("hero_augments") or {}).get(str(hero_id)) or {}

    def opgg_global_augments(self) -> dict[str, dict]:
        if not self.opgg_data:
            return {}
        return self.opgg_data.get("global_augments") or {}

    def win_data(self, hero_id: str, allow_network: bool = True) -> dict | None:
        if not self.opgg_data:
            return None
        hid = str(hero_id)
        h = (self.opgg_data.get("heroes") or {}).get(hid)
        augs = self.opgg_hero_augments(hid)
        if not h and not augs:
            return None
        return {
            "source": "opgg",
            "label": self.label(),
            "patch": self.opgg_data.get("patch") or "",
            "hero_tier": (h or {}).get("tier"),
            "hero_rank": (h or {}).get("rank"),
            "augments": augs,
        }

    def hero(self, hero_id: str, allow_network: bool = True) -> dict | None:
        hid = str(hero_id)
        base = dict(self.official_hero(hid, allow_network=False) or {})
        opgg = self.opgg_data or {}
        bld = (opgg.get("hero_builds") or {}).get(hid) or {}
        if bld:
            builds = dict(base.get("builds") or {})
            if bld.get("core"):
                builds["core"] = [{"items": list(row), "ordered": True} for row in bld["core"]]
            if bld.get("boots"):
                builds["shoes"] = [{"item": iid} for iid in bld["boots"]]
            if bld.get("start"):
                builds["start"] = [{"items": list(row)} for row in bld["start"]]
            base["builds"] = builds
            if bld.get("skills"):
                base["skills"] = [{"max": list(bld["skills"])}]
            if bld.get("spells"):
                base["opgg_spells"] = [list(pair) for pair in bld["spells"]]
        hero_augs = self.opgg_hero_augments(hid)
        if hero_augs:
            all_meta = self.augments
            rows = []
            for aid, st in hero_augs.items():
                meta = all_meta.get(aid) or {}
                if not st.get("named") and not meta.get("name"):
                    continue
                rows.append({
                    "id": aid,
                    "rarity": st.get("rarity") or meta.get("rarity"),
                    "tier": tier_label(st.get("tier")),
                    "opgg_tier": st.get("tier"),
                    "perf": st.get("perf"),
                    "pop": st.get("pop"),
                    "order": st.get("order", 9999),
                    "named": st.get("named", True),
                    "score": opgg_score(st.get("tier"), st.get("perf"), st.get("pop")),
                })
            rows.sort(key=lambda r: (
                0 if r.get("named") else 1,
                r.get("opgg_tier") if r.get("opgg_tier") is not None else 9,
                r.get("order", 9999),
                -(r.get("perf") or 0),
            ))
            base["augments"] = rows
        return base or None

    def hero_spells(self, hero_id: str) -> tuple[list[dict], str]:
        bld = ((self.opgg_data or {}).get("hero_builds") or {}).get(str(hero_id)) or {}
        spells = bld.get("spells") or []
        if not spells:
            return [], ""
        return [{"spells": list(pair)} for pair in spells if len(pair) == 2], self.label()

    def hero_items(self, hero_id: str) -> tuple[list[dict], str]:
        """返回 aramgg 单英雄高胜率散件（按胜率降序，含胜率/选取率/是否鞋子）。"""
        extras = (self.opgg_data or {}).get("extras") or {}
        rows = (extras.get("hero_items") or {}).get(str(hero_id)) or []
        if not rows:
            return [], ""
        return list(rows), "aramgg"

    def hero_combos(self, hero_id: str) -> list[dict]:
        """返回 aramgg 单英雄高胜率三海克斯组合 TOP 5。"""
        extras = (self.opgg_data or {}).get("extras") or {}
        return list((extras.get("hero_combos") or {}).get(str(hero_id)) or [])

    def hero_guides(self, hero_id: str) -> list[dict]:
        """返回 hks.hhaef.com 收录的单英雄多流派/特色玩法攻略卡片。"""
        extras = (self.opgg_data or {}).get("extras") or {}
        return list((extras.get("hero_guides") or {}).get(str(hero_id)) or [])

    def label(self) -> str:
        if not self.opgg_data:
            return "暂无 OP.GG 数据"
        p = self.opgg_data.get("patch") or "?"
        return f"OP.GG · {p} 版本"

    def _stale_opgg(self) -> bool:
        if not self.opgg_data:
            return True
        ts = int(self.opgg_data.get("fetched_ts") or 0)
        return time.time() - ts > self.sync_every_s

    def check_remote_patch(self, timeout: float = 10) -> str | None:
        """只请求一次 OP.GG 总榜页检查当前版本，避免无新版本时全量重抓。"""
        try:
            html = _fetch_html(_make_session(), OPGG_BASE, timeout=timeout, retries=1)
            return _extract_patch(html) or None
        except Exception as e:
            log.debug("检查 OP.GG 版本失败：%s", e)
            return None

    def sync_data(self, force: bool = False, manual: bool = False) -> bool:
        """从 OP.GG（及补充多流派数据源）实时抓取全英雄海克斯与出装，写入本地缓存并热切换。"""
        if self.hold():
            return False
        if not self._sync_lock.acquire(blocking=False):
            return False
        try:
            if not force and time.time() - self._last_sync < self.sync_every_s:
                return False
            self._last_sync = time.time()
            if not self.check_updates and not manual:
                return False
            if not force and not self._stale_opgg():
                remote_patch = self.check_remote_patch()
                local_patch = (self.opgg_data or {}).get("patch")
                if not remote_patch or remote_patch == local_patch:
                    return False
            self.sync_error = None
            self.sync_progress = {"done": 0, "total": 1}
            try:
                data = fetch_full_dataset(
                    include_builds=True,
                    include_extras=True,
                    progress=lambda d, t: setattr(self, "sync_progress", {"done": d, "total": t}),
                    cancel=self.hold,
                )
            except Exception as e:
                self.sync_error = str(e)[:240]
                log.warning("同步 OP.GG 数据失败：%s", e)
                return False
            finally:
                self.sync_progress = None
            if self.hold():
                return False
            validate_dataset(data)
            target = self.opgg_dir / OPGG_DATA_FILE
            atomic_write_text(target, json.dumps(data, ensure_ascii=False))
            changed = self.reload_dataset()
            self.data_updated_at = time.time()
            self.data_offer = None
            self.data_note = {
                "id": str(data.get("fetched_ts")),
                "text": f"OP.GG 数据已更新：{data.get('patch') or '?'} 版本（{len(data['heroes'])} 英雄）",
            }
            return changed or True
        finally:
            self._sync_lock.release()

    def refresh(self, force: bool = False) -> None:
        # 静态资源仍可在需要时补充（有 static_bundled.json 兜底），主更新走 OP.GG
        super().refresh(force)
        self.sync_data(force)

    def status(self) -> dict:
        s = super().status()
        d = self.opgg_data
        ex = (d or {}).get("extras") or {}
        s.update(
            dataset=bool(d),
            dataset_source="opgg",
            dataset_patch=(d or {}).get("patch"),
            dataset_snapshot=(d or {}).get("fetched_at"),
            dataset_origin=self.dataset_origin,
            dataset_heroes=len((d or {}).get("heroes") or {}),
            dataset_augments=len((d or {}).get("global_augments") or {}),
            dataset_revision=str((d or {}).get("fetched_ts") or ""),
            dataset_label=self.label(),
            extras_heroes=len(ex.get("hero_items") or {}),
            extras_guides=len(ex.get("hero_guides") or {}),
            bands_available=False,
            band=None,
            band_effective=None,
            data_updated_at=self.data_updated_at,
            sync_error=self.sync_error,
            data_progress=self.sync_progress,
            data_note=self.data_note,
            data_offer=self.data_offer,
        )
        return s
