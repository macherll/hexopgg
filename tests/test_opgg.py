"""OP.GG 数据解析、本地存储、推荐算法、面板出装与状态文案单元测试。"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest

from lolhex import panel, recommend
from lolhex.data import opgg
from lolhex.ui import buildview
from lolhex.ui.data_status import data_status_html


def _wrap_next_chunk(payload: str) -> str:
    escaped = json.dumps(payload, ensure_ascii=False)
    assert escaped.startswith('"') and escaped.endswith('"')
    return f'<script>self.__next_f.push([1,{escaped}])</script>'


def test_parse_modes_page_extracts_patch_heroes_and_global_augments():
    heroes_json = json.dumps([
        {"key": "yasuo", "name": "亚索", "champion_id": 157, "tier": 1, "rank": 12},
        {"key": "lux", "name": "拉克丝", "champion_id": 99, "tier": 2, "rank": 35},
    ], ensure_ascii=False)
    global_json = json.dumps({
        "data": [
            {
                "id": 201,
                "tier": 0,
                "performance": 98.45,
                "popular": 12.34,
                "rarity": 8,
                "name": "秘术冲拳",
                "key": "MysticPunch",
                "desc": "攻击命中<br/>减少技能冷却",
                "champion_ids": [157, 99],
            },
            {
                "id": 202,
                "tier": 4,
                "performance": 61.2,
                "popular": 0.01,
                "rarity": 1,
                "name": "",
                "key": "",
                "desc": "",
                "champion_ids": [],
            },
        ]
    }, ensure_ascii=False)
    html = (
        '<html><img src="https://opgg-static.akamaized.net/meta/images/lol/16.24.1/champion/Yasuo.png">'
        + _wrap_next_chunk(f'prefix{heroes_json}suffix')
        + _wrap_next_chunk(f'more{global_json}end')
        + "</html>"
    )
    parsed = opgg.parse_modes_page(html)
    assert parsed["patch"] == "16.24"
    assert parsed["heroes"]["157"] == {"id": "157", "key": "yasuo", "name": "亚索", "tier": 1, "rank": 12}
    assert parsed["heroes"]["99"]["tier"] == 2
    assert parsed["global_augments"]["201"]["tier"] == 0
    assert parsed["global_augments"]["201"]["perf"] == 98.45
    assert parsed["global_augments"]["201"]["named"] is True
    assert parsed["global_augments"]["202"]["named"] is False
    assert parsed["augment_meta"]["201"]["rarity"] == "prismatic"
    assert parsed["augment_meta"]["201"]["desc"] == "攻击命中\n减少技能冷却"


def test_parse_modes_page_raises_without_heroes():
    with pytest.raises(ValueError, match="未解析到英雄列表"):
        opgg.parse_modes_page("<html><body>empty</body></html>")


def test_parse_hero_augments_page_skips_global_table_chunk():
    global_like = json.dumps({"data": [{"id": 1, "tier": 0, "performance": 90, "popular": 5, "champion_ids": [1]}]})
    hero_like = json.dumps({
        "data": [
            {"id": 3170, "tier": 0, "performance": 101.2, "popular": 18.5, "rarity": 4, "name": "重型", "key": "Heavy"},
            {"id": 999, "tier": 3, "performance": 74.0, "popular": 2.1, "rarity": 1, "name": "", "key": ""},
        ]
    }, ensure_ascii=False)
    html = _wrap_next_chunk(global_like) + _wrap_next_chunk(hero_like)
    augs, meta = opgg.parse_hero_augments_page(html)
    assert augs["3170"] == {"tier": 0, "perf": 101.2, "pop": 18.5, "order": 1, "named": True, "rarity": "gold"}
    assert augs["999"]["named"] is False
    assert meta["3170"]["name"] == "重型"
    assert "999" not in meta


def test_parse_hero_build_page_extracts_spells_skills_and_items():
    spells_chunk = '["SummonerSpells Table",{"metaId":4,"metaType":"spell"},{"metaId":32,"metaType":"spell"}]'
    skills_chunk = (
        '["SkillOrder Table",'
        '{"metaType":"skill","metaId":"YasuoQ","extraData":"Q"},'
        '{"metaType":"skill","metaId":"YasuoE","extraData":"E"},'
        '{"metaType":"skill","metaId":"YasuoR","extraData":"R"},'
        '{"metaType":"skill","metaId":"YasuoW","extraData":"W"}]'
    )
    items_chunk = (
        '"starter_items_0":{"metaType":"item","metaId":3112},'
        '"boots_0":{"metaType":"item","metaId":3006},'
        '"core_items_0":{"a":{"metaType":"item","metaId":3031},"b":{"metaType":"item","metaId":3046},"c":{"metaType":"item","metaId":6673}}'
    )
    html = _wrap_next_chunk(spells_chunk) + _wrap_next_chunk(skills_chunk) + _wrap_next_chunk(items_chunk)
    b = opgg.parse_hero_build_page(html)
    assert b["spells"] == [["4", "32"]]
    assert b["skills"] == ["Q", "E", "W"]
    assert b["start"] == [["3112"]]
    assert b["boots"] == ["3006"]
    assert b["core"] == [["3031", "3046", "6673"]]


def test_opgg_score_preserves_tier_hierarchy():
    tiers = [opgg.opgg_score(t, 75.0, 2.0) for t in range(6)]
    assert tiers == sorted(tiers, reverse=True)
    # Even worst OP score beats best T1 score
    assert opgg.opgg_score(0, 0.0, 0.0) > opgg.opgg_score(1, 200.0, 100.0)
    assert opgg.opgg_score(1, 95.0, 5.0) > opgg.opgg_score(1, 70.0, 5.0)


def _sample_opgg_dataset(patch: str = "16.24", fetched_ts: int = 1765600000) -> dict:
    heroes = {
        "157": {"id": "157", "key": "yasuo", "name": "亚索", "tier": 1, "rank": 15},
        "99": {"id": "99", "key": "lux", "name": "拉克丝", "tier": 2, "rank": 40},
    }
    hero_augs = {
        "157": {
            "301": {"tier": 0, "perf": 103.5, "pop": 11.2, "order": 1, "named": True, "rarity": "prismatic"},
            "305": {"tier": 1, "perf": 91.0, "pop": 7.6, "order": 2, "named": True, "rarity": "gold"},
            "302": {"tier": 2, "perf": 80.1, "pop": 4.5, "order": 3, "named": True, "rarity": "gold"},
            "303": {"tier": 4, "perf": 55.0, "pop": 0.8, "order": 4, "named": True, "rarity": "silver"},
            "3170": {"tier": 0, "perf": 99.5, "pop": 8.0, "order": 5, "named": True, "rarity": "gold"},
            "3171": {"tier": 4, "perf": 61.0, "pop": 1.4, "order": 6, "named": True, "rarity": "gold"},
        }
    }
    for i in range(1001, 1051):
        hid = str(i)
        heroes[hid] = {"id": hid, "key": f"hero{i}", "name": f"英雄{i}", "tier": 3, "rank": i - 950}
        hero_augs[hid] = {"301": {"tier": 2, "perf": 80.0, "pop": 4.0, "order": 1, "named": True, "rarity": "prismatic"}}
    return {
        "schema_version": opgg.SCHEMA_VERSION,
        "source": "opgg",
        "patch": patch,
        "fetched_at": "2026-12-13T12:00:00+08:00",
        "fetched_ts": fetched_ts,
        "heroes": heroes,
        "global_augments": {
            "301": {"tier": 0, "perf": 99.0, "pop": 9.5, "order": 1, "named": True},
            "305": {"tier": 1, "perf": 91.0, "pop": 7.0, "order": 2, "named": True},
            "302": {"tier": 2, "perf": 79.0, "pop": 4.2, "order": 3, "named": True},
            "303": {"tier": 4, "perf": 58.0, "pop": 1.1, "order": 4, "named": True},
            "304": {"tier": 3, "perf": 68.0, "pop": 2.0, "order": 5, "named": True},
            "3170": {"tier": 1, "perf": 90.0, "pop": 6.4, "order": 6, "named": True},
            "3171": {"tier": 3, "perf": 72.0, "pop": 2.3, "order": 7, "named": True},
        },
        "hero_augments": hero_augs,
        "hero_builds": {
            "157": {
                "spells": [["4", "32"]],
                "skills": ["Q", "E", "W"],
                "start": [["3112"]],
                "boots": ["3006"],
                "core": [["3031", "3046", "6673"]],
            }
        },
        "augments": {
            "301": {"id": "301", "name": "科学狂人", "en": "MadScientist", "rarity": "prismatic", "desc": "强"},
            "305": {"id": "305", "name": "循环往复", "en": "Recursion", "rarity": "gold", "desc": "急速"},
            "302": {"id": "302", "name": "秘术冲拳", "en": "MysticPunch", "rarity": "gold", "desc": "减CD"},
            "303": {"id": "303", "name": "老旧卡", "en": "OldCard", "rarity": "silver", "desc": "一般"},
            "304": {"id": "304", "name": "全局强卡", "en": "GlobalCard", "rarity": "gold", "desc": "全英雄"},
            "3170": {"id": "3170", "name": "重型", "en": "Heavy", "rarity": "gold", "desc": "Q强化"},
            "3171": {"id": "3171", "name": "力量", "en": "Power", "rarity": "gold", "desc": "W强化"},
        },
    }


def _make_store(tmp_path: Path, *, bundled_data: dict | None = None, cached_data: dict | None = None) -> opgg.OpggStore:
    bundled = tmp_path / "bundled_opgg"
    bundled.mkdir(parents=True, exist_ok=True)
    if bundled_data is not None:
        (bundled / opgg.OPGG_DATA_FILE).write_text(json.dumps(bundled_data, ensure_ascii=False), encoding="utf-8")
    root = tmp_path / "app"
    if cached_data is not None:
        (root / "opgg").mkdir(parents=True, exist_ok=True)
        (root / "opgg" / opgg.OPGG_DATA_FILE).write_text(json.dumps(cached_data, ensure_ascii=False), encoding="utf-8")
    return opgg.OpggStore(root, bundled=bundled, check_updates=False)


def test_validate_dataset_rejects_incomplete_data():
    bad = _sample_opgg_dataset()
    bad["heroes"] = {"157": bad["heroes"]["157"]}
    with pytest.raises(ValueError, match="英雄表为空或不完整"):
        opgg.validate_dataset(bad)


def test_real_bundled_opgg_dataset_loads_and_validates(tmp_path):
    gz_file = opgg.BUNDLED_OPGG_DIR / opgg.OPGG_DATA_GZ_FILE
    meta = opgg.read_meta(opgg.BUNDLED_OPGG_DIR)
    assert gz_file.is_file() and meta is not None
    assert gz_file.stat().st_size < 1024 * 1024  # 压缩后应显著小于 1MB
    raw = opgg.load_dataset(opgg.BUNDLED_OPGG_DIR)
    assert raw is not None
    opgg.validate_dataset(raw)
    assert len(raw["heroes"]) >= 170
    assert len(raw["global_augments"]) >= 250

    store = opgg.OpggStore(tmp_path / "app", check_updates=False)
    st = store.status()
    assert st["dataset"] is True
    assert st["dataset_source"] == "opgg"
    assert st["dataset_origin"] == "bundled"
    assert st["bands_available"] is False
    assert st["dataset_heroes"] == len(raw["heroes"])


def test_store_prefers_newer_cached_over_older_bundled(tmp_path):
    older = _sample_opgg_dataset(patch="16.23", fetched_ts=1765000000)
    newer = _sample_opgg_dataset(patch="16.24", fetched_ts=1765600000)
    store = _make_store(tmp_path, bundled_data=older, cached_data=newer)
    assert store.dataset_origin == "downloaded"
    assert store.status()["dataset_patch"] == "16.24"

    # Conversely newer bundled beats older cache
    store2 = _make_store(tmp_path / "sub", bundled_data=newer, cached_data=older)
    assert store2.dataset_origin == "bundled"
    assert store2.status()["dataset_patch"] == "16.24"


def test_sync_data_skips_when_remote_patch_unchanged_unless_forced(tmp_path, monkeypatch):
    ds = _sample_opgg_dataset(patch="16.24", fetched_ts=int(__import__("time").time()))
    store = _make_store(tmp_path, bundled_data=ds)
    store.check_updates = True

    monkeypatch.setattr(store, "check_remote_patch", lambda timeout=10: "16.24")
    called = []
    monkeypatch.setattr(opgg, "fetch_full_dataset", lambda **kw: called.append(1) or _sample_opgg_dataset(patch="16.25", fetched_ts=ds["fetched_ts"] + 100))

    assert store.sync_data(force=False, manual=False) is False
    assert called == []

    # Forced sync ignores cache staleness and updates stored dataset
    assert store.sync_data(force=True, manual=True) is True
    assert len(called) == 1
    assert store.dataset_origin == "downloaded"
    assert store.status()["dataset_patch"] == "16.25"
    assert store.data_note and "16.25" in store.data_note["text"]


def test_sync_data_records_error_without_losing_data(tmp_path, monkeypatch):
    ds = _sample_opgg_dataset()
    store = _make_store(tmp_path, bundled_data=ds)
    monkeypatch.setattr(opgg, "fetch_full_dataset", lambda **kw: (_ for _ in ()).throw(RuntimeError("network timeout")))
    assert store.sync_data(force=True, manual=True) is False
    assert "network timeout" in (store.sync_error or "")
    assert store.status()["dataset"] is True


def test_recommend_evaluate_opgg_verdicts_and_pentakill(tmp_path):
    store = _make_store(tmp_path, bundled_data=_sample_opgg_dataset())

    # OP + T1 + T4 -> best, ok, reroll
    ev = recommend.evaluate(store, "157", ["301", "305", "303"])
    s0, s1, s2 = ev["slots"]
    assert s0["verdict"] == "best" and s0["tier"] == "OP"
    assert s1["verdict"] == "ok" and s1["tier"] == "T1"
    assert s2["verdict"] == "reroll" and s2["tier"] == "T4"
    assert "首选" in ev["advice"] and "OP.GG OP" in ev["advice"]
    assert "表现 103.5" in recommend.win_text(s0)
    assert "选取 11.2%" in recommend.win_text(s0)

    # T1 + T2 + T4 -> best, ok, reroll
    ev_t12 = recommend.evaluate(store, "157", ["305", "302", "303"])
    assert [r["verdict"] for r in ev_t12["slots"]] == ["best", "ok", "reroll"]

    # Global fallback for an augment absent from hero_augments
    ev_fb = recommend.evaluate(store, "157", ["304", "303", "unknown_aug_999"])
    assert ev_fb["slots"][0]["basis"] == "opgg_global_fallback"
    assert ev_fb["slots"][0]["sample_warning"] is True
    assert ev_fb["slots"][2]["verdict"] == "nodata"
    assert ev_fb["slots"][2]["basis"] == "new"

    # Weak three (T3/T4 only) triggers reroll advice
    ev_weak = recommend.evaluate(store, "157", ["303", "304", "3171"])
    assert "可考虑刷新" in ev_weak["advice"]

    # Unknown hero falls back cleanly to global_augments
    ev_no_hero = recommend.evaluate(store, None, ["301", "305", "303"])
    assert ev_no_hero["slots"][0]["basis"] == "opgg_global"
    assert "未识别英雄，按 OP.GG 全英雄" in ev_no_hero["advice"]

    # Pentakill rates display OP.GG tiers and pick rates
    ev_pk = recommend.evaluate(store, "157", ["3170", "302", "303"])
    pk_txt = recommend.pentakill_text(ev_pk["pentakill"])
    assert "OP.GG" in pk_txt and "Q OP(8.0%)" in pk_txt and "W T4(1.4%)" in pk_txt


def test_engine_hero_brief_and_panel_cache_invalidation(tmp_path):
    from lolhex.engine import Engine

    store = _make_store(tmp_path, bundled_data=_sample_opgg_dataset(patch="16.24", fetched_ts=1765600000))
    eng = Engine.__new__(Engine)
    eng.store = store
    eng.settings = __import__("lolhex.config", fromlist=["Settings"]).Settings()
    eng._panel_cache = (None, None)

    brief = Engine.hero_brief(eng, "157")
    assert brief["source"] == "opgg"
    assert brief["grade"] == "T1"
    assert brief["rank"] == 15
    assert brief["total"] == 52

    p1 = Engine.hero_panel(eng, "157")
    assert p1["data_patch"] == "16.24"

    # Sync newer dataset into opgg_data and verify hero_panel invalidates cache
    store.opgg_data = _sample_opgg_dataset(patch="16.25", fetched_ts=1765600999)
    store._apply_ranks()
    p2 = Engine.hero_panel(eng, "157")
    assert p2["data_patch"] == "16.25"


def test_panel_buildview_and_data_status_html_for_opgg(tmp_path):
    store = _make_store(tmp_path, bundled_data=_sample_opgg_dataset())
    p = panel.hero_panel(store, "157")
    assert p is not None
    assert p["rank"]["tier"] == 1
    assert p["rank"]["rank"] == 15
    assert p["builds"]["core"] and p["builds"]["core"][0]["ordered"] is True
    assert p["augments"] and p["augments"][0]["source"] == "opgg"

    lines = buildview.lines(p, icons=None, show_win=True, compact=True)
    joined = "\n".join(lines)
    assert "核心三件" in joined
    assert "胜率 —" not in joined
    assert "出场 —" not in joined
    assert buildview.skills_line(p, show_win=True) == "<b>加点</b>　主 Q · 副 E"

    status_html = data_status_html(store.status())
    assert "OP.GG 16.24 版本（内置）" in status_html
    assert "52 英雄" in status_html

    store.sync_error = "down"
    assert "在线更新暂不可用" in data_status_html(store.status())


def test_champ_select_summary_opgg_formatting():
    from lolhex.ui.overlay import champ_select_summary

    cs = {
        "mine": "99",
        "team": [{"hero_id": "99", "name": "拉克丝", "grade": "T2", "rank": 40, "source": "opgg"}],
        "bench": [{"hero_id": "157", "name": "亚索", "grade": "T1", "rank": 15, "source": "opgg"}],
    }
    html = champ_select_summary(cs, show_win=True)
    assert "你：拉克丝 T2 #40" in html
    assert "亚索 T1 #15 ↑25" in html


def test_mainwindow_opgg_controls_and_rendering_offscreen(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication
    from lolhex.config import Settings
    from lolhex.ui.mainwindow import MainWindow

    app = QApplication.instance() or QApplication([])
    store = _make_store(tmp_path, bundled_data=_sample_opgg_dataset())
    ev = recommend.evaluate(store, "157", ["301", "302", "303"])

    class _Icons:
        version = 1

        @staticmethod
        def local(*_a, **_kw):
            return None

    class _Engine:
        def __init__(self):
            self.store = store
            self.settings = Settings()
            self.icons = _Icons()

        def snapshot(self):
            return {
                "phase": "client",
                "vision": {"status": "idle", "blank": False},
                "data": store.status(),
                "hero": store.heroes.get("157"),
                "hero_id": "157",
                "candidates": [],
                "evaluation": ev,
                "offer": {"pending_columns": []},
                "settings": {"show_winrate": True},
            }

        def hero_panel(self, hid):
            return panel.hero_panel(store, hid)

        def hero_brief(self, hid):
            return {"tier": 1, "grade": "T1", "rank": 15, "total": 52, "win": None, "source": "opgg"}

        def rescan(self):
            pass

        def reset_calibration(self):
            pass

        def set_hero(self, _hid):
            pass

        def set_band(self, _b):
            pass

        def set_game_lang(self, _l):
            pass

    monkeypatch.setattr(MainWindow, "check_update", lambda self, manual=False: None)
    win = MainWindow(_Engine(), overlay=types.SimpleNamespace(hotkey=None, apply_bg=lambda: None))
    try:
        assert "HexOPGG" in win.windowTitle()
        assert win.btn_sync_opgg.text() == "同步 OP.GG 数据"
        assert win.band_box.isHidden() is True
        assert win.rank_input.isHidden() is True
        win.show()
        win.refresh()
        assert "OP.GG T1" in win.hero_label.text()
        assert "全英雄第 15/52" in win.hero_label.text()
        assert "OP.GG 16.24 版本（内置）" in win.status.text()
        assert "OP.GG 推荐海克斯" in win.tab_hero.text()
        assert "表现 103.5" in win.offer_cards[0].text()
    finally:
        win._update_timer.stop()
        win._notify_timer.stop()
        win.timer.stop()
        win.close()


def test_extras_parsers_and_panel_rendering(tmp_path):
    from lolhex.data import extras

    cat = extras.parse_items_catalog({
        "data": [
            {"id": 123430, "name": "毁坏仪式", "iconUrl": "/api/media?url=https%3A%2F%2Fcdn.dtodo.cn%2Fhextech%2Fitem-icons%2F123430.png"},
            {"id": 3008, "name": "暴食胫甲", "iconUrl": "https://cdn.dtodo.cn/hextech/item-icons/3008.png"},
        ]
    })
    assert cat["123430"]["name"] == "毁坏仪式"
    assert cat["123430"]["icon"] == "https://cdn.dtodo.cn/hextech/item-icons/123430.png"

    items, combos = extras.parse_champion_detail({
        "data": {
            "items": [
                {"id": 6333, "isBoots": False, "stats": {"winRate": 0.547, "pickRate": 0.171, "games": 5000}},
                {"id": 123430, "isBoots": False, "stats": {"winRate": 0.529, "pickRate": 0.235, "games": 13000}},
                {"id": 3008, "isBoots": True, "stats": {"winRate": 0.526, "pickRate": 0.155, "games": 9000}},
                {"id": 9999, "isBoots": False, "stats": {"winRate": 0.99, "pickRate": 0.001, "games": 10}},
            ],
            "augmentTrios": [
                {"augmentIds": [301, 305, 302], "games": 209, "stats": {"winRate": 0.6746}},
            ],
        }
    })
    assert [r["item"] for r in items] == ["6333", "123430", "3008"]
    assert items[2]["boots"] is True
    assert combos == [{"augments": ["301", "305", "302"], "win": 0.6746, "games": 209}]

    focused = extras.select_focused_guides([
        {"slug": "g1", "title": "塞拉斯 · AD/AP 两套玩法", "summary": "吸蓝刀+毁坏仪式+死舞", "category": "攻略", "date": "2026-11-29", "relatedChampionIds": [157], "relatedAugmentIds": [301]},
        {"slug": "g2", "title": "全英雄大合集", "summary": "skip", "category": "攻略", "date": "2026-12-01", "relatedChampionIds": [1, 2, 3, 4], "relatedAugmentIds": []},
        {"slug": "g3", "title": "26.24 补丁", "summary": "skip", "category": "版本更新", "date": "2026-12-02", "relatedChampionIds": [157], "relatedAugmentIds": []},
    ])
    assert len(focused) == 1 and focused[0]["slug"] == "g1"
    card = extras.parse_guide_detail(focused[0], {"relatedItemIds": [3508, 123430, 6333], "relatedAugmentIds": [301]})
    assert card["items"] == ["3508", "123430", "6333"]
    assert card["url"].endswith("/guide/g1")

    ds = _sample_opgg_dataset()
    ds["extras"] = {
        "source": "aramgg+hhaef",
        "items": {
            "123430": {"id": "123430", "name": "毁坏仪式", "icon": "https://cdn.dtodo.cn/hextech/item-icons/123430.png"},
            "3008": {"id": "3008", "name": "暴食胫甲", "icon": "https://cdn.dtodo.cn/hextech/item-icons/3008.png"},
            "6333": {"id": "6333", "name": "死亡之舞", "icon": "https://cdn.dtodo.cn/hextech/item-icons/6333.png"},
            "3508": {"id": "3508", "name": "夺萃之镰", "icon": "https://cdn.dtodo.cn/hextech/item-icons/3508.png"},
        },
        "hero_items": {"157": items},
        "hero_combos": {"157": combos},
        "hero_guides": {"157": [card]},
    }
    store = _make_store(tmp_path, bundled_data=ds)
    assert store.items["123430"]["name"] == "毁坏仪式"
    p = panel.hero_panel(store, "157")
    assert p["item_source"] == "aramgg"
    assert [x["item"]["name"] for x in p["item_stats"]] == ["死亡之舞", "毁坏仪式"]
    assert p["builds"]["shoes"][0]["item"]["name"] == "暴食胫甲"
    assert len(p["augment_combos"]) == 1 and p["augment_combos"][0]["win"] == 0.6746
    assert len(p["playstyle_guides"]) == 1 and p["playstyle_guides"][0]["title"] == "塞拉斯 · AD/AP 两套玩法"

    lines_txt = "\n".join(buildview.lines(p, icons=None, show_win=True, compact=False))
    assert "高胜率散件" in lines_txt and "毁坏仪式" in lines_txt and "暴食胫甲" in lines_txt
    combo_txt = "\n".join(buildview.combos_lines(p, show_win=True, compact=False))
    assert "67.5%" in combo_txt and "209局" in combo_txt
    guide_txt = "\n".join(buildview.guides_lines(p, icons=None, compact=False))
    assert "多流派 / 特色玩法" in guide_txt and "夺萃之镰" in guide_txt and "毁坏仪式" in guide_txt

