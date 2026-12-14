@echo off
chcp 65001 >nul
setlocal
set PYTHONUTF8=1
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [HexOPGG] 正在创建 Python 虚拟环境...
    python -m venv .venv
    if errorlevel 1 (
        echo [HexOPGG] 创建虚拟环境失败，请确认已安装 Python 3.12+。
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" -m pip install -q requests
echo [HexOPGG] 正在从 OP.GG 同步全英雄海克斯梯队、表现分与出装数据...
".venv\Scripts\python.exe" scripts\update_opgg.py --workers 12
if errorlevel 1 (
    echo [HexOPGG] 同步失败，请检查网络或代理设置后重试。
    pause
    exit /b 1
)

echo [HexOPGG] OP.GG 数据同步完成！
pause
endlocal
