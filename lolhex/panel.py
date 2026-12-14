"""单英雄资料面板：OP.GG 梯队与排名、海克斯推荐、出装、加点。主窗口和游戏内浮窗共用。"""

from __future__ import annotations

from . import cloud, recommend

MIN_SHARE = 0.1
SUMMONER_MIN_PICK = 0.03
SUMMONER_MIN_GAMES = 1000
SUMMONER_SHOW = 3


def sort_summoners(rows: list[dict]) -> list[dict]:
    if rows and all("win" not in r and "pick" not in r for r in rows):
        return rows[:SUMMONER_SHOW]
    enough = sorted((r for r in rows if r.get("pick", 0) >= SUMMONER_MIN_PICK and r.get("games", 0) >= SUMMONER_MIN_GAMES),
                    key=lambda r: -r["win"])
    return enough[:SUMMONER_SHOW] or sorted(rows, key=lambda r: -(r.get("games") or 0))[:1]


def by_win(rows: list[dict], min_games: int = 0) -> list[dict]:
    """有胜率数据时按胜率与出场筛选排序；OP.GG 列表直接保持原有序号。"""
    if rows and all(x.get("win") is None for x in rows):
        return list(rows)
    def share(x):
        return x.get("pick") or x.get("games") or 0
    top = max((share(x) for x in rows), default=0)
    keep = [x for x in rows if x.get("win") is not None and share(x) >= top * MIN_SHARE
            and (x.get("games") or min_games) >= min_games]
    return sorted(keep, key=lambda x: -x["win"])


def hero_panel(store, hero_key, k: int = 300, *, allow_network: bool = True) -> dict | None:
    hid = store.resolve_hero(hero_key)
    if not hid:
        return None
    data = store.hero(hid, allow_network=allow_network) or {}
    ag = store.win_data(hid, allow_network=allow_network) or {}
    is_opgg = hasattr(store, "opgg_hero_augments") or ag.get("source") == "opgg"
    ag_augs = ag.get("augments") or {}
    provisional = store.provisional_augments() if hasattr(store, "provisional_augments") else {}
    blend = None if is_opgg else recommend.band_blend(store, hid, ag, k)

    augs = []
    for a in data.get("augments", []):
        meta = store.augments.get(a["id"], {})
        if is_opgg:
            augs.append({
                **a,
                "name": meta.get("name", a["id"]),
                "icon": meta.get("icon"),
                "desc": meta.get("desc"),
                "source": "opgg",
            })
            continue
        x = ag_augs.get(a["id"]) or {}
        d = None
        if a["id"] in provisional:
            pass
        elif blend is not None:
            d = (blend.get(a["id"]) or {}).get("delta")
        elif x.get("win") is not None and x.get("games") and ag.get("sample_win") is not None:
            d = recommend.smoothed_delta(x["win"], x["games"], ag["sample_win"], k)
        augs.append({**a, "name": meta.get("name", a["id"]), "icon": meta.get("icon"),
                     "desc": meta.get("desc"), "win": x.get("win"), "games": x.get("games"),
                     "source": ("pbe" if a["id"] in provisional else "public") if x else None,
                     "delta": None if d is None else round(d, 2),
                     "sample": recommend.sample_level(((blend or {}).get(a["id"]) or {}).get("games_all")
                                                      or x.get("games"))})

    items = store.items

    def item(i, name=None):
        it = items.get(str(i), {})
        return {"id": str(i), "name": it.get("name") or name or str(i), "icon": it.get("icon")}

    b = data.get("builds") or {}
    if hasattr(store, "core_min_games") and cloud.feature("core_min_games"):
        least = store.core_min_games()

        def enough(rows):
            return [x for x in rows or [] if not (type(x.get("games")) is int and x["games"] < least)]
    else:
        def enough(rows):
            return rows or []
    band_core = enough(store.core_builds(hid) if hasattr(store, "core_builds") else None)
    core = band_core or enough(b.get("core"))
    population = (store.core_population(hid) if not band_core and hasattr(store, "core_population")
                  and cloud.feature("core_band_label") else None)
    if not core:
        core_band = None
    elif population:
        from .data.store import CORE_LABELS
        core_band = CORE_LABELS[population]
    else:
        core_band = store.equipment_label(bool(band_core)) if hasattr(store, "equipment_label") else None
    builds = {
        "full": [{**x, "items": [item(i) for i in x["items"]]} for x in by_win(b.get("full", []))],
        "core": [{**x, "items": [item(i) for i in x["items"]]} for x in core],
        "first": [{**x, "item": item(x["item"])} for x in by_win(b.get("first", []))],
        "shoes": [{**x, "item": item(x["item"])} for x in by_win(b.get("shoes", []))],
        "start": [{**x, "items": [item(i) for i in x["items"]]} for x in by_win(b.get("start", []))],
    }
    summoners, sum_src, item_stats = [], "", []
    if hasattr(store, "hero_spells"):
        spells = store.spells
        rows, sum_src = store.hero_spells(hid)
        summoners = [{**r, "spells": [{"id": x, "name": (spells.get(x) or {}).get("name") or x,
                                       "icon": (spells.get(x) or {}).get("icon")} for x in r["spells"]]}
                     for r in sort_summoners(rows)]
        if hasattr(store, "hero_items"):
            rows, _ = store.hero_items(hid)
            item_stats = [{**r, "item": item(r["item"])} for r in rows[:6]]
    rank = (store.ranks.get("heroes") or {}).get(hid, {})
    n_heroes = len(store.ranks.get("heroes") or {}) or None
    status = store.status()
    official = status.get("official") or {}
    return {
        "hero": store.heroes.get(hid),
        "rank": {**rank, "total": n_heroes},
        "augments": augs, "builds": builds, "core_band": core_band, "skills": data.get("skills", []), "spells": data.get("spells", {}),
        "partners": [{**p, "hero": store.heroes.get(p["hero"], {"id": p["hero"]})}
                     for p in data.get("partners", [])],
        "date": data.get("date"), "patch": store.static.get("patch"),
        "data_patch": ag.get("patch"), "data_revision": status.get("dataset_revision"),
        "official_revision": official.get("official_revision"), "official_origin": official.get("official_origin"),
        "splash": data.get("splash"),
        "win_source": ag.get("label") or "暂无 OP.GG 数据", "summoners": summoners,
        "summoner_source": sum_src if summoners else "", "summoner_source_date": str(status.get("dataset_snapshot") or "")[:10] or None,
        "item_stats": item_stats,
    }
