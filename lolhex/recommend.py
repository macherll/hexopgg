"""三选一评分：优先使用 OP.GG 海克斯大乱斗梯队与表现数据，并兼容原有统计数据集格式。

OP.GG 口径：
1. 梯队（tier）：0=OP、1=T1、2=T2、3=T3、4=T4、5=T5，是排序与首选/可考虑刷新的主依据；
2. 表现分（perf）与选取率（pop）：同梯队内按综合表现分 + 选取率排序，并在卡片标签展示；
3. 未识别英雄时：自动退回 OP.GG 全英雄海克斯总榜（basis="opgg_global"）。
"""

from __future__ import annotations

from .data.opgg import TIER_LABELS as _TIER_LABELS, opgg_score as _opgg_score
from .data.tencent import RARITY_CN

TIER_PP = {"S": 1.5, "A": 0.5, "B": -0.5, "C": -1.5, "D": -2.5}
REROLL_BELOW = -0.5
REROLL_GAP = 2.0
RELIABLE_GAMES = 1000
TOO_FEW_RATIO = 0.1
NODATA_NOTE = "完成任务即被替换，无可靠数据"
NEW_NOTE = "新海克斯，OP.GG 暂无数据"
PBE_NOTE = "测试服数据，样本少"
# 五杀乐队（海斗 4.0）：三选一里的「重型 / 力量 / 鞭挞」三张卡分别强化 Q / W / E，「厄运」强化 R。
PENTAKILL = {"3170": "Q", "3171": "W", "3172": "E", "3173": "R"}
HIDDEN_AUGMENTS = {"3176"}
WEAPON_OF_DESTINY = "3081"
PBE_DISPLAY_MIN_GAMES = 30

def _opgg_tier_label(tier) -> str:
    return _TIER_LABELS.get(tier, "")


def _hero_combo_hints(store, hero_id: str | None) -> dict[str, dict]:
    """根据 aramgg 高胜率三海克斯组合，为单张海克斯卡预索引最佳高胜率组合提示。"""
    if not hero_id or not hasattr(store, "hero_combos"):
        return {}
    combos = store.hero_combos(hero_id) or []
    if not combos:
        return {}
    all_augs = store.augments
    hints: dict[str, dict] = {}
    for c in combos:
        win = c.get("win")
        games = int(c.get("games") or 0)
        aids = [str(x) for x in (c.get("augments") or []) if x is not None]
        if len(aids) < 2 or not isinstance(win, (int, float)) or win < 0.52 or games < 30:
            continue
        for aid in aids:
            prev = hints.get(aid)
            if prev is not None and (prev["win"], prev["games"]) >= (win, games):
                continue
            partners = []
            for other in aids:
                if other == aid:
                    continue
                name = (all_augs.get(other) or {}).get("name")
                if name:
                    partners.append(name)
            if partners:
                hints[aid] = {"win": round(float(win), 4), "games": games, "partners": partners[:2]}
    return hints


def win_text(row: dict) -> str:
    """卡片第二行副信息：OP.GG 模式展示「表现分 · 选取率」，兼容旧统计模式胜率。"""
    basis = str(row.get("basis") or "")
    if basis.startswith("opgg"):
        parts = []
        if row.get("perf") is not None:
            parts.append(f"表现 {row['perf']:.1f}")
        if row.get("pop") is not None:
            parts.append(f"选取 {row['pop']:.1f}%")
        return " · ".join(parts)
    if row.get("display_win_scope") == "global":
        return f"全英雄胜率{row['display_win'] * 100:.1f}% · 本英雄{row.get('games') or 0}局"
    if row.get("basis") == "pbe" and (row.get("games") or 0) < PBE_DISPLAY_MIN_GAMES:
        return f"全英雄胜率{row['pbe_win'] * 100:.1f}% · 本英雄{row.get('games') or 0}局"
    if not row.get("games") and row.get("win_all") is not None:
        return f"全体胜率{row['win_all'] * 100:.1f}%"
    return f"胜率{row['win'] * 100:.1f}%" if row.get("win") is not None else ""


def display_name(aid: str, name: str) -> str:
    """「重型」→「重型（强化 Q）」；其他海克斯原样。"""
    return f"{name}（强化 {PENTAKILL[aid]}）" if aid in PENTAKILL and name else name


def pentakill_rates(store, hero_id: str | None) -> dict | None:
    """五杀乐队 Q / W / E / R 在本英雄或全英雄下的数据。"""
    if hasattr(store, "opgg_hero_augments"):
        augs = store.opgg_hero_augments(hero_id) if hero_id else store.opgg_global_augments()
        rows = []
        for aid, key in PENTAKILL.items():
            a = augs.get(aid)
            if not a:
                continue
            rows.append({
                "augment_id": aid,
                "key": key,
                "name": (store.augments.get(aid) or {}).get("name") or key,
                "tier": _opgg_tier_label(a.get("tier")),
                "perf": a.get("perf"),
                "pop": a.get("pop"),
            })
        return {"hero": bool(hero_id), "pbe": False, "source": "opgg", "rows": rows} if rows else None

    if hero_id:
        get_all = getattr(store, "win_data_all", None)
        ag = (get_all(hero_id) if get_all else None) or store.win_data(hero_id) or {}
        augs = ag.get("augments") or {}
    else:
        augs = store.ranks.get("augments") or {}
    provisional = store.provisional_augments() if hasattr(store, "provisional_augments") else {}
    rows = []
    for aid, key in PENTAKILL.items():
        a = augs.get(aid) or {}
        if a.get("games") and a.get("win") is not None:
            rows.append({"augment_id": aid, "key": key, "name": (store.augments.get(aid) or {}).get("name") or key,
                         "games": a["games"], "win": a["win"]})
    if not rows:
        return None
    return {"hero": bool(hero_id), "pbe": any(r["augment_id"] in provisional for r in rows), "rows": rows}


def pentakill_text(pk: dict | None) -> str:
    if not pk:
        return ""
    if pk.get("source") == "opgg":
        parts = [f"{r['key']} {r.get('tier') or '?'}({r['pop']:.1f}%)" for r in pk["rows"] if r.get("pop") is not None]
        if not parts:
            return ""
        who = "本英雄" if pk["hero"] else "全英雄"
        return f"五杀乐队（{who}·OP.GG）：" + "　".join(parts)
    parts = [f"{r['key']} {r['win'] * 100:.1f}%（{r['games']} 局）" for r in pk["rows"]]
    who = "本英雄" if pk["hero"] else "全英雄"
    return f"五杀乐队（{who}{'，测试服数据' if pk['pbe'] else ''}）：" + "　".join(parts)


def sample_level(games: int | None) -> str:
    if not games:
        return "none"
    if games < 250:
        return "low"
    if games < 1000:
        return "medium"
    return "high"


SAMPLE_CN = {"none": "无样本", "low": "样本少，仅参考", "medium": "样本中等", "high": "样本充足"}


def smoothed_delta(win: float | None, games: int | None, base: float | None, k: int) -> float | None:
    if win is None or base is None or not games:
        return None
    s = (win * games + base * k) / (games + k)
    return (s - base) * 100


def win_ranks(augments: dict, static: dict) -> dict:
    groups = {}
    for aid, stats in augments.items():
        win = stats.get("win")
        rarity = (static.get(aid) or {}).get("rarity")
        if rarity and type(win) in (int, float) and 0 <= win <= 1 and stats.get("games", 0) > 0:
            groups.setdefault(rarity, []).append((aid, win))
    ranks = {}
    for rows in groups.values():
        rows.sort(key=lambda row: (-row[1], row[0]))
        previous = None
        rank = 0
        for position, (aid, win) in enumerate(rows, 1):
            if previous is None or win != previous:
                rank = position
            ranks[aid] = {"rank": rank, "rank_total": len(rows), "rank_basis": "hero_rarity_win_rate"}
            previous = win
    return ranks


def opgg_rarity_ranks(augments: dict, static: dict) -> dict:
    """按 OP.GG 同稀有度排名（仅统计有效条目，按 tier → order → 表现分排序）。"""
    groups: dict[str, list[tuple]] = {}
    for aid, st in augments.items():
        if not st.get("named", True):
            continue
        rarity = st.get("rarity") or (static.get(aid) or {}).get("rarity")
        if not rarity or rarity == "unknown":
            continue
        t = st.get("tier") if st.get("tier") is not None else 9
        order = st.get("order", 9999)
        perf = st.get("perf") or 0.0
        groups.setdefault(rarity, []).append((aid, t, order, -perf))
    ranks = {}
    for rows in groups.values():
        rows.sort(key=lambda row: (row[1], row[2], row[3], row[0]))
        total = len(rows)
        for pos, (aid, *_) in enumerate(rows, 1):
            ranks[aid] = {"rank": pos, "rank_total": total, "rank_basis": "opgg_rarity"}
    return ranks


def band_blend(store, hero_id: str | None, ag: dict | None, k: int) -> dict | None:
    if not hero_id or not ag or not ag.get("band") or ag.get("sample_win") is None or not hasattr(store, "win_data_all"):
        return None
    allw = store.win_data_all(hero_id)
    K = store.band_shrink()
    if not allw or not K or allw.get("sample_win") is None:
        return None
    band_augs = ag.get("augments") or {}
    out = {}
    for aid, x in (allw.get("augments") or {}).items():
        d_all = smoothed_delta(x.get("win"), x.get("games"), allw["sample_win"], k)
        if d_all is None:
            continue
        b = band_augs.get(aid) or {}
        nb = b.get("games") or 0
        if nb and b.get("win") is not None:
            w = nb / (nb + K)
            d = w * (b["win"] - ag["sample_win"]) * 100 + (1 - w) * d_all
        else:
            w, d = 0.0, d_all
        out[aid] = {"delta": d, "weight": w, "games": nb or None, "win": b.get("win") if nb else None,
                    "games_all": x["games"], "win_all": x["win"]}
    return out


def _provisional(r: dict, p: dict, mine: dict | None, base: float | None, k: int) -> dict:
    n_all, w_all = p["games"], p["win_rate"]
    lift = (w_all - 0.5) * n_all / (n_all + k)
    ref = 0.5 if base is None else base
    prior = ref + lift
    n = (mine or {}).get("games") or 0
    win = (mine or {}).get("win")
    smoothed = (win * n + prior * k) / (n + k) if n and win is not None else prior
    d = (smoothed - ref) * 100
    r.update(score=round(d, 2), basis="pbe", source="pbe", sample="low", games=n or None, win=win,
             pbe_games=n_all, pbe_win=w_all)
    r["reasons"].append(f"测试服：全英雄 {n_all} 人次胜率 {w_all * 100:.1f}%"
                        + (f"，本英雄 {n} 局 {win * 100:.1f}%" if n and win is not None else "，本英雄没有局")
                        + f"，较英雄基准 {d:+.1f}pp（{PBE_NOTE}）")
    return r


def _cards(slots) -> str:
    return "四张" if len(slots) == 4 else "三张"


def _evaluate_opgg(store, hero_id: str | None, slots: list[str | None]) -> dict:
    hero_augs = store.opgg_hero_augments(hero_id) if hero_id else {}
    global_augs = store.opgg_global_augments()
    ranks = opgg_rarity_ranks(hero_augs, store.augments) if hero_augs else {}
    combo_hints = _hero_combo_hints(store, hero_id)
    opgg_patch = (getattr(store, "opgg_data", None) or {}).get("patch")

    results = []
    for idx, aid in enumerate(slots):
        r: dict = {"index": idx, "augment_id": aid, "score": None, "basis": None,
                   "verdict": "unknown", "reasons": []}
        if not aid:
            r["reasons"].append("未识别")
            results.append(r)
            continue
        meta = store.augments.get(aid, {})
        if not meta.get("name"):
            from .i18n import chinese_augment_name
            meta = {**meta, "name": chinese_augment_name(aid) or aid}
        r.update(
            name=display_name(aid, meta.get("name", aid)),
            rarity=meta.get("rarity"),
            icon=meta.get("icon"),
            desc=meta.get("desc", ""),
        )
        a = hero_augs.get(aid) if hero_id else None
        g = global_augs.get(aid)
        if a is not None:
            t_num = a.get("tier")
            t_str = _opgg_tier_label(t_num)
            perf, pop = a.get("perf"), a.get("pop")
            sc = _opgg_score(t_num, perf, pop)
            rarity = a.get("rarity") or r.get("rarity")
            r.update(
                rarity=rarity,
                opgg_tier=t_num,
                tier=t_str,
                perf=perf,
                pop=pop,
                score=sc,
                basis="opgg_hero",
                source="opgg",
            )
            if aid in ranks:
                r.update(ranks[aid])
                r["reasons"].append(f"OP.GG 同稀有度第 {r['rank']}/{r['rank_total']}")
            r["reasons"].append(f"OP.GG {t_str}（表现 {perf:.1f} · 选取 {pop:.1f}%）")
            if not a.get("named", True) and (pop or 0) < 0.05:
                r["sample_warning"] = True
                r["reasons"].append("OP.GG 冷门或旧版条目，仅供参考")
        elif not hero_id and g is not None:
            t_num = g.get("tier")
            t_str = _opgg_tier_label(t_num)
            perf, pop = g.get("perf"), g.get("pop")
            r.update(
                opgg_tier=t_num,
                tier=t_str,
                perf=perf,
                pop=pop,
                score=_opgg_score(t_num, perf, pop),
                basis="opgg_global",
                source="opgg",
            )
            r["reasons"].append(f"OP.GG 全英雄 {t_str}（表现 {perf:.1f} · 选取 {pop:.1f}%）")
        elif hero_id and g is not None:
            t_num = g.get("tier")
            t_str = _opgg_tier_label(t_num)
            perf, pop = g.get("perf"), g.get("pop")
            r.update(
                opgg_tier=t_num,
                tier=t_str,
                perf=perf,
                pop=pop,
                score=_opgg_score(t_num, perf, pop),
                basis="opgg_global_fallback",
                source="opgg",
                sample_warning=True,
            )
            r["reasons"].append(f"该英雄暂无 OP.GG 数据，参考全英雄 {t_str}（表现 {perf:.1f}）")
        else:
            r.update(verdict="nodata", basis="new")
            r["reasons"].append(NEW_NOTE)
        if aid in combo_hints:
            ch = combo_hints[aid]
            r["combo_hint"] = ch
            r["reasons"].append(f"高胜率组合 {ch['win'] * 100:.1f}%（搭 {'+'.join(ch['partners'])}）")
        results.append(r)

    scored = [r for r in results if r["score"] is not None]
    best = max(scored, key=lambda r: r["score"]) if scored else None
    if best is not None:
        bt = best.get("opgg_tier") if best.get("opgg_tier") is not None else 5
        for r in scored:
            t = r.get("opgg_tier") if r.get("opgg_tier") is not None else 5
            if r is best:
                r["verdict"] = "best"
            elif t <= 2 and (t - bt) <= 1:
                r["verdict"] = "ok"
            else:
                r["verdict"] = "reroll"

    all_weak = bool(
        best is not None
        and len(scored) == len(slots)
        and all((r.get("opgg_tier") if r.get("opgg_tier") is not None else 5) >= 3 for r in scored)
    )
    if all_weak and best is not None:
        best["weak_best"] = True

    if best is None:
        advice = "OP.GG 暂无这几张卡的数据，请自行判断"
    elif all_weak:
        advice = f"{_cards(slots)}均非高梯队（T3 及以下），可考虑刷新；非要选就拿「{best.get('name')}」"
    else:
        t_str = best.get("tier") or ""
        advice = f"首选「{best.get('name')}」（OP.GG {t_str}）"
    if not hero_id and best is not None:
        advice += "（未识别英雄，按 OP.GG 全英雄）"

    pentakill = pentakill_rates(store, hero_id) if any(a in PENTAKILL for a in slots if a) else None
    return {
        "hero_id": hero_id,
        "base_win": None,
        "slots": results,
        "pentakill": pentakill,
        "best_index": best["index"] if best else None,
        "advice": advice,
        "sources": {
            "win_source": store.label() if hasattr(store, "label") else "OP.GG",
            "data_patch": opgg_patch,
            "patch": store.static.get("patch") or opgg_patch,
        },
    }


def evaluate(store, hero_id: str | None, slots: list[str | None], k: int = 300) -> dict:
    if hasattr(store, "opgg_hero_augments"):
        return _evaluate_opgg(store, hero_id, slots)

    hero = store.hero(hero_id, allow_network=False) if hero_id else None
    ag = store.win_data(hero_id, allow_network=False) if hero_id else None
    label = (ag or {}).get("label") or "统计数据"
    ag_augs = (ag or {}).get("augments") or {}
    excluded = store.excluded_augments()
    provisional = store.provisional_augments() if hasattr(store, "provisional_augments") else {}
    blend = band_blend(store, hero_id, ag, k)
    rank_src = ({aid: {"win": max(0.0, min(1.0, ag["sample_win"] + v["delta"] / 100)),
                       "games": v["games_all"]} for aid, v in blend.items()}
                if blend is not None else ag_augs)
    ranks_by_win = win_ranks({aid: s for aid, s in rank_src.items() if aid not in provisional and aid not in excluded},
                             store.augments)
    base = (ag or {}).get("sample_win")
    if base is None and hero_id:
        base = ((store.ranks.get("heroes") or {}).get(str(hero_id)) or {}).get("win")
    official = {a["id"]: a for a in (hero or {}).get("augments", [])}
    rarity_total: dict[str, int] = {}
    for a in official.values():
        if a.get("tier") and a.get("rarity"):
            rarity_total[a["rarity"]] = rarity_total.get(a["rarity"], 0) + 1
    global_augs = store.ranks.get("augments") or {}
    total_games = sum(g.get("games") or 0 for g in global_augs.values())
    global_mean = (sum(g["win"] * g["games"] for g in global_augs.values() if g.get("games")) / total_games
                   if total_games else None)

    results = []
    for idx, aid in enumerate(slots):
        r: dict = {"index": idx, "augment_id": aid, "score": None, "basis": None,
                   "verdict": "unknown", "reasons": []}
        if not aid:
            r["reasons"].append("未识别")
            results.append(r)
            continue
        meta = store.augments.get(aid, {})
        if not meta.get("name"):
            from .i18n import chinese_augment_name
            meta = {**meta, "name": chinese_augment_name(aid) or aid}
        r.update(name=display_name(aid, meta.get("name", aid)), rarity=meta.get("rarity"), icon=meta.get("icon"),
                 desc=meta.get("desc", ""))
        if aid == WEAPON_OF_DESTINY and hero_id and hasattr(store, "augment_items"):
            hint = store.augment_items(hero_id, aid)
            if hint:
                r["item_hint"] = hint
        if aid in excluded:
            r.update(verdict="nodata", basis="excluded")
            r["reasons"].append(NODATA_NOTE)
            results.append(r)
            continue
        if aid in provisional:
            results.append(_provisional(r, provisional[aid], ag_augs.get(aid), base, k))
            continue
        t = official.get(aid)
        if t:
            r.update(tier=t.get("tier"), pick=t.get("pick"))
        if aid in ranks_by_win:
            r.update(ranks_by_win[aid])
            r["reasons"].append(f"本英雄{RARITY_CN.get(r.get('rarity'), '')}胜率第{r['rank']}/{r['rank_total']}")
        elif t and t.get("rank") and t.get("tier"):
            rarity = t.get("rarity") or meta.get("rarity")
            r.update(rank=t["rank"], rank_total=rarity_total.get(rarity))
            r["reasons"].append(f"官方{RARITY_CN.get(rarity, '')}第{t['rank']}/{rarity_total.get(rarity, '?')}"
                                f"（{t['tier']}级）")

        a = ag_augs.get(aid)
        bl = (blend or {}).get(aid)
        if bl and base is not None:
            d = bl["delta"]
            r.update(win=bl["win"], games=bl["games"], games_all=bl["games_all"], win_all=bl["win_all"],
                     sample=sample_level(bl["games_all"]), source="public", band_weight=round(bl["weight"], 3))
            band_part = (f"{label} {bl['games']}局胜率 {bl['win'] * 100:.1f}%" if bl["games"] else f"{label}没有局")
            r["reasons"].append(f"{band_part}；全体 {bl['games_all']}局胜率 {bl['win_all'] * 100:.1f}%；"
                                f"按局数综合较英雄基准 {d:+.1f}pp")
            r["score"] = round(d, 2)
            r["basis"] = "hero_win"
        elif a and a.get("win") is not None and a.get("games") and base is not None:
            d = smoothed_delta(a["win"], a["games"], base, k)
            r.update(win=a["win"], games=a["games"], sample=sample_level(a["games"]), source="public")
            r["reasons"].append(f"本英雄胜率 {a['win'] * 100:.1f}%（{a['games']}局，{SAMPLE_CN[r['sample']]}，"
                                f"{label}），平滑后较英雄基准 {d:+.1f}pp")
            r["score"] = round(d, 2)
            r["basis"] = "hero_win"
        if r["score"] is None and not hero_id:
            g = global_augs.get(aid)
            if g and g.get("win") is not None and global_mean is not None:
                d = (g["win"] - global_mean) * 100
                r.update(win=g["win"], games=g.get("games"), score=round(d, 2), basis="global_win")
                r["reasons"].append(f"全英雄胜率 {g['win'] * 100:.1f}%，较平均 {d:+.1f}pp")
        if r["score"] is None and r.get("tier") in TIER_PP:
            r["score"] = TIER_PP[r["tier"]]
            r["basis"] = "tier_only"
            r["reasons"].append("没有胜率数据，按官方层级估计，可信度低")
        if r["score"] is None and (meta.get("new") or (global_augs and aid not in global_augs)):
            r.update(verdict="nodata", basis="new")
            r["reasons"].append(NEW_NOTE)
            results.append(r)
            continue
        if r["score"] is None:
            if hero_id and (official or ag):
                r["score"] = -3.0
                r["basis"] = "rare"
                r["reasons"].append("该英雄几乎不选，数据不足")
            else:
                r["reasons"].append("暂无可靠数据")
        results.append(r)

    for r in results:
        aid = r.get("augment_id")
        g = global_augs.get(aid) or {}
        if ((store.augments.get(aid) or {}).get("new") and r.get("basis") == "hero_win"
                and (r.get("games") or 0) < PBE_DISPLAY_MIN_GAMES and g.get("games")
                and g.get("win") is not None):
            r.update(display_win_scope="global", display_win=g["win"])
    scored = [r for r in results if r["score"] is not None]
    hero_games = [r.get("games_all") or r.get("games") or 0 for r in scored if r.get("basis") == "hero_win"]
    most = max(hero_games, default=0)
    for r in scored:
        if r.get("basis") != "hero_win":
            continue
        g = r.get("games_all") or r.get("games") or 0
        if g < RELIABLE_GAMES:
            r["sample_warning"] = True
        if most >= RELIABLE_GAMES and g < most * TOO_FEW_RATIO:
            r["thin"] = "too_few"
            r["reasons"].append(f"只有 {g} 局，比同屏其他海克斯少一个数量级以上，胜率不可信")
        elif most >= RELIABLE_GAMES and g < RELIABLE_GAMES:
            r["thin"] = "few"
            r["reasons"].append("同屏有样本充足的海克斯，不作首选")
        if g < RELIABLE_GAMES and r.get("thin") != "too_few":
            r["reasons"].append(f"只有 {g} 局，样本偏少，胜率偶然性大，仅供参考")

    pool = [r for r in scored if not r.get("thin")] or scored
    best = max(pool, key=lambda r: r["score"]) if pool else None
    passed = [r for r in scored if r is not best and r.get("thin") and best is not None and r["score"] > best["score"]]
    for r in scored:
        if r is best:
            r["verdict"] = "best"
        elif r.get("thin") == "too_few":
            r["verdict"] = "reroll"
        elif r["score"] < REROLL_BELOW or r["score"] <= best["score"] - REROLL_GAP:
            r["verdict"] = "reroll"
        else:
            r["verdict"] = "ok"

    if best is None:
        advice = "暂无可靠数据，请自行判断"
    elif len(slots) in (3, 4) and len(scored) == len(slots) and all(r.get("sample_warning") for r in scored):
        advice = f"{_cards(slots)}样本都偏少，「{best.get('name')}」相对好一点，仅供参考"
    elif best.get("sample_warning"):
        advice = f"「{best.get('name')}」样本偏少，相对好一点，仅供参考"
    elif len(scored) == len(slots) and all(r["score"] < REROLL_BELOW for r in scored):
        advice = f"{_cards(slots)}都不理想，可考虑刷新；非要选就拿「{best.get('name')}」"
    else:
        advice = f"首选「{best.get('name')}」"
        if passed:
            advice += "；" + "、".join(f"「{r.get('name')}」胜率虽高但" +
                                      {"too_few": "样本太少，不可信"}.get(r["thin"], "样本偏少") for r in passed)
    if best is not None and best.get("basis") == "pbe":
        advice += "（测试服数据）"
    if best is not None and best.get("basis") == "tier_only":
        advice += "（没有胜率数据，按官方层级）"
    if not hero_id:
        advice += "（未识别英雄，按全英雄数据）"

    pentakill = pentakill_rates(store, hero_id) if any(a in PENTAKILL for a in slots if a) else None
    return {
        "hero_id": hero_id,
        "base_win": base,
        "slots": results,
        "pentakill": pentakill,
        "best_index": best["index"] if best else None,
        "advice": advice,
        "sources": {"tencent_date": (hero or {}).get("date"), "win_source": label,
                    "data_patch": (ag or {}).get("patch"), "patch": store.static.get("patch")},
    }
