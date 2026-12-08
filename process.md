# 任务交接：Minecraft 本地启动器 + 下载器 + 内容中心

- **更新时间**：2026-12-08（Asia/Shanghai）
- **当前版本**：`0.14.1`（唯一版本号来源：`mc_launcher/__init__.py` 的 `APP_VERSION`）
- **当前模式**：单代理 A（Antigravity 独立，2026-11-29 起；`main` 已合入 `0.14.1` 两阶段增量并发布 `0.14.1`）
- **发布包**：`release\MinecraftLauncher-0.14.1-win64.zip`（21,340,511 字节 / 1021 条目；SHA-256 `0670797A411B37282513557B6B2432D4ECEB8602D42AAFA771C3768976EB3482`）
- **工作区与仓库**：`F:\project\mclunch` | <https://github.com/canmengG/cmmcluncher>（`main`）
- **测试游戏目录**：`F:\game\minecraft\mc\.minecraft`（本机验收目录，用户授权修改）
- **当前结论**：**295 个单元/UI 冒烟/安全测试通过**，`compileall`、`ruff`、`ci.ps1` 与 `scripts/preflight.ps1 -Release` 通过；`0.14.1` 已打包（构建期自动混淆注入 CurseForge API Key 并清理临时文件），包内 `README.md` 与仓库逐字节一致，exe 冒烟标题 `Minecraft Launcher 0.14.1` 正常。

> **说明**：本文件已精简至 `< 250` 行，可直接整文件读取；0.1.x–0.13.0 的详尽实现说明、安全设计详述、历史问题清单、逐版本回归记录及开发者参考（目录结构/CLI/源码构建）已无损归档至 [docs/history.md](docs/history.md)。本机私有交接见 `HANDOFF.local.md`（已 gitignore）。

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
2. 运行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\ci.ps1` 确认基线（**295 通过** + `compileall` + `ruff` + `preflight`）。
3. 如需复核实机/CLI 基线，可用：
   - `py .\launcher.py --version` / `--account-info` / `--check-update`
   - `py .\launcher.py --game-dir "F:\game\minecraft\mc\.minecraft" --verify 1.20.1`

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
| 0.9.0 | 完成 | CustomTkinter UI 现代化改版（左侧导航+队列页与角标、深浅色/跟随系统主题切换持久化、统一折叠日志抽屉、6 弹窗重设计、`mc_launcher/ui/` 模块化） |
| 0.10.0 | 完成 | 玩家体验深化：按版本独立配置与直连/强停、已安装内容管理与手动更新原子替换、崩溃自动诊断与脱敏 ZIP 导出 |
| 0.11.0 | 完成 | 下载与视觉提效：全链路实时下载速度与 ETA、内容页异步缩略图（`ICON_HOSTS` + 缓存清理 `icons` + GUI Pillow）、浅色模式全页巡检修复与脱敏代表截图 |
| 0.12.0 | 完成 | 工程稳固与只读更新提醒：`ruff`+`preflight`+`v*` Tag Draft 发版、`core/content/`/`ui/controllers/`/`content_page` 拆解、`UPDATE_HOSTS` 只读更新检查 + 24h 缓存 + `UpdateDialog` + CLI `--check-update` |
| 0.12.1 | 完成 | 全仓减法重构与交互收口：净删 3,146 行死代码/重复工具/遗留门面、GUI 下载统一收口 `TaskQueue`、移除 `JavaLinksDialog` 与 1,088 行重型重复 CLI（保留 CurseForge 与安全核心） |
| 0.13.0 | 完成 | 网络安全减法底座（去 DNS/公网 IP 误杀与 6 套 CDN 白名单、跨主机剥离敏感头）、下载页「多线程下载 (1–16)」合并与 UI 干净化、Java 单次确认、CurseForge 构建期混淆注入与完整实网验收 |
| 0.14.0 | 完成 | 独立「设置」页（启动设置 + 下载设置）、Windows `ctypes` 物理内存探测与 4 套场景预设（含 Java `< 21` ZGC 安全回退与 512 MB 对齐自适应建议内存）、Modrinth/CurseForge 双源 3 层递归前置依赖解析（自动免弹窗批量入队 + 「自定义安装…」逐项勾选与换版本） |
| 0.14.1 | 完成 | 5 项 GC 预设改名（兼容旧配置）、文档化 Win32 免 UAC 物理内存整理（启动前自动整理 + 设置页「立即优化内存」）与可用内存软预留修正；精简启动页为 1 行只读摘要（仅 Java 异常时高亮并显示快捷跳转），设置页合并自动/手动 Java、默认开启版本隔离与内存优化 |

- **测试基线**：**295 个单元测试通过**，`compileall` 与 `ruff check` 通过；`scripts/preflight.ps1` 通过，GUI 层使用 `requirements.txt` 固定的 `customtkinter==5.2.2` 与 `pillow==12.0.0`（`core/` 与 CLI 保持 100% 纯标准库）。
- **环境要点**：`py` 3.13.9；打包用 `.venv\Scripts\python.exe`（PyInstaller 6.22.3 + `--collect-data customtkinter`）；本地另有 Java 8/11/17/22/23/27；公开仓库 remote 为 SSH。

---

## 2. 交付物与关键路径

- **发布包**：`release\MinecraftLauncher-0.14.1-win64.zip`（21,340,511 字节 / 1021 条目；SHA-256 `0670797A411B37282513557B6B2432D4ECEB8602D42AAFA771C3768976EB3482`；onedir 须保留 `_internal/`）；旧版 zip 保留在 `release/`。
- **代码地图**：
  - 入口与 UI：`launcher.py`、`mc_launcher/__init__.py`、`mc_launcher/ui/`（`theme.py`、`window.py`、`icon_loader.py`、`controllers/`、`pages/`、`dialogs/`）、`mc_launcher/launcher.py`（精简核心 CLI）
  - 依赖与打包：`requirements.txt`（`customtkinter==5.2.2`、`pillow==12.0.0`，仅 GUI 层）、`requirements-dev.txt`（`pyinstaller==6.22.3`、`ruff==0.12.0`）、`pyproject.toml`
  - 核心层（纯标准库）：`mc_launcher/core/`（`msauth`、`secure_store`、`net`、`install`、`loaders`、`modpack`、`content/`、`icons`、`installed`、`diagnostics`、`taskqueue`、`profiles`、`launch`、`version`、`version_admin`、`java`、`java_runtime`、`cache`、`mirrors`、`settings`、`updates`、`paths`、`safety`、`storage`、`manifest`、`models`、`errors`）
  - 测试与脚本：`tests/`（含 `test_updates.py`、`test_speed_eta.py`、`test_icons.py`、`test_profiles.py`、`test_installed.py`、`test_diagnostics.py`、`test_ui_smoke.py`；`manual_download_check.py` 不被自动收集）、`ci.ps1`、`build.ps1`、`scripts/preflight.ps1`、`.github/workflows/ci.yml`、`.github/workflows/release.yml`
- **本机数据（不入库）**：`%APPDATA%\MinecraftLauncher\`（`config.json`、`account.dat`、`queue.json`、`cache/`、`logs/`）、`%LOCALAPPDATA%\MinecraftLauncher\installers\`、`HANDOFF.local.md`。

---

## 3. 已知限制与下一步

### 已知限制
- **Java 运行时下载压缩暂不启用**：当前仅用 `raw`，已移入下方 Backlog 按触发条件评估（不再直接规划 `lzma`）。
- **平台范围**：仅支持并实测 Windows 10/11 64 位，Linux/macOS 未适配。
- **CurseForge 实网验收（0.13.0 已完成）**：已完成分类/搜索/版本/整合包 `POST /mods/files` 批量解析/图标/Mod SHA-1 下载全链路实网验收；官方发布包通过构建期随机掩码混淆内置 Key（源码运行需自备 `.env.local` 或环境变量）。
- **加载器与整合包边界**：Forge 旧版本/Java 8 未完整实网；NeoForge/Quilt 整合包仅加载器安装与 fixture 验证；NeoForge 在无 `.sha1` 镜像下回退结构校验。
- **下载队列边界**：持久化仅限单实例生效，不跨多进程共享，不保存已结束历史记录。

### 下一步计划
1. **远期候选（`0.15.0` / `1.0.0`）**：多账户切换、实例导出 `.mrpack`、Linux/macOS、Forge 旧版本实网验收。

### Backlog（触发式评估）
- **下载体积/压缩优化（不直接上 `lzma`）**：仅当满足以下条件之一再重新评估，届时**优先评估 `zstd` 或 HTTP 层压缩，而不是直接上 `lzma`**：
  - Java 运行时 / 整合包下载体积成为主要用户投诉；
  - 带宽成本或弱网用户占比明显上升；
  - 有明确数据证明现有下载方式是瓶颈。

---

## 4. 最近交接记录

- **2026-12-08 `0.14.1` 发布**：快进合并 2 个增量（`solo/gc-presets-mem-opt` `f253f7e`、`solo/launch-settings-merge` `04bd83e`），`APP_VERSION` 升至 `0.14.1`，同步 `README.md`、`docs/security.md`、`docs/history.md`、`AGENTS.md` 与 `process.md`；295 测试、`ruff check`、`ci.ps1` 与 `scripts/preflight.ps1 -Release` 通过，构建 `release\MinecraftLauncher-0.14.1-win64.zip`（21,340,511 字节 / 1021 条目，SHA-256 `0670797A411B37282513557B6B2432D4ECEB8602D42AAFA771C3768976EB3482`），exe 冒烟标题 `Minecraft Launcher 0.14.1`，并推送 `main` 与 `v0.14.1` Tag。
  - 增量 1（`solo/gc-presets-mem-opt`）：`core/profiles.py` 升级 5 项 GC 预设（`g1gc`/`g1gc_aikar`/`zgc`/`parallel`/`custom`，兼容旧 `balanced`/`modpack`/`lightweight`）并扩展 `GlobalLaunchSettings.memory_optimize_on_launch`；`core/memory.py` 新增纯标准库文档化 Win32 免 UAC 工作集整理 `optimize_system_memory` 与 `MemoryOptimizationResult`，修正 `available_reserve_mb` 软预留阶梯（≤8 GB 留 1536 MB、>8 GB 留 2048 MB）；`core/settings.py` 持久化 `memory_optimize_on_launch` 与 `auto_java`（兼容 `java_manual`）；扩充 `tests/test_memory_presets.py`（`ci.ps1` 294 测试全绿）。
  - 增量 2（`solo/launch-settings-merge`）：精简 `LaunchPage` 移除旧运行环境控件，保留目录/版本、账户与极简 1 行只读环境摘要（仅 Java 异常时高亮并展示「前往设置 / 获取 Java…」）；`SettingsPage` 改名「GC 预设」5 项并合入「自动选择 Java + 已检测下拉/浏览/重新检测/获取 Java…」、默认开启且不随切原版自动取消的「版本隔离 + 实际游戏目录」及「立即优化内存 / 启动前自动整理系统内存」双触发；`LaunchControllerMixin` 启动前执行物理内存整理后重算自动内存并输出日志；扩充 `tests/test_ui_smoke.py`（`ci.ps1` **295 测试**、`compileall`、`ruff` 与 `preflight` 全绿）。
- **2026-12-08 `0.14.0` 发布**：快进合并 3 个增量（`solo/launch-presets-memory` `34e0a99`、`solo/content-dependency-resolver` `bc44f32`、`solo/settings-page-ui` `cd34dce`），`APP_VERSION` 升至 `0.14.0`，同步 `README.md`、`docs/security.md`、`docs/history.md`、`AGENTS.md` 与 `process.md`；292 测试、`ruff check`、`ci.ps1` 与 `scripts/preflight.ps1 -Release` 通过，构建 `release\MinecraftLauncher-0.14.0-win64.zip`（21,329,431 字节 / 1021 条目，SHA-256 `B11320D08D9EDD3989016C4FB922880AA98C1456F0753856DFE6A3863B1A9328`），exe 冒烟标题 `Minecraft Launcher 0.14.0`，并推送 `main` 与 `v0.14.0` Tag。
  - 增量 1（`solo/launch-presets-memory`）：新增纯标准库 `core/memory.py`（`ctypes` `GlobalMemoryStatusEx` 探测总/可用内存、512 MB 对齐与 1024–12288 MB 自适应建议内存、系统余量保护与高内存黄字提醒）；扩展 `core/profiles.py`（`LAUNCH_PRESETS` 4 预设 + `custom`、`GlobalLaunchSettings`、Java `< 21` 选 ZGC 自动回退 G1GC、`单版本 > 全局 > 默认` 合并）与 `core/settings.py` 持久化；新增 `tests/test_memory_presets.py`（8 项测试）。
  - 增量 2（`solo/content-dependency-resolver`）：新增纯标准库 `core/content/dependencies.py`（Modrinth/CurseForge 双源 3 层递归解析、`DependencyPolicy`、防环与节点上限、`read_content_sidecar` 已安装跳过、`embedded` 跳过、`incompatible` 提醒与缺版本/URL/SHA-1 优雅降级）、补充 `ModrinthSource.version()` 与 `core/settings.py` 依赖策略持久化；新增 `tests/test_dependencies.py`（6 项测试）。
  - 增量 3（`solo/settings-page-ui`）：侧边栏新增第 5 页 `SettingsPage`（启动设置 + 下载设置，多线程与下载页同步）、新增 `DependencyInstallDialog`（逐项勾选与单前置版本切换）、`LaunchPage` / `LaunchControllerMixin` 联动自动内存与预设启动、`ContentPage` / `ContentInstallMixin` 支持自动免弹窗批量入队与「自定义安装…」；扩充 `tests/test_ui_smoke.py`；292 项测试、`compileall`、`ruff` 与 `preflight` 全绿。
- **2026-12-05 `0.13.0` 发布**：合并 3 个增量（`solo/net-security-slim` `af5cb20`、`solo/ui-download-polish` `94ad431`、`solo/curseforge-builtin` `adf42d7`），`APP_VERSION` 升至 `0.13.0` 并刷新 4 张脱敏截图；277 测试、`ruff check`、`ci.ps1` 与 `scripts/preflight.ps1 -Release` 通过，构建 `release\MinecraftLauncher-0.13.0-win64.zip`（21,279,005 字节 / 1021 条目，SHA-256 `AA128B2EC3BA72FCA6591447EB9C48B6F13A4897A8C5F6105A0041FC960A0854`），exe 冒烟标题 `Minecraft Launcher 0.13.0`；完成 CurseForge 分类/搜索/版本/整合包批量解析/图标/JEI Mod SHA-1 实网验收。
- **2026-12-05 `solo/curseforge-builtin`（0.13.0 增量 3：CurseForge 构建期混淆注入与 UI 收口）**：新增纯标准库 `core/cf_key.py`（随机掩码 SHA-256 计数流 XOR 混淆 + `explicit > env > _cf_builtin > .env.local` 优先级解析 + `--emit-builtin` / `--clean-builtin`）；接入 `build.ps1`（构建前注入 + `--hidden-import` + `finally` 清理）、`.github/workflows/release.yml`（`CURSEFORGE_API_KEY` Secret）、`.gitignore` 与 `scripts/preflight.ps1`（禁入库 `.env.local`/`_cf_builtin.py` + bcrypt Key 防泄露扫描）；删除 `CurseForgeKeyDialog` 与内容页「CurseForge Key…」按钮，并将内置 Key 加入崩溃诊断脱敏清单；新增 `tests/test_cf_key.py`（5 项测试）。
- **2026-12-05 `solo/ui-download-polish`（0.13.0 增量 2：多线程合并 + UI 干净化 + Java 单次确认）**：下载页将「文件并发」与「大文件分段」合并为单一步进器「多线程下载」（1–16，默认 8；1 关闭分段，>1 自动推导 `segments=min(4, N)`，`taskqueue.py` 并发上限同步放宽至 16）；清理 5 处冗余解释文案与内容页筛选卡底部提示（侧边栏顶部改简洁 `v<版本>`、删底部 `SHA-1 · 主机白名单`、删下载页源说明与安全横幅、删内容页顶栏提示与队列页副标题）；简化 `JavaRuntimeDialog` 去掉强制复选框改为单次汇总弹窗确认；补充 `tests/test_ui_smoke.py` 断言。
- **2026-12-05 `solo/net-security-slim`（0.13.0 增量 1：网络安全减法底座）**：删除 `core/net.py` 中的 DNS 预解析/公网 IP 检查/`_dns_cache`（修复 Clash FakeIP/TUN 代理误杀）；移除普通下载与图标的 6 套 CDN 域名白名单、`strict_redirects` 与 `mirrors.loader_allowed_hosts` 补丁，仅保留最小凭据/更新白名单（`AUTH_HOSTS`、`CURSEFORGE_API_HOSTS`、`UPDATE_HOSTS`）；收敛单一 `validate_url`（支持非标 HTTPS 端口），并在 `SafeRedirectHandler` 新增跨主机重定向自动剥离 `Authorization`/`x-api-key`；同步全部调用点、测试、`AGENTS.md` 与 `docs/security.md`。
- **2026-12-01 `solo/readme-player-docs`（纯文档改版，暂未重打 0.12.1 发布包）**：将 `README.md` 精简重写为极简玩家首页（仅保留简介、2×2 核心截图、下载与快速上手及文档跳转入口，对齐 `0.12.1` 实际行为）；新建 `docs/security.md` 集中说明安全、隐私与漏洞反馈；将原 `README.md` 中 `0.9.0–0.12.1` 变更、安全扩展、验证记录与修正后的 `0.12.1` 开发者参考无损归档至 `docs/history.md`；删除 `screenshots/` 中 6 张多余及旧版 Tkinter 截图。
- **2026-12-01 `0.12.1` 发布**：快进合并 `solo/subtraction-refactor`（`9c5cb99`，4 层减法重构 + 文档同步，净删 3,146 行、完整保留 CurseForge 在线 API / `manifest.json` 与 `tests/manual_download_check.py`），`APP_VERSION` 升至 `0.12.1`；272 测试、`ruff check`、`ci.ps1` 与 `scripts/preflight.ps1 -Release` 通过，构建 `release\MinecraftLauncher-0.12.1-win64.zip`（21,746,490 字节 / 1027 条目，SHA-256 `4F7A3075C46ECA313B81707CC989782DA4CE5DE9EF1896AAC9413CBEA4BDF605`），exe 冒烟标题 `Minecraft Launcher 0.12.1`，并推送 `v0.12.1` Tag 触发 Draft Release。
  - Tier 1（`e2a7b24`）：删除遗留原型 `minecraft_releases.py`、孤立 fixture `modrinth_search_datapack.json` 与 25 处零生产引用死代码/过期 API（`fetch_fabric_games`、`DownloadReport`、`download_and_install_modpack`、`build_content_plan_for_version` 等）。
  - Tier 2（`db2a691`）：移除 `mc_launcher/app.py` / `content_tab.py` 兼容门面、`core/content/__init__.py` 精简 63 个零外部引用导出；将 5 份 `_is_link_like`、`_remove_tree`/`_resolved`/`_clamp_int`、`_write_atomic`、`_unlink_quietly`、`file_matches`、弹窗 `_bring_front` 与 `_append_dl_log`/`_event_dl_log` 收敛至现有基础模块。
  - Tier 3（`cf3a63e`）：下载页与内容页的 GUI 安装通路统一收口至后台 `TaskQueue`（保留「检查完整性」页内执行），删除 ~720 行重复直装线程、进度/暂停/取消控件与旧“下载队列…”按钮。
  - Tier 4（`3c3658c`）：移除二级弹窗 `JavaLinksDialog`（`ui/dialogs/java_links.py` 与 `screenshots/java-links.png`，改为按钮直开 Adoptium 官网），裁剪 `mc_launcher/launcher.py` 中 1,088 行与 GUI 重叠的重型交互 CLI（内容/Java/缓存/已安装/版本删除），联动清理 `core/java_runtime.py` 的 `VENDOR_LINKS`/`manual_java_links`/`format_component_table`。
- **2026-12-01 `0.12.0` 发布**：快进合并 `solo/ci-ruff-release`（`a52bbc6`）、`solo/refactor-core-content`（`8a29e2f`）、`solo/refactor-ui-shell`（`370241c`）与 `solo/update-checker`（`8c598d6`），`APP_VERSION` 升至 `0.12.0`，同步更新 `README.md`；277 测试、`ruff check`、`ci.ps1` 与 `scripts/preflight.ps1 -Release` 通过，构建 `release\MinecraftLauncher-0.12.0-win64.zip`（21,832,495 字节 / 1028 条目，SHA-256 `A48C2139CDCAFDA2C5B4133A93930EF4557917D9959829E8D5C97CDBDADFDD7D`），exe 冒烟标题 `Minecraft Launcher 0.12.0`，并推送 `v0.12.0` Tag 触发 Draft Release。
  - 增量 1 `solo/ci-ruff-release`（`a52bbc6`）：接入 `ruff==0.12.0`（`pyproject.toml` `E/F/W` 忽略 `E501`，全仓 49 处告警清零）与 `scripts/preflight.ps1` 到 `ci.ps1` 和 `.github/workflows/ci.yml`；新增 `.github/workflows/release.yml`（`v*` Tag 自动门禁 + `build.ps1` + `SHA256SUMS.txt` + Draft Release）；修复 `tests/test_ui_smoke.py` 中 `JavaRuntimeDialog._load_catalog` 阻塞弹窗卡顿。
  - 增量 2A `solo/refactor-core-content`（`8a29e2f`）：将 `core/content.py`（3,053 行）拆解为纯标准库子包 `core/content/`（`models`/`sources`/`curseforge`/`installer`/`modpack_archive` + `__init__.py` 119 项兼容导出）；`test_ui_smoke.py` AST 纯标准库边界检查升级为 `.rglob("*.py")`。
  - 增量 2B `solo/refactor-ui-shell`（`370241c`）：将 `ui/window.py`（3,284 行）拆为 `ui/controllers/` 3 Mixin + 主壳，`ui/pages/content_page.py`（2,185 行）拆为 2 Mixin + 主页，全仓消除 2,000+ 行文件。
  - 增量 3 `solo/update-checker`（`8c598d6`）：新增 `UPDATE_HOSTS = {"api.github.com"}`、纯标准库 `core/updates.py`（24h 缓存、SemVer、URL 前缀校验、`draft`/`prerelease` 过滤）、`settings.py` 开关与跳过版本、`UpdateDialog`、侧边栏底部提示/2 秒静默检查、CLI `--check-update` 与 `tests/test_updates.py`。
- **2026-11-30 `0.11.0` 发布**：快进合并 `solo/download-speed-eta`（`fa8ee90`）、`solo/content-thumbnails`（`d64dec7`）与 `solo/light-theme-audit`（`277eada`），`APP_VERSION` 升至 `0.11.0`，同步更新 `README.md`；270 测试、`ci.ps1` 与 `scripts/preflight.ps1 -Release` 通过，构建 `release\MinecraftLauncher-0.11.0-win64.zip`（21,788,299 字节 / 1028 条目，SHA-256 `E0E5447DE10802DD0D566486D64CAF3C901416F4662A4E99718A6419BC31F145`），exe 冒烟标题 `Minecraft Launcher 0.11.0`。
- **2026-11-30 `solo/light-theme-audit`（0.11.0 增量 3，已合入 `main` `277eada`）**：巡检并修复浅色模式视觉问题（提升 `theme.py` 浅色 `ACCENT` 对比度、统一 `CTkSegmentedButton` 为 `ACCENT_SOFT`+`TEXT` 高对比、补齐 `CacheDialog.refresh_theme` 与 `window.py` 弹窗广播、收敛 `QueuePage` 列宽避免裁切及消除 `clam` Treeview 深色白边）；刷新 `screenshots/content-tab.png`、`queue-page.png` 并新增脱敏浅色代表图 `ui-light.png`、`content-light.png`；更新 `README.md` 与 `tests/test_ui_smoke.py` 双向主题切换测试。
- **2026-11-30 `solo/content-thumbnails`（0.11.0 增量 2，已合入 `main` `d64dec7`）**：新增纯标准库 `core/icons.py`（独立 `ICON_HOSTS` 白名单、2 MB 限流、PNG/JPEG/WebP/GIF 魔数校验、`cache/icons/` 50 MB / 500 张 / 30 天 TTL 缓存与 `core/cache.py` `icons` 分类清理）；GUI 层固定引入 `pillow==12.0.0`（`ui/icon_loader.py`，主线程创建 Tk 图像与像素炸弹防护，缺失时降级占位图），内容页列表（24×24）与详情卡片（56×56）异步加载；新增 `tests/test_icons.py` 并扩展 AST 边界校验禁 `core/` 与 CLI 导入 `PIL`。
- **2026-11-30 `solo/download-speed-eta`（0.11.0 增量 1，已合入 `main` `fa8ee90`）**：在 `core/net.py` 新增纯标准库 `SpeedTracker` / `SpeedMetrics` / `format_speed` / `format_eta`，接入 `TaskQueue`、`install.py`、`java_runtime.py` 与 4 个 GUI 下载界面（队列页新增「速度 / 剩余」列与总速率汇总，下载页、内容页直装与 Java 弹窗显示实时速度与 ETA）；新增 `tests/test_speed_eta.py`。
- **2026-11-30 `0.10.0` 发布**：合并 `solo/version-profiles`（`0193bb4`）、`solo/installed-content`（`f1413b8`）与 `solo/crash-diagnostics`（`07c2489`），`APP_VERSION` 升至 `0.10.0`，同步更新 `README.md`；256 测试、`ci.ps1` 与 `scripts/preflight.ps1 -Release` 通过，构建 `release\MinecraftLauncher-0.10.0-win64.zip`（14,396,002 字节 / 1019 条目，SHA-256 `742B8EDC3593094ACF022D6F28AA5065D7DE3B2DAB4008667655138C74013F38`），exe 冒烟标题 `Minecraft Launcher 0.10.0`。
- **2026-11-30 `solo/crash-diagnostics`（0.10.0 增量 3，已合入 `main` `07c2489`）**：新增纯标准库 `mc_launcher/core/diagnostics.py`（日志/崩溃文件安全扫描、12 类规则引擎、疑似模组提取、令牌/UUID/系统用户名/玩家名/IP 脱敏与原子 ZIP 诊断包导出）、`CrashDiagnosticsDialog` 及日志栏「崩溃诊断…」按钮与非零退出自动弹窗；同步 CLI `--diagnose-crash` / `--crash-log` / `--export-diagnostics`；新增 `tests/test_diagnostics.py` 与 UI 冒烟覆盖。
- **2026-11-30 `solo/installed-content`（0.10.0 增量 2，已合入 `main` `f1413b8`）**：新增 `mc_launcher/core/installed.py`、`InstalledContentPanel` 及 `ContentPage` 顶部「在线浏览 | 已安装管理」切换；支持 4 类目录扫描、`.disabled` 安全启停与 `.mc-launcher-content.json` 同步、手动检查更新（含 Modrinth `/version_files/update` 批量 SHA-1 识别）及经由 `TaskQueue` 的 `replace_path` 原子替换更新；同步 CLI `--installed-list` / `--installed-toggle` / `--installed-remove` / `--installed-check-updates`；250 项测试与 `ci.ps1` 通过。
- **2026-11-30 `solo/version-profiles`（0.10.0 增量 1，已合入 `main` `0193bb4`）**：新增 `mc_launcher/core/profiles.py`、`VersionProfileDialog` 与启动页「版本设置…」/「结束游戏」，扩展 `LaunchOptions` 与 `build_launch_plan` 支持自定义 JVM 参数（保留 Windows 反斜杠路径并防注入）、独立内存/Java、分辨率/全屏、直连服务器（1.20+ `--quickPlayMultiplayer` / 旧版 `--server` + `--port`）及 `stop_game` 强行终止；同步 CLI `--profile-show` / `--jvm-args` / `--width` / `--height` / `--fullscreen` / `--quick-play-server`；修复 `window.py` 遗漏 `core.launch` 顶层导入；246 项测试与 `ci.ps1` 通过。

- **2026-11-30 `0.9.0` 发布**：合并 `solo/ui-modernize`（`2195e26`），`APP_VERSION` 升至 `0.9.0`，同步更新 `README.md` 与 5 张脱敏截图（新增 `queue-page.png`）；240 测试、`ci.ps1` 与 `scripts/preflight.ps1 -Release` 通过，构建 `release\MinecraftLauncher-0.9.0-win64.zip`（14,291,474 字节 / 1019 条目，SHA-256 `93389B607F42A155E15E65785C5702AF77179323B89C61FD1526347C98FCCC7E`），exe 冒烟标题 `Minecraft Launcher 0.9.0`。
- **2026-11-29 `solo/ai-workflow`（`bfd132e`）**：将历史详情（§3–§7）无损归档至 [docs/history.md](docs/history.md)，`process.md` 瘦身至 `< 250` 行；重构 `AGENTS.md` 以单代理 A 为主流程；新增 `scripts/preflight.ps1` 并接入 `ci.ps1`，实测覆盖 0.8.0 密钥扫描、版本号一致性、包内 README 校验与 exe 标题冒烟。
- **2026-11-29 `0.8.0` 发布（`fc99394`）**：合并 `solo/queue-persistence`（`6700c70`）与 `solo/curseforge-modpack`（`56dea2c`），`APP_VERSION` 升至 `0.8.0`，236 测试与 `ci.ps1` 通过，构建 `release\MinecraftLauncher-0.8.0-win64.zip`（13,725,575 字节 / 1008 条目，SHA-256 `FBB74F31...`），exe 冒烟标题 `Minecraft Launcher 0.8.0`。
- **2026-11-03 `0.7.0` 发布（`2f92574`）**：Mojang allowlist 获批，微软登录与 1.20.1 正版服验收通过，CI 接入。更早记录见 [docs/history.md](docs/history.md)。
