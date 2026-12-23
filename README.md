# HexOPGG 海克斯大乱斗助手

基于 [czgreat/aramhex](https://github.com/czgreat/aramhex)（MIT）二次开发的英雄联盟「海克斯大乱斗（ARAM: Mayhem）」桌面助手，将海克斯梯队、表现分、选取率与出装/加点数据源切换为 **[OP.GG](https://op.gg/zh-cn/lol/modes/aram-mayhem)** 实时官方页面数据。

> **安全机制**：沿用纯桌面截图 + OCR 文字识别方案，**不连接游戏客户端 LCU 接口、不读取游戏内存、不注入进程、不模拟按键**，适用于国服与外服。

## 核心特性

- **OP.GG 实时数据 + 多流派/高胜率出装融合**：
  - 选英雄界面自动识别我方与备战席英雄，展示 OP.GG 英雄梯队（`T1`–`T5`）与全英雄排名（`#名次/总英雄`）。
  - 三选一 / 四选一海克斯弹窗出现时，直接在卡片上方或下方标注 OP.GG 梯队（`OP` / `T1`–`T5`）、表现分（`表现`）、选取率（`选取`）与同稀有度排名，并按梯队给出「首选 / 可选 / 可考虑刷新」建议（未识别英雄时自动回退至 OP.GG 全英雄榜）。
  - 五杀乐队强化技能（`Q / W / E / R`）实时给出 OP.GG 梯队与选取率参考。
  - 出装与加点面板同时整合：
    - **OP.GG 主流出装**：核心三件套、鞋子、出门装、召唤师技能与主副加点；
    - **高胜率散件 & 3 海克斯组合 TOP 5**（来源 `aramgg` 真实对局统计）：直观暴露非主流高胜率件（如塞拉斯的死亡之舞、无穷饥渴、毁坏仪式、吸蓝刀、暴食胫甲）与高胜率三卡组合；
    - **多流派 / 特色玩法卡片**（来源 `hks.hhaef.com` 攻略库）：按英雄展示 AD/AP 双路线与黑科技六神装（点击标题可直达完整图文攻略）。
- **一键同步与自动检查**：
  - 内置离线 OP.GG 数据包（开箱即用），主界面右上角和系统托盘均提供 **「同步 OP.GG 数据」** 按钮，并发抓取全部 170+ 英雄的最新梯队与出装；也可开启定时检查，仅当 OP.GG 更新版本后触发全量同步。
- **外服与自定义**：
  - 保留原项目的多语言识别支持、快捷键展开/收起浮窗、透明度切换、开机自启与单实例保护。

## 快速开始（Windows）

### 方式一：下载 GitHub Releases 打包版（推荐）

前往项目的 GitHub **Releases** 页面下载：
- **HexOPGG-Setup-x.y.z.exe**：安装版（含开始菜单与桌面快捷方式）
- **HexOPGG-Portable-x.y.z.zip**：绿色便携版（配置与缓存均保存在 `userdata\` 目录）

游戏内请务必将画面设为 **无边框（Borderless）** 或 **窗口化（Windowed）**，全屏独占模式下系统无法截取画面。

### 方式二：源码一键运行

需要 Windows 10/11 64 位与 Python 3.12+：

1. 双击运行 **`run_windows.bat`**（自动创建 `.venv` 虚拟环境、安装依赖并启动软件）。
2. 如需手动提前抓取最新 OP.GG 数据到内置目录，可双击 **`update_opgg.bat`** 或执行：
   ```powershell
   .venv\Scripts\python.exe scripts\update_opgg.py --workers 12
   ```

## 自动构建与发布（GitHub Actions）

仓库已包含完整 GitHub Actions 工作流（位于 `.github/workflows/`）：
- **`ci.yml`**：每次 `push` / `pull_request` 在 Windows 环境校验内置 OP.GG 数据并运行单元测试。
- **`release.yml`**：推送版本标签（如 `git tag v1.0.0 && git push --tags`）或在 Actions 页面手动触发 `workflow_dispatch`，自动从 OP.GG 抓取最新版本全量数据、运行测试、调用 PyInstaller + Inno Setup 打包 `HexOPGG-Setup-*.exe` 与 `HexOPGG-Portable-*.zip`，并自动发布到 GitHub Release（附带 `SHA256SUMS.txt`）。
- **`update-opgg-data.yml`**：支持手动或每日定时检查新版本，自动更新仓库内置的 `lolhex/data/opgg_bundled/opgg_data.json.gz` 与 `meta.json`。

## 数据说明与开源许可

- **开源代码**：沿用 [MIT License](LICENSE) 开源协议；依据原作者要求，本项目已完整更名为 **HexOPGG** 并更换应用图标（`packaging/hexopgg.ico` / `lolhex/ui/icon.png`）。第三方组件声明见 [NOTICE.md](NOTICE.md)。
- **数据来源**：海克斯梯队、表现分、选取率与出装数据来源于 [OP.GG 海克斯大乱斗模式页](https://op.gg/zh-cn/lol/modes/aram-mayhem)；英雄/海克斯/装备中文基础静态名与图标来自腾讯公开静态资源兜底表。由于 Riot 官方未开放全球服海克斯大乱斗胜率字段，本助手如实展示 OP.GG 梯队与表现分/选取率。

非官方工具，与 Riot Games、OP.GG 及腾讯无关。
