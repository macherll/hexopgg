@echo off
chcp 65001 >nul
setlocal
set PYTHONUTF8=1
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [HexOPGG] 正在创建 Python 虚拟环境...
    python -m venv .venv
    if errorlevel 1 (
        echo [HexOPGG] 创建虚拟环境失败，请先安装 Python 3.12+ 并勾选 Add Python to PATH。
        pause
        exit /b 1
    )
)

echo [HexOPGG] 正在检查依赖...
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt
if errorlevel 1 (
    echo [HexOPGG] 依赖安装失败，请检查网络连接或 pip 源配置。
    pause
    exit /b 1
)

if not exist "lolhex\data\opgg_bundled\opgg_data.json.gz" if not exist "lolhex\data\opgg_bundled\opgg_data.json" (
    echo [HexOPGG] 未检测到内置 OP.GG 数据，正在首次抓取...
    ".venv\Scripts\python.exe" scripts\update_opgg.py --workers 12
    if errorlevel 1 (
        echo [HexOPGG] OP.GG 数据抓取失败，将继续尝试启动...
    )
)

echo [HexOPGG] 正在启动 HexOPGG 海克斯大乱斗助手...
".venv\Scripts\pythonw.exe" -m lolhex
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m lolhex
)
endlocal
