# AGENTS.md — 编码代理入口（Antigravity）

本文件是编码代理的入口。人类文档见 [README.md](README.md)，当前活动状态与交接见
[process.md](process.md)（已精简至 `< 250` 行，可直接整文件读取），0.1.x–0.14.0 历史归档与开发者参考见
[docs/history.md](docs/history.md)，本机私有交接见 `HANDOFF.local.md`（已 gitignore，不随仓库发布）。

## 项目与分层依赖策略

Windows 本地 Minecraft 启动器 + 下载器 + 内容中心（Python 3.13，PyInstaller onedir 打包）。

- **分层依赖边界**：
  - `mc_launcher/core/` 与 CLI（`mc_launcher/launcher.py`）：**严格仅用 Python 标准库**，不引入 `requests`、`httpx` 等第三方运行时或网络依赖。
  - GUI 层（`mc_launcher/ui/`）：自 `0.9.0` 起使用固定版本在 `requirements.txt` 的轻量封装（`customtkinter==5.2.2`、`pillow==12.0.0`）。
- **当前版本**：`0.14.0`（唯一版本号来源：`mc_launcher/__init__.py` 的 `APP_VERSION`）
- **发布包**：`release\MinecraftLauncher-0.14.0-win64.zip`（21,329,431 字节 / 1021 条目，
  SHA-256 `B11320D08D9EDD3989016C4FB922880AA98C1456F0753856DFE6A3863B1A9328`）
- **公开仓库**：<https://github.com/canmengG/cmmcluncher>（`main`）
- **本机工作区**：`F:\project\mclunch`

## 快速命令（Windows PowerShell）

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\ci.ps1                     # unittest + compileall + preflight
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\preflight.ps1          # 安全/脱敏/文档行数检查
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\preflight.ps1 -Release # 发版全门禁（含 zip 内 README 与 exe 冒烟）
py -m unittest discover -v                                                           # 基线：292 个测试通过
py -m compileall -q mc_launcher tests
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1                      # dist + release zip
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1 -NoZip               # 只构建
py .\launcher.py                                                                     # GUI
py .\launcher.py --version
```

打包 Python 在 `.venv\Scripts\python.exe`（PyInstaller 6.22.3），`build.ps1` 会自动优先使用它；
日常测试用 `py` 即可。`build/`、`dist/`、`release/`、`.venv/`、`HANDOFF.local.md` 已在 `.gitignore` 中。

## 单代理 A 工作流（当前默认）

1. 打开 `F:\project\mclunch`；读取 [process.md](process.md) 与本文件，确认当前模式与基线。
2. 复杂或跨模块任务先输出计划（目标 / 非目标 / 涉及文件 / 验收命令）并经用户确认。
3. 从 `main` 开分支 `solo/<主题>`（小修由用户同意后可直接 `main`）；一次只做一个可评审增量。
4. 开发中及时将关键结论写入 `process.md`；接近上下文上限时优先收尾，不依赖聊天历史。
5. 提交前必须运行 `.\ci.ps1`（292 测试通过、`compileall`、`ruff check` 与 `scripts/preflight.ps1` 通过）。
6. 改动若影响用户行为或命令行参数，同步更新 [README.md](README.md) 与 [process.md](process.md)；注意 `README.md` 会被打进发布包，发版前更新 `README.md` 并跑 `build.ps1`。
7. 推送 `solo/<主题>` 分支并向用户汇报结果与 diff，由用户确认合并 `main` 与发版时机。

## 发版门禁（用户确认发版后执行）

1. 更新 `mc_launcher/__init__.py` 的 `APP_VERSION`；
2. 同步更新 `README.md`（必须在 `build.ps1` 之前，确保包内 `README.md` 与仓库逐字节一致）；
3. 运行 `.\ci.ps1` 确认全量测试与 `compileall` 通过；
4. 运行 `.\build.ps1` 生成 `dist/` 与 `release\MinecraftLauncher-<版本>-win64.zip`；
5. 计算 zip 大小/条目数/SHA-256，更新 `process.md` 与 `AGENTS.md`（若改了截图同步更新并确认脱敏）；
6. 运行 `.\scripts\preflight.ps1 -Release` 验证版本号、包内 `README.md`、SHA-256 与 exe 标题冒烟（`Minecraft Launcher <版本>`）；
7. 提交并推送 `main`。

## 代码地图

- `mc_launcher/ui/`：CustomTkinter 模块化 UI（`theme.py`、`window.py`、`icon_loader.py`、`controllers/`、`pages/`、`dialogs/`）；依赖固定于 `requirements.txt`（`customtkinter==5.2.2`、`pillow==12.0.0`）
- `mc_launcher/launcher.py`：CLI（纯标准库）
- `mc_launcher/core/`：纯标准库核心层（`msauth`、`secure_store`、`net`、`install`、`loaders`、`modpack`、`content/`、`icons`、`installed`、`diagnostics`、`memory`、`profiles`、`taskqueue`、`launch`、`version`、`version_admin`、`java_runtime`、`cache`、`mirrors`、`settings`、`updates` 等）
- `scripts/preflight.ps1` / `ci.ps1` / `build.ps1`：本地预检、CI 复现与打包脚本
- `tests/`：unittest（含 `test_ui_smoke.py`）；`tests/manual_download_check.py` 是手工联网检查，不被自动收集

## 必须遵守

1. 改动前先读 `process.md`；改动后同步 `process.md` 与 `README.md`（若影响行为或验收）。
2. 提交前跑完整测试、`compileall`、`ruff check` 与 `scripts/preflight.ps1`；保持基线 292 个测试全通过。
3. **不要提交**任何真实 client ID、CurseForge API Key（`.env.local` / `_cf_builtin.py`）、`account.dat`、`%APPDATA%\MinecraftLauncher\config.json`、`HANDOFF.local.md` 或截图中的真实账户名；文档使用 `<client-id>`/`<玩家名>` 占位符。
4. 修改下载/认证相关代码时保持核心安全底线：强制 HTTPS 与 TLS 校验、凭据/更新接口最小主机白名单（微软认证 / CurseForge API / GitHub Releases）与跨主机重定向剥离 `Authorization`/`x-api-key`、SHA-1 校验与 `.part` 原子替换、ZIP 路径穿越与符号链接防护；不要新增 `shell=True`、`verify=False` 或明文令牌落盘。
5. 微软登录依赖已获批的 Azure client ID（本机在 `%APPDATA%\MinecraftLauncher\config.json`）；刷新令牌经 Windows DPAPI 存在 `account.dat`。登录/启动验收不要反复提交 Mojang 审核。
6. `build/` 是构建临时产物，不要复用其中旧脚本或旧日志；需要复现某项检查时按 `process.md` 或 `ci.ps1` 命令重跑。

## 已知限制

Java lzma 未启用；Linux/macOS 未支持；Forge 旧版本/Java 8 未完整实网；NeoForge/Quilt 整合包仅加载器与 fixture 验证；下载队列持久化仅单实例生效。公开服务器已普遍不支持 1.20.1，正版服务器验收使用本机 `online-mode=true` 服务端。CurseForge 已通过构建期混淆注入并完成实网验收（源码运行需自备 `.env.local` 或环境变量）。

---

## 附录：协作模式与单代理 B（仅在用户切换模式时启用）

用户可在阶段开始时指定以下备选模式（切换前须工作树干净、测试通过，并在 `process.md` 记录“当前模式 + HEAD”）：

- **单代理 B（DeepSeek 独立）**：Antigravity 只读，不参与修改。
- **协作（三方圆桌）**：共享工作区 + Git，使用任务卡 `collab/tasks/<id>.md`、评审 `collab/reviews/<id>.md`、分支 `collab/<id>`、提交 `collab(<id>): ...`；同一文件同一时间只允许一个代理写。角色默认 DeepSeek 担任 Planner/Reviewer、Antigravity 担任 Implementer、用户担任 Approver（可在任务卡头部覆盖为反转或并行预设）。历史细则见 [docs/history.md](docs/history.md) 或 git 历史。
