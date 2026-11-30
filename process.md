# 任务交接：Minecraft 本地启动器 + 下载器 + 内容中心

- **更新时间**：2026-11-30（Asia/Shanghai）
- **当前版本**：`0.8.0`（唯一版本号来源：`mc_launcher/__init__.py` 的 `APP_VERSION`；`0.9.0` 发版待确认合并后切）
- **当前模式**：单代理 A（Antigravity 独立，2026-11-29 起；`main` 基线 HEAD：`bfd132e`；当前待评审分支：`solo/ui-modernize`）
- **发布包**：`release\MinecraftLauncher-0.8.0-win64.zip`（13,725,575 字节 / 1008 条目；SHA-256 `FBB74F312756789F1DE2686C47F9187DA5CBDA4345096D4D08B0B8ADC925B787`）
- **工作区与仓库**：`F:\project\mclunch` | <https://github.com/canmengG/cmmcluncher>（`main`）
- **测试游戏目录**：`F:\game\minecraft\mc\.minecraft`（本机验收目录，用户授权修改）
- **当前结论**：**240 个单元/UI 冒烟/安全测试通过**，`compileall`、`ci.ps1` 与 `build.ps1 -NoZip` exe 冒烟（`Minecraft Launcher 0.8.0`）通过；UI 已完成 CustomTkinter 现代化改版（`solo/ui-modernize`），待用户评审合入 `main` 并发布 `0.9.0`。

> **说明**：本文件已精简至 `< 250` 行，可直接整文件读取；0.1.x–0.8.0 的详尽实现说明、安全设计详述、历史问题清单与逐版本回归记录已无损归档至 [docs/history.md](docs/history.md)。本机私有交接见 `HANDOFF.local.md`（已 gitignore）。

---

## 0. 阶段规则与运行模式

### 0.1 阶段执行口径（单代理 A 默认）

- **开始前**：写清目标、非目标、涉及文件、验收命令；一次只做一个可评审增量，不无限扩 scope。
- **分支纪律**：从 `main` 开 `solo/<主题>` 分支；完成并跑通测试后推送 `solo/<主题>`，合并与发版由用户确认后再合入 `main`。
- **停止与收尾触发**：阶段目标达成；测试/文档/发布包出现不一致；上下文接近上限（`/context`）或需要换会话。
- **收尾必做**：
  1. `powershell -NoProfile -ExecutionPolicy Bypass -File .\ci.ps1`（含 `unittest`、`compileall`、`scripts/preflight.ps1`）全部通过；
  2. 同步 `README.md`（若影响用户行为）与本文件状态/下一步；
  3. **发版门禁**：改 `APP_VERSION` → 更新 `README.md` → `ci.ps1` → `build.ps1` → 回写大小/SHA-256 到本文件与 `AGENTS.md` → `scripts/preflight.ps1 -Release`（校验包内 `README.md` 一致性 + SHA-256 + exe 冒烟）→ 提交推送。

### 0.2 运行模式切换

| 模式 | 说明 | 切换条件 |
|---|---|---|
| **单代理 A（当前）** | Antigravity 独立规划、实现、测试、提分支 | 工作树干净、测试通过、记录模式与 HEAD |
| 协作 / 单代理 B | 三方圆桌（`collab/` 任务卡）或 DeepSeek 独立 | 同上，详见 [AGENTS.md](AGENTS.md) 附录 |

### 0.3 新对话接手步骤

1. 整文件读取本文件与 [AGENTS.md](AGENTS.md)（本机私有信息另见 `HANDOFF.local.md`）。
2. 运行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\ci.ps1` 确认基线（**240 通过** + `compileall` + `preflight`）。
3. 如需复核实机/CLI 基线，可用：
   - `py .\launcher.py --version` / `--account-info`
   - `py .\launcher.py --game-dir "F:\game\minecraft\mc\.minecraft" --verify 1.20.1`
   - `py .\launcher.py --content-search jei --content-type mod --content-game-version 1.20.1 --content-loader fabric --content-limit 3`

---

## 1. 当前能力与基线

| 版本阶段 | 状态 | 核心能力摘要 |
|---|---|---|
| 0.1.x–0.3.x | 完成 | 本地启动、版本继承/隔离、安全 HTTP（HTTPS/允许列表/重定向/SSRF/SHA-1）、原版/Fabric/Forge、版本管理、缓存清理、大文件 4 段并发与续传 |
| 0.4.0 | 完成 | Mojang Java 运行时清单/组件管理、确认后下载、零字节修复、Fabric Meta 官方+镜像并发 |
| 0.5.x | 完成 | Modrinth/CurseForge(可选 Key) 内容下载、`.mrpack` 可启动整合包、直接 `versions/<实例>/` 布局、全下载分段与暂停/取消清理 |
| 0.6.x | 完成 | NeoForge（legacy+现代）/Quilt 自动安装、下载队列 + 目标文件锁、内容页 `base_game_version` 修复、加载器镜像允许列表、带 `inheritsFrom` 默认隔离 |
| 0.7.0 | 完成 | 微软 OAuth 设备代码登录 + DPAPI 加密 `account.dat`（allowlist 已批，实网启动/正版服通过）、GitHub Actions CI + `ci.ps1` |
| 0.8.0 | 完成 | 下载队列持久化（`queue.json` 原子落盘/重启暂停恢复/`全部继续`/4 类任务安全重校验）、CurseForge `manifest.json` 本地整合包导入（含手动清单回退） |

- **测试基线**：**240 个单元测试通过**（含 `tests/test_ui_smoke.py` 4 项），`compileall` 通过；`scripts/preflight.ps1` 通过，GUI 层使用 `requirements.txt` 固定的 `customtkinter==5.2.2`（`core/` 与 CLI 保持 100% 纯标准库）。
- **环境要点**：`py` 3.13.9；打包用 `.venv\Scripts\python.exe`（PyInstaller 6.22.3 + `--collect-data customtkinter`）；本地另有 Java 8/11/17/22/23/27；公开仓库 remote 为 SSH。

---

## 2. 交付物与关键路径

- **发布包**：`release\MinecraftLauncher-0.8.0-win64.zip`（13,725,575 字节 / 1008 条目；SHA-256 `FBB74F312756789F1DE2686C47F9187DA5CBDA4345096D4D08B0B8ADC925B787`；onedir 须保留 `_internal/`）；旧版 zip 保留在 `release/`。
- **代码地图**：
  - 入口与 UI：`launcher.py`、`mc_launcher/__init__.py`、`mc_launcher/ui/`（`theme.py`、`window.py`、`pages/`、`dialogs/`）、兼容门面 `mc_launcher/app.py` / `mc_launcher/content_tab.py`、`mc_launcher/launcher.py`（CLI）
  - 依赖与打包：`requirements.txt`（`customtkinter==5.2.2`，仅 GUI 层）、`requirements-dev.txt`
  - 核心层（纯标准库）：`mc_launcher/core/`（`msauth`、`secure_store`、`net`、`install`、`loaders`、`modpack`、`content`、`taskqueue`、`launch`、`version`、`version_admin`、`java`、`java_runtime`、`cache`、`mirrors`、`settings`、`paths`、`safety`、`storage`、`manifest`、`models`、`errors`）
  - 测试与脚本：`tests/`（含 `test_ui_smoke.py`；`manual_download_check.py` 不被自动收集）、`ci.ps1`、`build.ps1`、`scripts/preflight.ps1`、`.github/workflows/ci.yml`
- **本机数据（不入库）**：`%APPDATA%\MinecraftLauncher\`（`config.json`、`account.dat`、`queue.json`、`cache/`、`logs/`）、`%LOCALAPPDATA%\MinecraftLauncher\installers\`、`HANDOFF.local.md`。

---

## 3. 已知限制与下一步

### 已知限制
- **Java `lzma` 暂未启用**：当前仅用 `raw`（Java 8 实测收益大，后续可按需启用并保留 `raw` 回退）。
- **平台范围**：仅支持并实测 Windows 10/11 64 位，Linux/macOS 未适配。
- **CurseForge 实网验收**：搜索/文件/`manifest.json` 批量解析均已实现并通过离线 fixture 测试，因无真实 API Key 尚未做完整实网验收。
- **加载器与整合包边界**：Forge 旧版本/Java 8 未完整实网；NeoForge/Quilt 整合包仅加载器安装与 fixture 验证；NeoForge 在无 `.sha1` 镜像下回退结构校验。
- **下载队列边界**：持久化仅限单实例生效，不跨多进程共享，不保存已结束历史记录。

### 下一步计划
1. **Stage 1（`solo/ai-workflow` → 已合入 `main` `bfd132e`）**：工作流文档瘦身归档与 `scripts/preflight.ps1` 已合入 `main`。
2. **Stage 2（`solo/ui-modernize` → 待用户评审合入 `main` 并发布 `0.9.0`）**：
   - 已完成 CustomTkinter (`5.2.2`) UI 改版：左侧导航（启动 / 下载 / 内容 / 队列+实时角标）、深浅色/跟随系统主题切换、底部可折叠统一日志抽屉、6 个弹窗现代化、`mc_launcher/ui/` 模块拆分与兼容门面、`tests/test_ui_smoke.py`（4 项）、5 张脱敏截图刷新与 exe 冒烟验证。
   - **待用户确认**：合入 `main` 后按发版门禁升版本至 `0.9.0`、同步 `README.md`、执行 `build.ps1` 与 `preflight.ps1 -Release` 并推送 `main`。
3. **远期候选**：Java `lzma` 压缩下载、Linux/macOS、Forge 旧版本/Java 8 实网、CurseForge 有 Key 实网验收。

---

## 4. 最近交接记录

- **2026-11-30 `solo/ui-modernize`**：引入 `requirements.txt`（`customtkinter==5.2.2`，仅 GUI）并将 `app.py`/`content_tab.py` 拆分为 `mc_launcher/ui/`（保留兼容门面，修复 NeoForge/Quilt 加载器配置回显、下载页按钮拥挤与 `CTk.withdraw()` 阻塞窗口显示问题）；新增 `tests/test_ui_smoke.py`，刷新 5 张脱敏截图（`ui.png`、`download-tab.png`、`content-tab.png`、`queue-page.png`、`ms-login.png`），240 项测试、`ci.ps1` 与 `build.ps1 -NoZip` exe 冒烟通过，待用户确认合并 `main` 与发版 `0.9.0`。
- **2026-11-29 `solo/ai-workflow`（`bfd132e`）**：将历史详情（§3–§7）无损归档至 [docs/history.md](docs/history.md)，`process.md` 瘦身至 `< 250` 行；重构 `AGENTS.md` 以单代理 A 为主流程；新增 `scripts/preflight.ps1` 并接入 `ci.ps1`，实测覆盖 0.8.0 密钥扫描、版本号一致性、包内 README 校验与 exe 标题冒烟。
- **2026-11-29 `0.8.0` 发布（`fc99394`）**：合并 `solo/queue-persistence`（`6700c70`）与 `solo/curseforge-modpack`（`56dea2c`），`APP_VERSION` 升至 `0.8.0`，236 测试与 `ci.ps1` 通过，构建 `release\MinecraftLauncher-0.8.0-win64.zip`（13,725,575 字节 / 1008 条目，SHA-256 `FBB74F31...`），exe 冒烟标题 `Minecraft Launcher 0.8.0`。
- **2026-11-03 `0.7.0` 发布（`2f92574`）**：Mojang allowlist 获批，微软登录与 1.20.1 正版服验收通过，CI 接入。更早记录见 [docs/history.md](docs/history.md)。
