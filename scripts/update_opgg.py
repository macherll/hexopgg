"""从 OP.GG 抓取全英雄海克斯大乱斗数据，写入 lolhex/data/opgg_bundled/opgg_data.json.gz 与 meta.json。

用法：
    python scripts/update_opgg.py
    python scripts/update_opgg.py --no-builds   # 只抓海克斯数据（更快）
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lolhex.data.opgg import (  # noqa: E402
    BUNDLED_OPGG_DIR,
    OPGG_BASE,
    OPGG_DATA_FILE,
    OPGG_DATA_GZ_FILE,
    _extract_patch,
    _fetch_html,
    _make_session,
    fetch_full_dataset,
    load_dataset,
    read_meta,
    save_dataset,
    validate_dataset,
)


def _ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _remote_patch(timeout: float = 15.0) -> str:
    try:
        with _make_session() as s:
            return _extract_patch(_fetch_html(s, OPGG_BASE, timeout=timeout, retries=1)) or ""
    except Exception:
        return ""


def main(argv=None) -> int:
    _ensure_utf8_stdio()
    ap = argparse.ArgumentParser(description="从 OP.GG 同步海克斯大乱斗内置数据")
    ap.add_argument("--out", type=Path, default=BUNDLED_OPGG_DIR, help="输出目录（默认 lolhex/data/opgg_bundled）")
    ap.add_argument("--workers", type=int, default=10, help="并发线程数")
    ap.add_argument("--no-builds", action="store_true", help="跳过出装页抓取，只抓海克斯数据")
    ap.add_argument("--no-extras", action="store_true", help="跳过补充数据源（aramgg 高胜率散件/组合 + hhaef 多流派攻略）")
    ap.add_argument("--require-extras", action="store_true", help="要求补充数据（aramgg/hhaef）必须抓取成功，否则报错退出")
    ap.add_argument("--if-needed", action="store_true", help="仅当 OP.GG 出现新版本或本地数据超过 --min-age-hours 时才重抓")
    ap.add_argument("--min-age-hours", type=float, default=72.0, help="配合 --if-needed：同版本下距上次抓取不足该小时数则跳过")
    ap.add_argument("--keep-plain", action="store_true", help="同时保留未压缩的 opgg_data.json（默认只保留压缩包）")
    args = ap.parse_args(argv)

    out_dir = args.out.parent if args.out.suffix in (".json", ".gz") else args.out
    if args.if_needed:
        meta = read_meta(out_dir)
        if meta and (out_dir / OPGG_DATA_GZ_FILE).is_file():
            age_h = (time.time() - float(meta.get("fetched_ts") or 0)) / 3600.0
            remote_p = _remote_patch()
            local_p = str(meta.get("patch") or "")
            if remote_p and remote_p == local_p and age_h < max(0.0, args.min_age_hours):
                print(
                    f"跳过抓取：OP.GG 仍为 {local_p} 版本且本地数据仅 {age_h:.1f} 小时前更新"
                    f"（阈值 {args.min_age_hours:.1f}h）。"
                )
                return 0

    existing = load_dataset(out_dir)
    fallback_extras = (existing or {}).get("extras") if not args.require_extras else None

    t0 = time.monotonic()
    last_print = [0]
    print_lock = threading.Lock()

    def on_progress(done: int, total: int) -> None:
        with print_lock:
            if done == total or done - last_print[0] >= 25:
                last_print[0] = done
                print(f"进度：{done}/{total}", flush=True)

    data = fetch_full_dataset(
        include_builds=not args.no_builds,
        include_extras=not args.no_extras,
        require_extras=args.require_extras and not args.no_extras,
        fallback_extras=fallback_extras,
        max_workers=max(1, args.workers),
        progress=on_progress,
    )
    validate_dataset(data)
    meta = save_dataset(out_dir, data, write_plain=args.keep_plain)
    if not args.keep_plain:
        plain = out_dir / OPGG_DATA_FILE
        if plain.is_file():
            plain.unlink()
    elapsed = time.monotonic() - t0
    size_kb = meta["size"] / 1024
    ex = data.get("extras") or {}
    ex_tail = (f" · 补充装备 {len(ex.get('hero_items') or {})} 英雄 / "
               f"组合 {len(ex.get('hero_combos') or {})} / 攻略 {len(ex.get('hero_guides') or {})}") if ex else ""
    print(
        f"完成：{data['patch']} 版本 · {len(data['heroes'])} 英雄 · "
        f"{len(data['global_augments'])} 全局海克斯 · {len(data['hero_builds'])} 出装{ex_tail} "
        f"({size_kb:.1f} KB gz, {elapsed:.1f}s) -> {out_dir / OPGG_DATA_GZ_FILE}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
