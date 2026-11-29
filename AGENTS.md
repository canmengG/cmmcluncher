# AGENTS.md — 项目协作说明（Antigravity / 其他编码代理）

本文件是编码代理的入口。人类文档见 [README.md](README.md)，完整进度与历史见
[process.md](process.md)（**只读 §0/§1/§2/§6，不要整文件读取**），本机私有交接见
`HANDOFF.local.md`（已 gitignore，不随仓库发布）。

## 项目

Windows 本地 Minecraft 启动器 + 下载器 + 内容中心。Python 3.13 + Tkinter，运行时仅标准库，
不引入 requests/httpx 等第三方依赖；打包用 PyInstaller（onedir）。

- 当前版本：`0.8.0`（唯一版本号来源：`mc_launcher/__init__.py` 的 `APP_VERSION`）
- 发布包：`release\MinecraftLauncher-0.8.0-win64.zip`（13,725,575 字节 / 1008 条目，
  SHA-256 `FBB74F312756789F1DE2686C47F9187DA5CBDA4345096D4D08B0B8ADC925B787`）
- 公开仓库：<https://github.com/canmengG/cmmcluncher>（`main`）
- 本机工作区：`F:\project\mclunch`

## 快速命令（Windows PowerShell）

```powershell
py -m unittest discover -v          # 基线：236 个测试通过
py -m compileall -q mc_launcher tests
powershell -NoProfile -ExecutionPolicy Bypass -File .\ci.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1          # dist + release zip
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1 -NoZip   # 只构建
py .\launcher.py                    # GUI
py .\launcher.py --version
```

打包 Python 在 `.venv\Scripts\python.exe`（PyInstaller 6.22.3），`build.ps1` 会自动优先使用它；
日常测试用 `py` 即可。`build/`、`dist/`、`release/`、`.venv/`、`HANDOFF.local.md` 已在 `.gitignore` 中。

## 运行模式

默认协作；用户在每个阶段开始时确认模式（`process.md` §0.7）：

- **协作（默认）**：DeepSeek 评估/评审，Antigravity 按任务卡执行。
- **单代理 A（Antigravity 独立）**：不需要 `collab/` 任务卡，直接按阶段规则实现、测试、发布；DSH 只读。
- **单代理 B（DeepSeek 独立）**：Antigravity 只读，不参与执行。

单代理仍遵守阶段规则与发布门禁；切换前工作树干净、测试通过、文档同步，并在 `process.md` 记录“当前模式 + HEAD”。

## Antigravity 工作流

1. 打开 `F:\project\mclunch`；需要打包时把解释器选为 `.venv\Scripts\python.exe`。
2. 先读任务卡 `collab/tasks/<id>.md`（由任务卡指定的 Planner 生成，默认 DeepSeek）；没有任务卡先不要改实现代码。
3. 从 `main` 开分支 `collab/<id>`；一次只做一个可评审的增量，先出计划（Agent Manager 的
   任务/计划产物），再改代码。
4. 用 `/context` 看上下文余量；接近自动压缩前主动 `/compact` 或进入收尾；关键结论立即写进
   任务卡/`process.md`，不要依赖聊天历史。
5. 完成前跑 `py -m unittest discover -v`（236 通过）与 `py -m compileall -q mc_launcher tests`。
6. 提交信息用 `collab(<id>): ...`；推送分支，不直接推 `main`。
7. 评审由任务卡指定的 Reviewer 做（默认 DeepSeek）：按任务卡的验收命令看 `git diff main...collab/<id>`，
   评审写入 `collab/reviews/<id>.md`；合并/发布由人工决定。
8. 同一文件同一时间只允许一个代理写；并行任务必须用分支或 worktree 隔离。

## 阶段规则

与 `process.md` §0.1.1 一致，要点：

- 阶段开始前写清目标、非目标、验收命令、涉及文件；不在一轮里无限扩展功能。
- 停止新功能、转入收尾的触发条件：阶段目标达成；测试/文档/发布包开始不一致；接近自动压缩
  （`/context` 接近上限，或已 `/compact`/换会话）；评审意见积压。
- 收尾必须：测试与 `compileall` 通过、README/process 同步、必要时打包并更新 SHA-256、
  把版本/状态/下一步/已知限制写进 `process.md`。
- 阶段或版本目标完成即可结束并写交接，不要求用完多少上下文。

## 协作模式（默认；单代理见“运行模式”）

角色由任务卡指定（`process.md` §0.6.1）：

| 角色 | 职责 | 写权限 |
|---|---|---|
| Planner | 评估、拆任务、写验收命令 | 任务卡 |
| Implementer | 改代码、测试、提交 | 代码 |
| Reviewer | 评审 diff、写评审 | 评审文件 |
| Approver | 合并/发布 | 用户 |

预设：

- **标准（默认）**：Planner=DeepSeek，Implementer=Antigravity，Reviewer=DeepSeek。
- **反转**：Planner=Antigravity，Implementer=DeepSeek，Reviewer=Antigravity。
- **并行**：各自规划，各做一个子任务，交叉评审。

共享同一工作区和 Git：任务卡 `collab/tasks/<id>.md`，评审 `collab/reviews/<id>.md`，
分支 `collab/<id>`；详细流程见 `process.md` §0.6。

任务卡模板：

```markdown
# <id> <标题>

- 模式：协作
- 规划：DeepSeek
- 实现：Antigravity
- 评审：DeepSeek
- 合并：用户

- 目标：
- 非目标：
- 涉及文件：
- 验收命令：`py -m unittest discover -v`、`py -m compileall -q mc_launcher tests`、<专项命令>
- 禁止：不提交真实 client ID / account.dat / 截图中的真实账户名；不改版本号；不重打包
- 结果（由 Implementer 填）：改动摘要 / 测试输出 / 分支与提交
```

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
2. 提交前跑完整测试与 `compileall`；保持基线 236 个测试通过。
3. **不要提交**任何真实 client ID、`account.dat`、`%APPDATA%\MinecraftLauncher\config.json`、
   `HANDOFF.local.md` 或截图中的真实账户名；文档使用 `<client-id>`/`<玩家名>` 占位符。
4. 版本号只在发布时改（`mc_launcher/__init__.py`），并同步 README/process、重新打包、更新
   SHA-256、exe 标题冒烟与截图。注意 README 会被打进发布包：改 README 必须重打包，
   否则包内文档与仓库不一致。
5. 发布流程：改版本 → 测试 → `build.ps1` → 计算 zip 大小/SHA-256 → 更新文档 → exe 冒烟
   （窗口标题 `Minecraft Launcher <版本>`）→ 提交推送；CI 在 GitHub Actions 上跑测试与 PyInstaller。
6. 修改下载/认证相关代码时保持现有安全约束：HTTPS、主机允许列表、重定向校验、公网地址检查、
   SHA-1 校验、ZIP 路径穿越防护；不要新增 `shell=True`、跳过 TLS 校验或明文令牌落盘。
7. 微软登录依赖已获批的 Azure client ID（本机在 `%APPDATA%\MinecraftLauncher\config.json`）；
   刷新令牌经 Windows DPAPI 存在 `account.dat`。登录/启动验收不要反复提交 Mojang 审核。
8. `build/` 是历史产物，不要复用其中旧脚本或旧日志；需要复现某项检查时按 `process.md` 的命令重跑。

## 已知限制

Java lzma 未启用；Linux/macOS 未支持；CurseForge 含 `manifest.json` 本地导入与 API 适配（无 API Key 完整实网验收）；
Forge 旧版本/Java 8 未完整实网；NeoForge/Quilt 整合包仅加载器与 fixture 验证；下载队列持久化仅单实例生效。
公开服务器已普遍不支持 1.20.1，正版服务器验收使用本机 `online-mode=true` 服务端。

## 交接状态

2026-11-29 项目整体迁移到 `F:\project\mclunch`（含 `.git`、`.venv`、`build`、`dist`、`release`），
迁移后测试、`.venv`、打包、exe 冒烟、发布包 SHA-256 均已复核；刷新令牌已复核并续期。
2026-11-29 起启用“DeepSeek 评估 / Antigravity 执行 / 人工决策”的共享工作区 + Git 协作流程。
