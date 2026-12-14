"""生成 HexOPGG 全新应用图标：深海翡翠蓝黑六边形底座 + 流光青金双层棱彩晶核。"""

from __future__ import annotations

import math
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT_ICO = ROOT / "packaging" / "hexopgg.ico"
OUT_PNG = ROOT / "lolhex" / "ui" / "icon.png"


def _hex_pts(cx: float, cy: float, r: float, rot_deg: float = -90.0) -> list[tuple[float, float]]:
    return [
        (cx + r * math.cos(math.radians(rot_deg + 60 * i)),
         cy + r * math.sin(math.radians(rot_deg + 60 * i)))
        for i in range(6)
    ]


def render_icon(size: int = 512) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")
    cx = cy = size / 2.0

    # 外层深靛青六边形徽章底板
    outer = _hex_pts(cx, cy, size * 0.46)
    draw.polygon(outer, fill=(13, 25, 42, 255))

    # 翡翠青渐变感外框
    rim = _hex_pts(cx, cy, size * 0.44)
    draw.line([*rim, rim[0]], fill=(34, 211, 238, 255), width=max(2, round(size * 0.036)), joint="curve")

    # 中层暗海蓝内衬
    inner_bg = _hex_pts(cx, cy, size * 0.375)
    draw.polygon(inner_bg, fill=(18, 39, 62, 255))

    # 金色海克斯内框
    gold_ring = _hex_pts(cx, cy, size * 0.335)
    draw.line([*gold_ring, gold_ring[0]], fill=(245, 196, 81, 235), width=max(1, round(size * 0.018)), joint="curve")

    # 内部多面晶核（OP.GG 青 + 棱彩金双翼）
    core_top = [
        (cx, cy - size * 0.22),
        (cx + size * 0.19, cy - size * 0.06),
        (cx, cy + size * 0.04),
        (cx - size * 0.19, cy - size * 0.06),
    ]
    draw.polygon(core_top, fill=(56, 232, 216, 255))

    core_left = [
        (cx - size * 0.19, cy - size * 0.06),
        (cx, cy + size * 0.04),
        (cx, cy + size * 0.23),
        (cx - size * 0.15, cy + size * 0.10),
    ]
    draw.polygon(core_left, fill=(14, 165, 233, 255))

    core_right = [
        (cx + size * 0.19, cy - size * 0.06),
        (cx + size * 0.15, cy + size * 0.10),
        (cx, cy + size * 0.23),
        (cx, cy + size * 0.04),
    ]
    draw.polygon(core_right, fill=(245, 180, 52, 255))

    # 中心亮白星芒（代表 Hex 强化棱彩高光）
    star_r = size * 0.075
    star_i = size * 0.022
    star = [
        (cx, cy - star_r),
        (cx + star_i, cy - star_i),
        (cx + star_r, cy),
        (cx + star_i, cy + star_i),
        (cx, cy + star_r),
        (cx - star_i, cy + star_i),
        (cx - star_r, cy),
        (cx - star_i, cy - star_i),
    ]
    draw.polygon(star, fill=(255, 252, 240, 245))
    return img


def main() -> None:
    hi = render_icon(512)
    sizes = [16, 24, 32, 48, 64, 128, 256]
    icons = [hi.resize((s, s), Image.Resampling.LANCZOS) for s in sizes]
    OUT_ICO.parent.mkdir(parents=True, exist_ok=True)
    icons[-1].save(OUT_ICO, format="ICO", sizes=[(s, s) for s in sizes])

    OUT_PNG.parent.mkdir(parents=True, exist_ok=True)
    hi.resize((256, 256), Image.Resampling.LANCZOS).save(OUT_PNG, format="PNG")
    print(f"Generated {OUT_ICO} and {OUT_PNG}")


if __name__ == "__main__":
    main()
