"""出装、召唤师技能的富文本（主窗口和浮窗共用）：装备和召唤师技能都只放图标。
图标还没下载好时先显示名字，下载完 IconCache.version 变化后界面重新渲染。"""

from __future__ import annotations
from html import escape

GRAY = "#8b93a7"


def _pct(x) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def _img(path: str, size: int) -> str:
    return f'<img src="{path}" width="{size}" height="{size}" align="middle">'


def item(icons, it: dict, size: int) -> str:
    """装备：只放图标（还没下载好时临时用名字）。"""
    p = icons.local("item", it.get("id"), it.get("icon")) if icons else None
    return _img(p, size) if p else (it.get("name") or it.get("id") or "")


def spell_pair(icons, row: dict, size: int) -> str:
    """召唤师技能组合：只放图标（没下载好时临时用名字）。"""
    out = []
    for s in row.get("spells") or []:
        p = icons.local("spell", s.get("id"), s.get("icon")) if icons and s.get("id") else None
        out.append(_img(p, size) if p else s.get("name", ""))
    return "&nbsp;".join(out)


def skills_line(d: dict, show_win: bool) -> str | None:
    """加点只写主副：「主 Q · 副 E」（不列逐级加点）。"""
    sk = d.get("skills") or []
    mx = [k for k in (sk[0].get("max") or []) if k in "QWE"] if sk else []
    if not mx:
        return None
    s = "<b>加点</b>　主 " + mx[0] + (" · 副 " + mx[1] if len(mx) > 1 else "")
    if show_win and sk[0].get("win") is not None:
        s += f" <span style='color:{GRAY}'>{_pct(sk[0]['win'])}</span>"
    return s


def lines(d: dict, icons, show_win: bool, size: int = 24, compact: bool = False) -> list[str]:
    """出装相关的几行：召唤师技能（有数据时）、核心三件（最多 3 套）、鞋子、出门装。compact=浮窗（图标小一号、行更紧凑）。"""
    b = d.get("builds") or {}
    wr = (lambda x: f" <span style='color:{GRAY}'>{_pct(x)}</span>") if show_win else (lambda x: "")
    out = []
    sums = d.get("summoners") or []  # panel.sort_summoners 已经筛好（出场 ≥3% 且 ≥1000 局、按胜率、最多三组）
    if sums and d.get("summoner_source"):
        out.append("<span style='color:" + GRAY + "'>召唤师技能：" + escape(d["summoner_source"])
                   + " · " + escape(str(d.get("summoner_source_date") or "日期未知")) + "</span>")
    def stat(s):
        parts = []
        if show_win and s.get("win") is not None:
            parts.append(f"胜率 {_pct(s['win'])}")
        if s.get("pick") is not None:
            parts.append(f"出场 {_pct(s['pick'])}")
        return " · ".join(parts)
    if sums and compact:  # 浮窗：一组一行，第一行带标题，第二行对齐
        for i, s in enumerate(sums):
            head = "<b>召唤师技能</b>　" if i == 0 else "<span style='color:transparent'><b>召唤师技能</b></span>　"
            st_txt = stat(s)
            out.append(head + spell_pair(icons, s, size) + (f" <span style='color:{GRAY}'>{st_txt}</span>" if st_txt else ""))
    elif sums:
        out.append("<b>召唤师技能</b>")
        for s in sums:
            st_txt = stat(s)
            out.append(f"　{spell_pair(icons, s, size)}" + (f" <span style='color:{GRAY}'>{st_txt}</span>" if st_txt else ""))

    its = (d.get("item_stats") or [])[: 6 if compact else 10]
    if its:  # 高胜率单件装备（覆盖 AD/AP 等多流派高胜率核心装）
        hi_col = "#5fd38d" if compact else "#2e9d5b"

        def item_wr(x):
            w = x.get("win")
            if not show_win or w is None:
                return ""
            col = hi_col if w >= 0.52 else GRAY
            return f" <span style='color:{col}'>{_pct(w)}</span>"

        label_txt = "高胜率散件" if d.get("item_source") == "aramgg" else "常出装备"
        if compact:
            out.append(f"<b>{label_txt}</b>　" + "　".join(item(icons, x["item"], size) + item_wr(x) for x in its))
        else:
            out.append(f"<b>{label_txt}</b> <span style='color:{GRAY}'>按单件胜率排序，含多流派核心装</span>")
            out.append("　" + "　".join(item(icons, x["item"], size) + item_wr(x) for x in its[:5]))
            if len(its) > 5:
                out.append("　" + "　".join(item(icons, x["item"], size) + item_wr(x) for x in its[5:10]))

    def core(c):
        separator = " → " if c.get("ordered") is True else " + "
        rate = wr(c.get("win")) if c.get("win") is not None else ""
        return separator.join(item(icons, x, size) for x in c.get("items") or []) + rate
    cores = b.get("core") or []
    if cores:  # 标出用的是哪档（前 5% 或全体）：官方资料写明时总是标，否则只在选了分段时标
        band = d.get("core_band")
        out.append("<b>核心三件</b>" + (f" <span style='color:{GRAY}'>{escape(band)}</span>" if band else ""))
        out.extend("　" + core(c) for c in cores[:3])
    shoes = (b.get("shoes") or [])[:3]
    if shoes:
        out.append("<b>鞋子</b>　" + "　".join(item(icons, x["item"], size) + (wr(x.get("win")) if x.get("win") is not None else "") for x in shoes))
    if b.get("start"):
        s = b["start"][0]
        out.append("<b>出门装</b>　" + " + ".join(item(icons, x, size) for x in s.get("items") or []) + (wr(s.get("win")) if s.get("win") is not None else ""))
    return out


def combos_lines(d: dict, show_win: bool = True, compact: bool = False) -> list[str]:
    """高胜率三海克斯组合 TOP N（aramgg 真实对局组合统计）。"""
    combos = (d.get("augment_combos") or [])[: 2 if compact else 5]
    if not combos:
        return []
    hi_col = "#5fd38d" if compact else "#2e9d5b"
    out = ["<b>高胜率海克斯组合</b>"]
    for c in combos:
        names = " + ".join(escape(str(a.get("name") or a.get("id") or "")) for a in c.get("augments") or [])
        if not names:
            continue
        stat = ""
        if show_win and c.get("win") is not None:
            g = c.get("games")
            g_txt = f" ({g}局)" if g else ""
            stat = f" <b style='color:{hi_col}'>{_pct(c['win'])}</b><span style='color:{GRAY}'>{g_txt}</span>"
        out.append(f"　{names}{stat}")
    return out


def guides_lines(d: dict, icons, size: int = 22, compact: bool = False) -> list[str]:
    """多流派 / 特色玩法攻略卡片（如塞拉斯 AD/AP 两套玩法、黑科技六神装等）。"""
    guides = (d.get("playstyle_guides") or [])[: 2 if compact else 3]
    if not guides:
        return []
    link_col = "#62a8ff" if compact else "#2b6cb0"
    out = ["<b>多流派 / 特色玩法</b>"]
    for g in guides:
        title = escape(str(g.get("title") or ""))
        url = str(g.get("url") or "")
        summary = escape(str(g.get("summary") or ""))
        if compact and len(summary) > 64:
            summary = summary[:64] + "…"
        head = f"<a href='{escape(url)}' style='color:{link_col}'>{title}</a>" if (url and not compact) else f"<b>{title}</b>"
        out.append(f"　{head}")
        g_items = g.get("items") or []
        if g_items:
            out.append("　　" + " + ".join(item(icons, x, size) for x in g_items[:6]))
        if summary:
            out.append(f"　　<span style='color:{GRAY}'>{summary}</span>")
    return out
