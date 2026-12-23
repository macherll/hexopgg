"""OP.GG 海克斯大乱斗（ARAM: Mayhem）数据源与本地缓存。

直接解析 OP.GG 页面内嵌的 Next.js RSC 数据（self.__next_f），无需浏览器驱动：
- 英雄梯队总榜：https://op.gg/zh-cn/lol/modes/aram-mayhem
- 单英雄海克斯强化：https://op.gg/zh-cn/lol/modes/aram-mayhem/<key>/augments
- 单英雄出装与加点：https://op.gg/zh-cn/lol/modes/aram-mayhem/<key>/build
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from .. import DATA_REPO
from ..config import atomic_write_text
from . import http
from .store import DataStore, _read

log = logging.getLogger(__name__)

OPGG_BASE = "https://op.gg/zh-cn/lol/modes/aram-mayhem"
OPGG_AUGMENTS_URL = OPGG_BASE + "/{key}/augments"
OPGG_BUILD_URL = OPGG_BASE + "/{key}/build"

BUNDLED_OPGG_DIR = Path(__file__).with_name("opgg_bundled")
OPGG_DATA_FILE = "opgg_data.json"
OPGG_DATA_GZ_FILE = "opgg_data.json.gz"
OPGG_META_FILE = "meta.json"
PREBUILT_BASE = f"https://raw.githubusercontent.com/{DATA_REPO}/main/lolhex/data/opgg_bundled"
SCHEMA_VERSION = 1
COMPACT_SCHEMA_VERSION = 2
SUPPORTED_SCHEMA_VERSIONS = (SCHEMA_VERSION, COMPACT_SCHEMA_VERSION)
SYNC_EVERY_S = 12 * 3600
_FAIL_RETRY_S = 600.0  # 同步失败后的短退避（10 分钟），避免偶发网络抖动导致 12 小时内不再重试
_MIN_UNNAMED_POP = 0.05  # 压缩存储时过滤 pop < 0.05% 的废旧无名海克斯条目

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
    dec = json.JSONDecoder()
    pos = 0
    while True:
        idx = text.find(start_marker, pos)
        if idx == -1:
            return None
        try:
            obj, _ = dec.raw_decode(text[idx:])
            return obj
        except ValueError:
            pos = idx + len(start_marker)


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
    return http.make_session(
        "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        **{"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
    )


def _retry_after_seconds(resp: requests.Response, default: float) -> float:
    return http.retry_after_seconds(resp, default)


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
            if r.status_code == 429:
                time.sleep(_retry_after_seconds(r, 1.5 * (2 ** attempt)))
                continue
        except requests.RequestException as e:
            last = e
        if attempt < retries:
            time.sleep(0.5 * (attempt + 1))
    raise http.FetchError(str(last))


def fetch_full_dataset(
    *,
    include_builds: bool = True,
    include_extras: bool = True,
    require_extras: bool = False,
    fallback_extras: dict | None = None,
    max_workers: int = 10,
    timeout: float = 20,
    progress=None,
    cancel=None,
) -> dict:
    """并发抓取 OP.GG 全部海克斯大乱斗英雄的海克斯梯队/表现分/选取率与出装，并可选附带补充数据。"""
    with _make_session() as session:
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

    failed: list[str] = []
    with http.ThreadSessionPool(_make_session) as sessions:
        def fetch_hero(hid: str, key: str) -> None:
            if cancel and cancel():
                return
            local_session = sessions.get()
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

            fetched_extras = extras.fetch_extras(
                list(heroes.keys()),
                max_workers=max_workers,
                timeout=min(timeout, 15),
                progress=on_extra_progress,
                cancel=cancel,
            )
            min_extra_heroes = max(1, int(len(heroes) * 0.5))
            if len(fetched_extras.get("hero_items") or {}) >= min_extra_heroes:
                extras_data = fetched_extras
            else:
                raise http.FetchError(
                    f"补充数据英雄覆盖过少（{len(fetched_extras.get('hero_items') or {})}/{len(heroes)}）"
                )
        except Exception as e:
            if require_extras:
                raise http.FetchError(f"补充数据（aramgg/hhaef）抓取失败：{e}") from e
            if isinstance(fallback_extras, dict) and fallback_extras.get("hero_items"):
                log.warning("补充数据（aramgg/hhaef）抓取失败，保留上一份已有补充数据：%s", e)
                extras_data = fallback_extras
            else:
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
    if not isinstance(data, dict) or data.get("schema_version") not in SUPPORTED_SCHEMA_VERSIONS:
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


def _compact_aug_row(row: dict | list) -> list | None:
    if isinstance(row, list):
        return row
    if not isinstance(row, dict):
        return None
    named = bool(row.get("named", True))
    pop = round(float(row.get("pop") or 0.0), 2)
    if not named and pop < _MIN_UNNAMED_POP:
        return None
    tier = int(row["tier"]) if isinstance(row.get("tier"), (int, float)) else 5
    perf = round(float(row.get("perf") or 0.0), 2)
    order = int(row.get("order") or 0)
    if named:
        return [tier, perf, pop, order]
    return [tier, perf, pop, order, 0]


def _expand_aug_row(row: dict | list, rarity: str | None = None) -> dict:
    if isinstance(row, dict):
        if rarity and not row.get("rarity"):
            return {**row, "rarity": rarity}
        return row
    if isinstance(row, list) and len(row) >= 4:
        named = not (len(row) >= 5 and not row[4])
        out = {
            "tier": int(row[0]),
            "perf": float(row[1]),
            "pop": float(row[2]),
            "order": int(row[3]),
            "named": named,
        }
        if rarity:
            out["rarity"] = rarity
        return out
    return {"tier": 5, "perf": 0.0, "pop": 0.0, "order": 9999, "named": False}


def compact_dataset(data: dict) -> dict:
    """将 OP.GG 数据集转为紧凑 v2 结构：数组编码海克斯行、去掉重复 rarity 与废旧无名条目。"""
    validate_dataset(data)
    aug_meta = {aid: dict(m) for aid, m in (data.get("augments") or {}).items() if isinstance(m, dict)}
    global_compact: dict[str, list] = {}
    for aid, row in (data.get("global_augments") or {}).items():
        c = _compact_aug_row(row)
        if c is not None:
            global_compact[str(aid)] = c

    hero_compact: dict[str, dict[str, list]] = {}
    for hid, augs in (data.get("hero_augments") or {}).items():
        if not isinstance(augs, dict):
            continue
        out_h: dict[str, list] = {}
        for aid, row in augs.items():
            said = str(aid)
            if isinstance(row, dict) and row.get("rarity") and said in aug_meta and not aug_meta[said].get("rarity"):
                aug_meta[said]["rarity"] = row["rarity"]
            c = _compact_aug_row(row)
            if c is not None:
                out_h[said] = c
        if out_h:
            hero_compact[str(hid)] = out_h

    out = {
        "schema_version": COMPACT_SCHEMA_VERSION,
        "compact": True,
        "source": data.get("source", "opgg"),
        "patch": data.get("patch") or "",
        "fetched_at": data.get("fetched_at") or "",
        "fetched_ts": int(data.get("fetched_ts") or 0),
        "heroes": data.get("heroes") or {},
        "augments": aug_meta,
        "global_augments": global_compact,
        "hero_augments": hero_compact,
        "hero_builds": data.get("hero_builds") or {},
    }
    if data.get("extras"):
        ex = dict(data["extras"])
        ex_items = ex.get("items")
        if isinstance(ex_items, dict) and ex_items:
            used_items: set[str] = set()
            for b in (data.get("hero_builds") or {}).values():
                if not isinstance(b, dict):
                    continue
                for row in b.get("core") or ():
                    used_items.update(str(x) for x in row)
                for row in b.get("start") or ():
                    used_items.update(str(x) for x in row)
                used_items.update(str(x) for x in (b.get("boots") or ()))
            for rows in (ex.get("hero_items") or {}).values():
                for row in rows or ():
                    if isinstance(row, dict) and row.get("item") is not None:
                        used_items.add(str(row["item"]))
            for rows in (ex.get("hero_guides") or {}).values():
                for g in rows or ():
                    if isinstance(g, dict):
                        used_items.update(str(x) for x in (g.get("items") or ()))
            if used_items:
                ex["items"] = {str(k): v for k, v in ex_items.items() if str(k) in used_items}
        out["extras"] = ex
    return out


def expand_dataset(data: dict) -> dict:
    """将紧凑 v2 数据集还原为标准 dict 结构，保持所有下游接口完全兼容。"""
    if not isinstance(data, dict):
        return data
    if data.get("schema_version") != COMPACT_SCHEMA_VERSION and not data.get("compact"):
        return data
    aug_meta = data.get("augments") or {}
    rarity_by_id = {
        str(aid): m.get("rarity")
        for aid, m in aug_meta.items()
        if isinstance(m, dict) and m.get("rarity") not in (None, "", "unknown")
    }
    global_exp = {
        str(aid): _expand_aug_row(row)
        for aid, row in (data.get("global_augments") or {}).items()
    }
    hero_exp = {
        str(hid): {
            str(aid): _expand_aug_row(row, rarity_by_id.get(str(aid)))
            for aid, row in (augs or {}).items()
        }
        for hid, augs in (data.get("hero_augments") or {}).items()
        if isinstance(augs, dict)
    }
    out = dict(data)
    out["global_augments"] = global_exp
    out["hero_augments"] = hero_exp
    out.pop("compact", None)
    return out


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=path.parent, prefix=path.name + ".", suffix=".tmp", delete=False
        ) as stream:
            temp = Path(stream.name)
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass


def save_dataset(folder: Path, data: dict, *, write_plain: bool = False) -> dict:
    """将 OP.GG 数据集压缩保存为 opgg_data.json.gz + meta.json，返回 meta 字典。"""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    compact = compact_dataset(data)
    raw_bytes = json.dumps(compact, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    gz_bytes = gzip.compress(raw_bytes, compresslevel=6, mtime=0)
    sha = hashlib.sha256(gz_bytes).hexdigest()
    _atomic_write_bytes(folder / OPGG_DATA_GZ_FILE, gz_bytes)
    meta = {
        "schema_version": COMPACT_SCHEMA_VERSION,
        "source": "opgg",
        "file": OPGG_DATA_GZ_FILE,
        "patch": compact.get("patch") or "",
        "fetched_at": compact.get("fetched_at") or "",
        "fetched_ts": int(compact.get("fetched_ts") or 0),
        "heroes": len(compact.get("heroes") or {}),
        "sha256": sha,
        "size": len(gz_bytes),
    }
    atomic_write_text(folder / OPGG_META_FILE, json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
    if write_plain:
        atomic_write_text(folder / OPGG_DATA_FILE, json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    return meta


def read_meta(folder: Path) -> dict | None:
    """快速读取轻量 meta.json（约 200 字节），避免启动时同时解析两份完整数据集。"""
    d = _read(Path(folder) / OPGG_META_FILE)
    if not isinstance(d, dict) or d.get("source") != "opgg":
        return None
    if not d.get("patch") and not d.get("fetched_ts"):
        return None
    return d


def _patch_tuple(patch: str | None) -> tuple[int, ...]:
    parts = [p for p in str(patch or "").split(".") if p.isdigit()]
    return tuple(int(p) for p in parts[:3])


def _dataset_sort_key(data: dict) -> tuple:
    return (_patch_tuple(data.get("patch")), int(data.get("fetched_ts") or 0), str(data.get("fetched_at") or ""))


def _load_valid(path: Path) -> dict | None:
    path = Path(path)
    if not path.is_file():
        return None
    try:
        if path.name.endswith(".gz"):
            raw = gzip.decompress(path.read_bytes()).decode("utf-8")
            d = json.loads(raw)
        else:
            d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, gzip.BadGzipFile) as e:
        log.warning("OP.GG 数据 %s 读取失败：%s", path, e)
        return None
    if not isinstance(d, dict):
        return None
    try:
        validate_dataset(d)
        return expand_dataset(d)
    except ValueError as e:
        log.warning("OP.GG 数据 %s 校验失败：%s", path, e)
        return None


def load_dataset(folder_or_file: Path) -> dict | None:
    """从目录（优先 .json.gz，兼容旧版 .json）或指定文件加载并校验 OP.GG 数据集。"""
    p = Path(folder_or_file)
    if p.is_file():
        return _load_valid(p)
    if p.is_dir():
        for name in (OPGG_DATA_GZ_FILE, OPGG_DATA_FILE):
            ds = _load_valid(p / name)
            if ds is not None:
                return ds
    return None


def fetch_prebuilt_dataset(
    base_url: str = PREBUILT_BASE,
    *,
    local_key: tuple | None = None,
    timeout: float = 15,
    retries: int = 2,
    progress=None,
    cancel=None,
) -> tuple[dict | None, str]:
    """优先从 GitHub 预构建产物拉取压缩版 OP.GG 数据包（仅 1~2 次轻量请求，~300KB）。

    返回 (dataset, "updated") 或 (None, "up_to_date")；网络不通、无 meta 或校验失败抛 http.FetchError。
    """
    base = base_url.rstrip("/")
    meta_url = f"{base}/{OPGG_META_FILE}"
    with _make_session() as session:
        session.headers["Accept"] = "application/json,*/*;q=0.8"
        meta = None
        last_err: Exception | None = None
        for attempt in range(max(1, retries + 1)):
            try:
                mr = session.get(meta_url, timeout=min(timeout, 10))
                if mr.status_code != 200:
                    raise http.FetchError(f"预构建元信息 HTTP {mr.status_code}")
                meta = mr.json()
                break
            except (requests.RequestException, ValueError) as e:
                last_err = e
                if isinstance(e, http.FetchError) or attempt >= retries:
                    break
                time.sleep(0.3 * (attempt + 1))
        if meta is None:
            raise http.FetchError(f"预构建元信息读取失败：{last_err}") from last_err

        if not isinstance(meta, dict) or meta.get("source") != "opgg":
            raise http.FetchError("预构建元信息格式不对")
        if local_key is not None and _dataset_sort_key(meta) <= local_key:
            return None, "up_to_date"
        if cancel and cancel():
            return None, "cancelled"

        data_file = str(meta.get("file") or OPGG_DATA_GZ_FILE).lstrip("/")
        if "/" in data_file or "\\" in data_file or not data_file.endswith((".json.gz", ".json")):
            raise http.FetchError("预构建文件名不合法")
        data_url = f"{base}/{data_file}"
        expected_sha = str(meta.get("sha256") or "").lower()
        total = int(meta.get("size") or 0)
        blob: bytes | None = None
        last_err = None
        for attempt in range(max(1, retries + 1)):
            done = 0
            chunks: list[bytes] = []
            try:
                with session.get(data_url, timeout=timeout, stream=True) as dr:
                    if dr.status_code != 200:
                        raise http.FetchError(f"预构建数据包 HTTP {dr.status_code}")
                    total = int(dr.headers.get("Content-Length") or total or 0)
                    if progress:
                        progress(0, max(1, total))
                    for chunk in dr.iter_content(64 * 1024):
                        if cancel and cancel():
                            return None, "cancelled"
                        if not chunk:
                            continue
                        chunks.append(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done, max(done, total, 1))
                blob = b"".join(chunks)
                break
            except requests.RequestException as e:
                last_err = e
                if attempt >= retries:
                    break
                time.sleep(0.4 * (attempt + 1))
        if blob is None:
            raise http.FetchError(f"预构建数据包下载失败：{last_err}") from last_err
    if expected_sha and hashlib.sha256(blob).hexdigest().lower() != expected_sha:
        raise http.FetchError("预构建数据包 SHA-256 校验失败")
    try:
        raw = gzip.decompress(blob).decode("utf-8") if data_file.endswith(".gz") else blob.decode("utf-8")
        data = json.loads(raw)
        validate_dataset(data)
        return expand_dataset(data), "updated"
    except (ValueError, gzip.BadGzipFile) as e:
        raise http.FetchError(f"预构建数据包解析失败：{e}") from e


def opgg_score(tier: int | None, perf: float | None, pop: float | None) -> float:
    """将 OP.GG 的 tier (0=OP..5=T5)、performance、popular 换算为单调综合分（10~99）。

    保证高梯队永远高于低梯队（tier 0 > 1 > 2 > 3 > 4 > 5），同梯队内对 perf 和 pop 做平滑单调压缩，
    避免高分海克斯（perf >= 110）被硬截断而失去排序区分度。
    """
    t = 5 if tier is None else max(0, min(5, int(tier)))
    base = (5 - t) * 15.0 + 10.0  # 0->85, 1->70, 2->55, 3->40, 4->25, 5->10
    p_val = max(0.0, float(perf)) if isinstance(perf, (int, float)) else 75.0
    pop_val = max(0.0, float(pop)) if isinstance(pop, (int, float)) else 0.0
    perf_bonus = 9.0 * p_val / (p_val + 60.0)
    pop_bonus = 4.9 * pop_val / (pop_val + 4.0)
    return round(base + perf_bonus + pop_bonus, 3)


class OpggStore(DataStore):
    """以 OP.GG 海克斯大乱斗为核心数据源的本地存储与自动更新器。"""

    def __init__(
        self,
        root: Path,
        refresh_hours: float = 6.0,
        bundled: Path | None = None,
        check_updates: bool = True,
        sync_hours: float = 12.0,
        prebuilt_base: str | None = None,
    ):
        super().__init__(root, refresh_hours, managed=False)
        self.bundled = Path(bundled or BUNDLED_OPGG_DIR)
        self.opgg_dir = self.root / "opgg"
        self.check_updates = check_updates
        self.sync_every_s = sync_hours * 3600
        # 生产默认启用 GitHub 预构建压缩包加速同步；测试传入自定义 bundled 目录时默认关闭以免误连外网
        self.prebuilt_base = PREBUILT_BASE if (prebuilt_base is None and bundled is None) else (prebuilt_base or None)
        self.hold = lambda: False
        self.activation_guard = lambda: self._lock
        self.opgg_data: dict | None = None
        self.dataset_origin: str | None = None
        self.data_updated_at: float | None = None
        self.sync_error: str | None = None
        self.sync_progress: dict | None = None
        self.last_sync_status: str | None = None
        self.data_note: dict | None = None
        self.data_offer: dict | None = None
        self._last_sync = 0.0
        self._last_fail = 0.0
        self._sync_lock = threading.Lock()
        self.reload_dataset()

    def reload_dataset(self) -> bool:
        b_meta = read_meta(self.bundled)
        c_meta = read_meta(self.opgg_dir)
        chosen, origin = None, None
        # 若双方都有轻量 meta.json，仅按元信息选出较新的一份再解压，避免启动时解析两份全量 JSON
        if b_meta and c_meta:
            if _dataset_sort_key(c_meta) >= _dataset_sort_key(b_meta):
                chosen = load_dataset(self.opgg_dir)
                origin = "downloaded" if chosen else None
                if chosen is None:
                    chosen = load_dataset(self.bundled)
                    origin = "bundled" if chosen else None
            else:
                chosen = load_dataset(self.bundled)
                origin = "bundled" if chosen else None
                if chosen is None:
                    chosen = load_dataset(self.opgg_dir)
                    origin = "downloaded" if chosen else None
        else:
            bundled_d = load_dataset(self.bundled)
            cached_d = load_dataset(self.opgg_dir)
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
        opgg = self.opgg_data or {}
        bld = (opgg.get("hero_builds") or {}).get(hid) or {}
        # 仅在 OP.GG 缺少该英雄出装数据时才懒加载内置腾讯单英雄兜底表（hero_bundled.json ~830KB）
        base = {} if bld else dict(self.official_hero(hid, allow_network=False) or {})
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
            with _make_session() as s:
                html = _fetch_html(s, OPGG_BASE, timeout=timeout, retries=1)
            return _extract_patch(html) or None
        except Exception as e:
            log.debug("检查 OP.GG 版本失败：%s", e)
            return None

    def sync_data(self, force: bool = False, manual: bool = False, direct: bool = False) -> bool:
        """同步 OP.GG（及补充多流派）全英雄数据：优先拉取预构建压缩包，仅在不可用或显式 direct=True 时直连抓取。"""
        if self.hold():
            self.last_sync_status = "held"
            return False
        if not self._sync_lock.acquire(blocking=False):
            self.last_sync_status = "busy"
            return False
        try:
            now = time.time()
            if not force:
                if now - self._last_sync < self.sync_every_s:
                    self.last_sync_status = "skipped"
                    return False
                if self._last_fail and now - self._last_fail < _FAIL_RETRY_S:
                    self.last_sync_status = "skipped"
                    return False
            if not self.check_updates and not manual:
                self.last_sync_status = "skipped"
                return False

            data: dict | None = None
            local_key = _dataset_sort_key(self.opgg_data) if self.opgg_data else None
            self.sync_error = None

            # 1) 优先尝试轻量预构建压缩包（1~2 次请求，~300KB，避免每台客户端直爬 600 个网页）
            if self.prebuilt_base and not direct:
                try:
                    self.sync_progress = {"done": 0, "total": 1, "unit": "bytes"}
                    pre_data, pre_state = fetch_prebuilt_dataset(
                        self.prebuilt_base,
                        local_key=local_key,
                        progress=lambda d, t: setattr(self, "sync_progress", {"done": d, "total": t, "unit": "bytes"}),
                        cancel=self.hold,
                    )
                    if pre_state == "cancelled":
                        self.last_sync_status = "held"
                        return False
                    if pre_data is not None:
                        data = pre_data
                    elif pre_state == "up_to_date":
                        self._last_sync = time.time()
                        self._last_fail = 0.0
                        self.last_sync_status = "up_to_date"
                        return False
                except Exception as e:
                    log.info("预构建 OP.GG 数据包拉取跳过，改走直连抓取：%s", e)
                finally:
                    self.sync_progress = None

            # 2) 预构建未命中、不可达或用户显式直连刷新时，走 OP.GG 实时抓取兜底
            if data is None:
                if not force and not direct and not self._stale_opgg():
                    remote_patch = self.check_remote_patch()
                    local_patch = (self.opgg_data or {}).get("patch")
                    if not remote_patch or remote_patch == local_patch:
                        self._last_sync = time.time()
                        self._last_fail = 0.0
                        self.last_sync_status = "up_to_date"
                        return False
                self.sync_progress = {"done": 0, "total": 1, "unit": "count"}
                try:
                    data = fetch_full_dataset(
                        include_builds=True,
                        include_extras=True,
                        fallback_extras=(self.opgg_data or {}).get("extras"),
                        progress=lambda d, t: setattr(self, "sync_progress", {"done": d, "total": t, "unit": "count"}),
                        cancel=self.hold,
                    )
                except Exception as e:
                    self.sync_error = str(e)[:240]
                    self._last_fail = time.time()
                    self.last_sync_status = "error"
                    log.warning("同步 OP.GG 数据失败：%s", e)
                    return False
                finally:
                    self.sync_progress = None

            if self.hold():
                self.last_sync_status = "held"
                return False
            validate_dataset(data)
            save_dataset(self.opgg_dir, data)
            # 清理旧版未压缩缓存，避免占用多余磁盘
            legacy = self.opgg_dir / OPGG_DATA_FILE
            if legacy.is_file():
                try:
                    legacy.unlink()
                except OSError:
                    pass
            changed = self.reload_dataset()
            self._last_sync = time.time()
            self._last_fail = 0.0
            self.data_updated_at = self._last_sync
            self.data_offer = None
            self.last_sync_status = "updated"
            self.data_note = {
                "id": str(data.get("fetched_ts")),
                "text": f"OP.GG 数据已更新：{data.get('patch') or '?'} 版本（{len(data['heroes'])} 英雄）",
            }
            return bool(changed)
        finally:
            self._sync_lock.release()

    def refresh(self, force: bool = False) -> None:
        # 已有可用静态字典（static_bundled.json 或缓存）时不再高频直连腾讯/CDragon，仅在缺失或强制时兜底
        if force or not self.static or not self.static.get("heroes") or not self.static.get("augments"):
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
            sync_status=self.last_sync_status,
            data_progress=self.sync_progress,
            data_note=self.data_note,
            data_offer=self.data_offer,
        )
        return s
