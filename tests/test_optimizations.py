"""HexOPGG 优化项回归测试：图标按需下载与格式转换、开源 GitHub 更新、压缩数据包与预构建同步、
对局中同步提示、429 退避、快照缓存、三海克斯组合联动及品牌命名一致性。"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from lolhex import cloud, logupload, official, patch, recommend, update
from lolhex.config import Settings
from lolhex.data import extras, http, icons, opgg
from lolhex.engine import Engine


def _sample_dataset(patch_ver: str = "16.24", fetched_ts: int = 1790000000) -> dict:
    heroes = {
        "157": {"id": "157", "key": "yasuo", "name": "亚索", "tier": 1, "rank": 15},
        "99": {"id": "99", "key": "lux", "name": "拉克丝", "tier": 2, "rank": 40},
    }
    hero_augs = {
        "157": {
            "301": {"tier": 0, "perf": 103.5, "pop": 11.2, "order": 1, "named": True, "rarity": "prismatic"},
            "305": {"tier": 1, "perf": 91.0, "pop": 7.6, "order": 2, "named": True, "rarity": "gold"},
            "302": {"tier": 2, "perf": 80.1, "pop": 4.5, "order": 3, "named": True, "rarity": "gold"},
            "9999": {"tier": 5, "perf": 40.0, "pop": 0.01, "order": 1138, "named": False},
        }
    }
    for i in range(1001, 1051):
        hid = str(i)
        heroes[hid] = {"id": hid, "key": f"hero{i}", "name": f"英雄{i}", "tier": 3, "rank": i - 950}
        hero_augs[hid] = {"301": {"tier": 2, "perf": 80.0, "pop": 4.0, "order": 1, "named": True, "rarity": "prismatic"}}
    return {
        "schema_version": opgg.SCHEMA_VERSION,
        "source": "opgg",
        "patch": patch_ver,
        "fetched_at": "2026-12-14T12:00:00+08:00",
        "fetched_ts": fetched_ts,
        "heroes": heroes,
        "global_augments": {
            "301": {"tier": 0, "perf": 99.0, "pop": 9.5, "order": 1, "named": True},
            "305": {"tier": 1, "perf": 91.0, "pop": 7.0, "order": 2, "named": True},
            "302": {"tier": 2, "perf": 79.0, "pop": 4.2, "order": 3, "named": True},
            "9999": {"tier": 5, "perf": 40.0, "pop": 0.0, "order": 1200, "named": False},
        },
        "hero_augments": hero_augs,
        "hero_builds": {"157": {"core": [["3031", "3046", "6673"]], "boots": ["3006"], "skills": ["Q", "E", "W"]}},
        "augments": {
            "301": {"id": "301", "name": "科学狂人", "en": "MadScientist", "rarity": "prismatic", "desc": "强"},
            "305": {"id": "305", "name": "循环往复", "en": "Recursion", "rarity": "gold", "desc": "急速"},
            "302": {"id": "302", "name": "秘术冲拳", "en": "MysticPunch", "rarity": "gold", "desc": "减CD"},
        },
        "extras": {
            "source": "aramgg+hhaef",
            "hero_combos": {
                "157": [
                    {"augments": ["301", "305", "302"], "win": 0.6746, "games": 209},
                    {"augments": ["301", "302"], "win": 0.49, "games": 100},  # 低于 52% 胜率，不应触发高胜率提示
                ]
            },
        },
    }


def _make_jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (40, 120, 220)).save(buf, format="JPEG")
    return buf.getvalue()


def test_icon_cache_downloads_non_tencent_converts_jpeg_and_blocks_tencent(tmp_path):
    jpg = _make_jpeg_bytes()
    seen_paths: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen_paths.append(self.path)
            if self.path == "/item/999001.jpg":
                self.send_response(200)
                self.send_header("Content-Length", str(len(jpg)))
                self.end_headers()
                self.wfile.write(jpg)
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"<html>not an image</html>")

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    cache = icons.IconCache(tmp_path / "img", workers=2, allow_network=True, blocked_hosts=icons.TENCENT_HOSTS)
    try:
        # 腾讯域名被严格屏蔽，不发任何请求
        assert cache.local("item", "999002", "https://game.gtimg.cn/images/lol/act/img/item/999002.png") is None
        # 非腾讯域名（如 aramgg CDN）允许按需下载并自动将 JPEG 转为 PNG
        assert cache.local("item", "999001", f"{base}/item/999001.jpg") is None
        deadline = time.monotonic() + 5.0
        while cache.version == 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        local_path = cache.local("item", "999001", f"{base}/item/999001.jpg")
        assert local_path is not None
        assert Path(local_path).read_bytes().startswith(b"\x89PNG")
        assert seen_paths == ["/item/999001.jpg"]

        # 命中内存路径缓存（不再重复 stat / 下载）
        assert cache.local("item", "999001", f"{base}/item/999001.jpg") == local_path
        assert len(seen_paths) == 1

        # 非图片 HTML 响应应被拒绝，不落盘
        assert cache.local("item", "999003", f"{base}/bad.html") is None
        deadline = time.monotonic() + 3.0
        while str(tmp_path / "img" / "item" / "999003.png") in cache._pending and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not (tmp_path / "img" / "item" / "999003.png").exists()
    finally:
        cache.close()
        httpd.shutdown()


@pytest.mark.source
def test_open_source_github_release_update_check_works(monkeypatch):
    assert not official.updatable()
    sha = "b" * 64

    class Resp:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {
                "tag_name": "v2.0.0",
                "body": "发布新版",
                "html_url": "https://github.com/macherll/hexopgg/releases/tag/v2.0.0",
                "draft": False,
                "prerelease": False,
                "assets": [{
                    "name": "HexOPGG-Setup-2.0.0.exe",
                    "size": 12345,
                    "digest": f"sha256:{sha}",
                    "browser_download_url": "https://github.com/macherll/hexopgg/releases/download/v2.0.0/HexOPGG-Setup-2.0.0.exe",
                }],
            }

    monkeypatch.setattr(update.requests, "get", lambda *a, **k: Resp())
    info = update.check("1.1.0")
    assert info is not None
    assert info["version"] == "2.0.0"
    assert info["sha256"] == sha

    with pytest.raises(update.NotOfficial):
        update.check("1.1.0", strict=True, allow_public=False)


def test_compact_gzip_roundtrip_and_meta_fast_selection(tmp_path, monkeypatch):
    raw = _sample_dataset(patch_ver="16.24", fetched_ts=1790000100)
    older = _sample_dataset(patch_ver="16.23", fetched_ts=1790000000)

    bundled_dir = tmp_path / "bundled"
    app_dir = tmp_path / "app"
    opgg.save_dataset(bundled_dir, older)
    meta_new = opgg.save_dataset(app_dir / "opgg", raw)

    assert meta_new["schema_version"] == opgg.COMPACT_SCHEMA_VERSION
    assert (app_dir / "opgg" / opgg.OPGG_DATA_GZ_FILE).is_file()
    assert (app_dir / "opgg" / opgg.OPGG_META_FILE).is_file()

    # 确认紧凑格式去掉了废旧无名低选取条目，并保留全部命名海克斯与稀有度
    gz_obj = json.loads(gzip.decompress((app_dir / "opgg" / opgg.OPGG_DATA_GZ_FILE).read_bytes()).decode("utf-8"))
    assert "9999" not in gz_obj["hero_augments"]["157"]
    assert isinstance(gz_obj["hero_augments"]["157"]["301"], list)

    loaded_dirs: list[Path] = []
    real_load = opgg.load_dataset

    def spy_load(p: Path):
        loaded_dirs.append(Path(p))
        return real_load(p)

    monkeypatch.setattr(opgg, "load_dataset", spy_load)
    store = opgg.OpggStore(app_dir, bundled=bundled_dir, check_updates=False)
    # 通过 meta.json 比较后，仅解压胜出的缓存目录，不重复解压旧内置目录
    assert loaded_dirs == [app_dir / "opgg"]
    assert store.dataset_origin == "downloaded"
    assert store.opgg_hero_augments("157")["301"]["rarity"] == "prismatic"
    assert store.opgg_hero_augments("157")["301"]["tier"] == 0


def test_prebuilt_remote_sync_and_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    old_ds = _sample_dataset(patch_ver="16.23", fetched_ts=1790000000)
    new_ds = _sample_dataset(patch_ver="16.25", fetched_ts=1790005000)
    server_dir = tmp_path / "server"
    meta = opgg.save_dataset(server_dir, new_ds)
    state = {"tamper": False, "down": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if state["down"]:
                self.send_response(503)
                self.end_headers()
                return
            name = self.path.lstrip("/")
            p = server_dir / name
            if not p.is_file():
                self.send_response(404)
                self.end_headers()
                return
            body = p.read_bytes()
            if state["tamper"] and name.endswith(".gz"):
                body = body[:-4] + b"XXXX"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        bundled = tmp_path / "bundled"
        opgg.save_dataset(bundled, old_ds)
        store = opgg.OpggStore(tmp_path / "app", bundled=bundled, check_updates=True, prebuilt_base=base)

        # 1) 正常预构建同步：1 次拉取即升级到 16.25，不触发全量爬虫
        monkeypatch.setattr(opgg, "fetch_full_dataset", lambda **kw: pytest.fail("预构建可用时不应触发全量爬虫"))
        assert store.sync_data(force=False, manual=False) is True
        assert store.status()["dataset_patch"] == "16.25"
        assert store.last_sync_status == "updated"

        # 2) 已最新时再检查：直接返回 up_to_date，不重下数据包
        store._last_sync = 0.0
        assert store.sync_data(force=False, manual=False) is False
        assert store.last_sync_status == "up_to_date"

        # 3) 校验和被篡改时拒绝加载并抛 FetchError
        state["tamper"] = True
        with pytest.raises(http.FetchError, match="SHA-256"):
            opgg.fetch_prebuilt_dataset(base, local_key=None)

        # 4) 预构建不可达时自动回退到直连爬虫
        state["tamper"] = False
        state["down"] = True
        called = []
        monkeypatch.setattr(
            opgg,
            "fetch_full_dataset",
            lambda **kw: called.append(1) or _sample_dataset(patch_ver="16.26", fetched_ts=1790009000),
        )
        assert store.sync_data(force=True, manual=True) is True
        assert len(called) == 1
        assert store.status()["dataset_patch"] == "16.26"
        assert meta["sha256"] == hashlib.sha256((server_dir / opgg.OPGG_DATA_GZ_FILE).read_bytes()).hexdigest()
    finally:
        httpd.shutdown()


def test_sync_hold_status_and_failure_retry_backoff(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    opgg.save_dataset(bundled, _sample_dataset())
    store = opgg.OpggStore(tmp_path / "app", bundled=bundled, check_updates=True)

    # 对局/选人中同步：明确返回 held 状态，而不是误报已是最新
    store.hold = lambda: True
    assert store.sync_data(force=True, manual=True) is False
    assert store.last_sync_status == "held"

    from lolhex.ui.mainwindow import OpggSyncWorker
    got = []
    w = OpggSyncWorker(store)
    w.done.connect(lambda changed, msg, ok: got.append((changed, msg, ok)))
    w.run()
    assert got and got[0][0] is False and got[0][2] is False and "对局中" in got[0][1]

    # 同步失败时不推进 _last_sync（不锁死 12 小时），仅走短退避 _last_fail
    store.hold = lambda: False
    monkeypatch.setattr(opgg, "fetch_full_dataset", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    assert store.sync_data(force=True, manual=True) is False
    assert store.last_sync_status == "error"
    assert store._last_sync == 0.0
    assert store._last_fail > 0.0


def test_parse_json_at_recovers_from_false_marker_and_429_retry(monkeypatch):
    # 前一个标记不是合法 JSON 时应继续向后查找
    text = 'noise {"data": invalid} then {"data": [1, 2, 3]} tail'
    assert opgg._parse_json_at(text, '{"data":') == {"data": [1, 2, 3]}

    slept: list[float] = []
    monkeypatch.setattr(opgg.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(extras.time, "sleep", lambda s: slept.append(s))

    class FakeSession:
        def __init__(self, responses):
            self._it = iter(responses)

        def get(self, url, timeout=10):
            return next(self._it)

    r429 = SimpleNamespace(status_code=429, headers={"Retry-After": "2"}, text="", json=lambda: {})
    r200 = SimpleNamespace(status_code=200, headers={}, text="ok", json=lambda: {"ok": True})
    assert opgg._fetch_html(FakeSession([r429, r200]), "https://op.gg/test", retries=2) == "ok"
    assert extras._get_json(FakeSession([r429, r200]), "https://hks.hhaef.com/api", retries=2) == {"ok": True}
    assert slept == [2.0, 2.0]


def test_opgg_store_refresh_skips_tencent_when_static_bundled_is_usable(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    opgg.save_dataset(bundled, _sample_dataset(fetched_ts=int(time.time())))
    store = opgg.OpggStore(tmp_path / "app", bundled=bundled, check_updates=False)
    monkeypatch.setattr(opgg.DataStore, "_refresh_static", lambda self: pytest.fail("内置静态表可用时不应联网请求腾讯"))
    store.refresh(force=False)


def test_engine_snapshot_cached_avoids_redundant_deepcopy(tmp_path):
    bundled = tmp_path / "bundled"
    opgg.save_dataset(bundled, _sample_dataset())
    store = opgg.OpggStore(tmp_path / "app", bundled=bundled, check_updates=False)
    eng = Engine(Settings(), home=tmp_path / "home", store=store)
    try:
        s1 = eng.snapshot_cached()
        s2 = eng.snapshot_cached()
        assert s1 is s2  # 状态未变：直接复用快照，避免 250ms 轮询反复 deepcopy
        eng._set(phase="ingame")
        s3 = eng.snapshot_cached()
        assert s3 is not s1 and s3["phase"] == "ingame"
    finally:
        eng.stop()


def test_combo_hint_attached_in_recommend_and_badge_layout(tmp_path):
    bundled = tmp_path / "bundled"
    opgg.save_dataset(bundled, _sample_dataset())
    store = opgg.OpggStore(tmp_path / "app", bundled=bundled, check_updates=False)
    ev = recommend.evaluate(store, "157", ["301", "305", "302"])
    s0 = ev["slots"][0]
    assert s0.get("combo_hint") is not None
    assert s0["combo_hint"]["win"] == 0.6746
    assert set(s0["combo_hint"]["partners"]) == {"循环往复", "秘术冲拳"}
    assert any("高胜率组合 67.5%" in reason for reason in s0["reasons"])

    from PySide6.QtWidgets import QApplication
    from lolhex.ui.overlay import BadgeLayer

    QApplication.instance() or QApplication([])
    layer = BadgeLayer()
    snap = {
        "evaluation": ev,
        "offer": {"boxes": [(100, 300, 300, 340), (400, 300, 600, 340), (700, 300, 900, 340)]},
        "settings": {"show_winrate": True, "badge_position": "top"},
    }
    items = layer._badge_layout(snap)
    assert items
    assert any("组合 67.5%" in ln for ln in items[0][3])


def test_rebrand_consistency():
    assert patch.EXE == "HexOPGG.exe"
    assert patch.TRANSACTION_LOCK == ".hexopgg-install.lock"
    assert patch.APPLY_MUTEX == "HexOPGGApplyUpdate"
    assert cloud.headers()["User-Agent"].startswith("hexopgg/")
    iss_path = Path(__file__).resolve().parents[1] / "packaging" / "LolHex.iss"
    iss_text = iss_path.read_text(encoding="utf-8")
    assert "8B6E4A1D-2F93-4C7E-9A51-7D0F6E3B9C42" in iss_text
    assert "1107079E-6C48-46FD-938D-04B1C3EA9A72" not in iss_text
    assert patch.UNINSTALL_KEY in iss_text


def test_opgg_score_distinguishes_high_perf_without_clipping():
    # perf >= 110 不应被截断到同一上限，同时跨梯队严格单调
    assert opgg.opgg_score(0, 150.0, 4.0) > opgg.opgg_score(0, 120.0, 4.0) > opgg.opgg_score(0, 110.0, 4.0)
    assert opgg.opgg_score(1, 90.0, 12.0) > opgg.opgg_score(1, 90.0, 7.0)
    assert opgg.opgg_score(0, 0.0, 0.0) > opgg.opgg_score(1, 300.0, 100.0)


def test_compact_dataset_prunes_unreferenced_extra_items():
    ds = _sample_dataset()
    ds["extras"]["items"] = {
        "3031": {"id": "3031", "name": "无尽之刃", "icon": "https://cdn.example/3031.png"},
        "999999": {"id": "999999", "name": "未引用装备", "icon": "https://cdn.example/999999.png"},
    }
    compacted = opgg.compact_dataset(ds)
    assert "3031" in compacted["extras"]["items"]
    assert "999999" not in compacted["extras"]["items"]


def test_force_sync_respects_up_to_date_prebuilt_unless_direct(tmp_path, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    ds = _sample_dataset(patch_ver="16.25", fetched_ts=1790005000)
    server_dir = tmp_path / "server"
    opgg.save_dataset(server_dir, ds)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            p = server_dir / self.path.lstrip("/")
            if not p.is_file():
                self.send_response(404)
                self.end_headers()
                return
            body = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        bundled = tmp_path / "bundled"
        opgg.save_dataset(bundled, ds)
        store = opgg.OpggStore(tmp_path / "app", bundled=bundled, check_updates=True, prebuilt_base=base)
        called = []
        monkeypatch.setattr(
            opgg,
            "fetch_full_dataset",
            lambda **kw: called.append(kw) or _sample_dataset(patch_ver="16.26", fetched_ts=1790009000),
        )
        # 预构建已最新时，普通 force=True（如「检查更新」/「同步」按钮）不应再直爬 600 页
        assert store.sync_data(force=True, manual=True) is False
        assert store.last_sync_status == "up_to_date"
        assert called == []

        # 显式 direct=True 才绕过预构建直连抓取
        assert store.sync_data(force=True, manual=True, direct=True) is True
        assert len(called) == 1
        assert store.status()["dataset_patch"] == "16.26"
    finally:
        httpd.shutdown()


def test_opgg_hero_skips_bundled_official_when_opgg_build_present(tmp_path, monkeypatch):
    bundled = tmp_path / "bundled"
    opgg.save_dataset(bundled, _sample_dataset())
    store = opgg.OpggStore(tmp_path / "app", bundled=bundled, check_updates=False)
    monkeypatch.setattr(store, "official_hero", lambda *a, **k: pytest.fail("OP.GG 已有出装时不应加载 hero_bundled.json"))
    h = store.hero("157", allow_network=False)
    assert h is not None and h["builds"]["core"]


def test_weak_all_slots_marks_weak_best_for_overlay(tmp_path):
    ds = _sample_dataset()
    ds["hero_augments"]["157"] = {
        "301": {"tier": 3, "perf": 72.0, "pop": 2.0, "order": 1, "named": True, "rarity": "prismatic"},
        "305": {"tier": 4, "perf": 61.0, "pop": 1.2, "order": 2, "named": True, "rarity": "gold"},
        "302": {"tier": 5, "perf": 52.0, "pop": 0.5, "order": 3, "named": True, "rarity": "gold"},
    }
    bundled = tmp_path / "bundled"
    opgg.save_dataset(bundled, ds)
    store = opgg.OpggStore(tmp_path / "app", bundled=bundled, check_updates=False)
    ev = recommend.evaluate(store, "157", ["301", "305", "302"])
    assert ev["slots"][0]["verdict"] == "best"
    assert ev["slots"][0].get("weak_best") is True
    assert "可考虑刷新" in ev["advice"]

    from PySide6.QtWidgets import QApplication
    from lolhex.ui.overlay import BadgeLayer

    QApplication.instance() or QApplication([])
    layer = BadgeLayer()
    snap = {
        "evaluation": ev,
        "offer": {"boxes": [(100, 300, 300, 340), (400, 300, 600, 340), (700, 300, 900, 340)]},
        "settings": {"show_winrate": True, "badge_position": "top"},
    }
    items = layer._badge_layout(snap)
    assert items and items[0][1] == "相对较好 · 建议刷新"


def test_portraits_release_hero_icons_frees_cache():
    from lolhex.vision import portraits

    data = portraits.hero_icons()
    assert len(data) >= 170
    assert portraits._hero_icons is not None
    portraits.release_hero_icons()
    assert portraits._hero_icons is None


def test_fetch_full_dataset_preserves_fallback_extras_and_enforces_require_extras(monkeypatch):
    ds = _sample_dataset()
    monkeypatch.setattr(opgg, "_fetch_html", lambda session, url, **kw: "<html></html>")
    monkeypatch.setattr(opgg, "parse_modes_page", lambda html: {
        "patch": "16.24",
        "heroes": ds["heroes"],
        "global_augments": ds["global_augments"],
        "augment_meta": ds["augments"],
    })
    monkeypatch.setattr(opgg, "parse_hero_augments_page", lambda html: (ds["hero_augments"]["157"], {}))
    monkeypatch.setattr(opgg, "parse_hero_build_page", lambda html: ds["hero_builds"]["157"])
    monkeypatch.setattr(extras, "fetch_extras", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("hhaef down")))

    prev_extras = {"source": "aramgg+hhaef", "hero_items": {"157": [{"item": "3031", "win": 0.55}]}}
    out = opgg.fetch_full_dataset(include_builds=True, include_extras=True, fallback_extras=prev_extras, max_workers=2)
    assert out["extras"] == prev_extras

    with pytest.raises(http.FetchError, match="补充数据"):
        opgg.fetch_full_dataset(include_builds=True, include_extras=True, require_extras=True, max_workers=2)


def test_update_opgg_script_if_needed_skips_when_fresh(tmp_path, monkeypatch):
    import importlib.util

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "update_opgg.py"
    spec = importlib.util.spec_from_file_location("update_opgg_mod", script_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    opgg.save_dataset(tmp_path, _sample_dataset(patch_ver="16.24", fetched_ts=int(time.time())))
    monkeypatch.setattr(mod, "_remote_patch", lambda timeout=15.0: "16.24")
    monkeypatch.setattr(mod, "fetch_full_dataset", lambda **kw: pytest.fail("未过期且同版本时不应触发全量抓取"))
    assert mod.main(["--out", str(tmp_path), "--if-needed", "--min-age-hours", "72"]) == 0


def test_logupload_prefers_hexopgg_log(tmp_path):
    (tmp_path / "hexopgg.log").write_text("hex-line\n", encoding="utf-8")
    (tmp_path / "aramhex.log").write_text("old-line\n", encoding="utf-8")
    assert b"hex-line" in logupload._read_recent(tmp_path, 4096)
