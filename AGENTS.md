# AGENTS.md — 项目协作说明（Antigravity / 其他编码代理）

本文件给接手的编码代理使用。人类文档见 [README.md](README.md)，完整进度与历史见
[process.md](process.md)，本机私有交接见 `HANDOFF.local.md`（已 gitignore，不随仓库发布）。

## 项目

Windows 本地 Minecraft 启动器 + 下载器 + 内容中心。Python 3.13 + Tkinter，运行时仅标准库，
不引入 requests/httpx 等第三方依赖；打包用 PyInstaller（onedir）。

- 当前版本：`0.7.0`（唯一版本号来源：`mc_launcher/__init__.py` 的 `APP_VERSION`）
- 发布包：`release\MinecraftLauncher-0.7.0-win64.zip`（13,696,427 字节 / 1008 条目，
  SHA-256 `88CC4B0118623CF589908006EE89373F4C2FDA3519CE12C07DE666EBB978B2E4`）
- 公开仓库：<https://github.com/canmengG/cmmcluncher>（`main`）

## 常用命令（PowerShell）

```powershell
py -m unittest discover -v          # 基线：224 个测试通过
py -m compileall -q mc_launcher tests
powershell -NoProfile -ExecutionPolicy Bypass -File .\ci.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1          # dist + release zip
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1 -NoZip   # 只构建
py .\launcher.py                    # GUI
py .\launcher.py --version
```

打包 Python 在 `.venv\Scripts\python.exe`（PyInstaller 6.22.3）；`build.ps1` 会自动优先使用它。
`build/`、`dist/`、`release/`、`.venv/`、`HANDOFF.local.md` 等已在 `.gitignore` 中。

## 代码地图

- `mc_launcher/app.py`：Tkinter UI（启动页 / 下载页 / 内容页 / 队列 / 各对话框）
- `mc_launcher/content_tab.py`：内容中心页
- `mc_launcher/launcher.py`：CLI
- `mc_launcher/core/`：msauth（微软登录）、secure_store（DPAPI）、net（安全 HTTP/分段下载）、
  install（校验/补齐）、loaders（Fabric/Forge/NeoForge/Quilt）、modpack、content、taskqueue、
  launch、version、java_runtime、cache、mirrors、settings 等
- `tests/`：unittest；`tests/manual_download_check.py` 是手工联网检查，不被自动收集

## 必须遵守

1. 改动前先读 `process.md` 的 §0/§1/§2/§6；改动后同步 README/process（若影响行为或验收）。
2. 提交前跑完整测试与 `compileall`；保持基线 224 个测试通过。
3. **不要提交**任何真实 client ID、`account.dat`、`%APPDATA%\MinecraftLauncher\config.json`、
   `HANDOFF.local.md` 或截图中的真实账户名；文档使用 `<client-id>`/`<玩家名>` 占位符。
4. 版本号只在发布时改（`mc_launcher/__init__.py`），并同步 README/process、重新打包、更新
   SHA-256、exe 标题冒烟与截图。
5. 发布流程：改版本 → 测试 → `build.ps1` → 计算 zip 大小/SHA-256 → 更新文档 → exe 冒烟
   （窗口标题 `Minecraft Launcher <版本>`）→ 提交推送；CI 在 GitHub Actions 上跑测试与 PyInstaller。
6. 修改下载/认证相关代码时保持现有安全约束：HTTPS、主机允许列表、重定向校验、公网地址检查、
   SHA-1 校验、ZIP 路径穿越防护；不要新增 `shell=True`、跳过 TLS 校验或明文令牌落盘。
7. 微软登录依赖已获批的 Azure client ID（本机在 `%APPDATA%\MinecraftLauncher\config.json`）；
   刷新令牌经 Windows DPAPI 存在 `account.dat`。登录/启动验收不要反复提交 Mojang 审核。

## 已知限制

Java lzma 未启用；Linux/macOS 未支持；CurseForge 仅基础适配（无 API Key 完整验收）；
Forge 旧版本/Java 8 未完整实网；NeoForge/Quilt 整合包仅加载器与 fixture 验证；下载队列不跨重启。
公开服务器已普遍不支持 1.20.1，正版服务器验收使用本机 `online-mode=true` 服务端。

## 交接状态

2026-11-29 项目整体迁移到 `F:\project\mclunch`（含 `.git`、`.venv`、`build`、`dist`、`release`），
迁移后测试、`.venv`、打包、exe 冒烟、发布包 SHA-256 均已复核；刷新令牌已复核并续期。
