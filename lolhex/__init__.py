"""HexOPGG 海克斯大乱斗助手（OP.GG 数据版）：纯截屏识别 + OP.GG 实时数据。

基于 MIT 开源项目 czgreat/aramhex 改造，数据源切换为 OP.GG ARAM: Mayhem。
"""

import os as _os
from pathlib import Path as _Path

__version__ = "1.1.0"
try:
    from ._build import TEST_TAG as _TEST_TAG
    __version__ += f"-{_TEST_TAG}"
except ImportError:
    pass

_CA = _Path(__file__).resolve().parent / "data" / "cacert.pem"
if _CA.is_file():
    _os.environ.setdefault("REQUESTS_CA_BUNDLE", str(_CA))

BETA = False
APP_NAME = "HexOPGG 海克斯大乱斗助手"

GITHUB_REPO = "macherll/hexopgg"
DATA_REPO = "macherll/hexopgg"
HOMEPAGE = f"https://github.com/{GITHUB_REPO}"
RELEASES_PAGE = f"{HOMEPAGE}/releases"
DATA_HOMEPAGE = "https://op.gg/zh-cn/lol/modes/aram-mayhem"
