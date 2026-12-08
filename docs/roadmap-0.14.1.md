# 0.14.1 推进规划：GC 预设命名、物理内存优化与启动/设置页整合

- **制定日期**：2026-12-08
- **基线版本**：`0.14.0`（`main` `e735f2f`，292 项测试通过，`core/` 与 CLI 100% 纯标准库）
- **目标版本**：`0.14.1`
- **工作流**：单代理 A，按 2 个独立可评审增量（`solo/*`）依次落地，每步跑通 `.\ci.ps1` 后再推进下一步；发版需用户确认。

---

## 1. 已锁定的产品与交互决策（来自 `/grill-me` 对齐）

### 1.1 「场景预设」改名为「GC 预设」（5 项全覆盖 + 保留底部小字解释）
- 名称由「场景预设」改为 **「GC 预设」**，下拉提供 5 项，底部保留小字说明（含 GC 适用场景与 Java 要求）：
  1. `g1gc`（**G1GC（默认）**）：通用 G1GC 参数，适合原版与轻量模组（无缝兼容读取旧配置 `balanced`）；
  2. `g1gc_aikar`（**G1GC Aikar（大堆整合包）**）：Aikar 大堆优化参数，适合中大型模组与整合包（无缝兼容读取旧配置 `modpack`）；
  3. `zgc`（**ZGC（Java 21+）**）：`-XX:+UseZGC -XX:+ZGenerational` 低延迟分代 ZGC；当当前版本实际 Java 主版本 `< 21` 时，启动前**自动安全回退到 G1GC（默认）** 并在运行日志给出温和提示（兼容旧 `zgc`）；
  4. `parallel`（**ParallelGC（低开销吞吐）**）：`-XX:+UseParallelGC` 低额外开销吞吐型 GC，适合低配或纯原版（无缝兼容读取旧配置 `lightweight`）；
  5. `custom`（**自定义**）：保留底部全局自定义 JVM 参数输入框（兼容旧 `custom`）。
- 优先级不变：`显式覆盖 > 单版本「版本设置…」已启用配置 > 全局「启动设置」 > 默认回退`。

### 1.2 物理内存优化 + 重新测算自动内存（纯标准库 Win32 API，免 UAC）
- **安全机制（免管理员提权）**：
  - 在纯标准库 `mc_launcher/core/memory.py` 中新增 `MemoryOptimizationResult` 与 `optimize_system_memory(...)`；
  - 使用文档化 Windows Win32 API（`kernel32.CreateToolhelp32Snapshot` + `Process32FirstW`/`Process32NextW` + `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SET_QUOTA)` + `psapi.EmptyWorkingSet` / `SetProcessWorkingSetSize`）整理当前会话用户可访问进程的空闲工作集，绝不终止进程、不弹 UAC、对 SYSTEM/受保护/无权限进程静默跳过；
  - 整理完成后短暂等待（约 150–250 ms）让系统回收物理页，再重新调用 `detect_system_memory()` 测算释放前后可用内存与最新建议堆大小，并支持测试注入/mock。
- **双触发交互**：
  1. **启动前自动优化开关**：在「设置 → 启动设置」新增 **「内存优化（启动前自动整理系统内存）」** 复选框（`memory_optimize_on_launch`，**默认开启**，持久化至 `config.json`）。点击「启动游戏」时，在计算最终自动分配内存之前先执行安全物理内存整理，随后基于最新可用内存重算 `-Xmx`，并在运行日志汇报（如 `内存优化完成：可用内存 4.2 GB → 7.1 GB（释放约 2.9 GB）`）；
  2. **手动即时优化按钮**：在「设置 → 启动设置」内存信息横条提供 **「立即优化内存」** 按钮（后台线程执行不卡界面），完成后立即刷新本机可用内存与建议分配值，并展示释放量提示。
- **自动内存回落修复**：
  - 修复 `0.14.0` 中因 `available_mb - 3072/4096` 扣减过严导致 16 GB+ 主机在浏览器开启时被误压到 `1024 MB` 的问题：保留 `total_mb` 安全余量上限，同时将 `available_mb` 软预留调整为更合理的阶梯（如 ≤ 8 GB 留 `1536 MB`，> 8 GB 留 `2048 MB`，且在启动前物理内存优化后再做最终测算），避免挤爆系统的同时不再误压模组堆内存。

### 1.3 启动页精简 + 合并 Java / 内存 / 版本隔离至「设置」
- **移除「启动游戏」页的旧运行环境控件**：
  - 将「启动游戏」页原有的 **Java 路径与按钮行、Java 状态提示行、内存步进器行、版本隔离复选框、实际游戏目录行** 全部移入「设置 → 启动设置」统一管理；
  - 「启动游戏」页仅保留：
    1. **游戏目录与版本**卡（目录浏览、版本选择、刷新 / 版本设置… / 版本管理…、版本摘要与独立配置徽章）；
    2. **账户**卡（微软正版登录 / 退出、离线玩家名）；
    3. 卡片底部 **极简 1 行只读环境摘要**（例如 `Java 21 · 自动内存 6144 MB · G1GC（默认） · 版本隔离`），正常状态为淡灰色不打扰；**仅当 Java 缺失或版本过低/不匹配时**高亮（红/黄）并显示 **「前往设置」/「获取 Java…」** 快捷按钮；
    4. 底部状态与「启动游戏」/「结束游戏」操作栏。
- **「设置 → 启动设置」合并后的完整能力**：
  1. **Java 运行环境**：
     - 新增 **「自动选择 Java（按版本要求自动匹配最优 Java）」** 复选框（`auto_java`，**默认开启**，兼容旧 `java_manual`）；
     - 开启时切版本自动挑选匹配 Java，手动选择区置灰，但始终显示当前匹配结果/版本提示且 **「获取 Java…」** 按钮保持可用；
     - 关闭后允许手动选择：**已检测本地 Java 下拉列表**（展示 `Java XX · <路径>`）+ **「浏览…」** 手动指定任意 `java.exe` 双选方式，并保留「重新检测」与「获取 Java…」。
  2. **版本隔离**：
     - **默认全局开启**（`isolated = True`）；切换版本时**不再因原版目录无旧隔离数据而自动取消勾选**，仅当用户在「设置」中主动关闭时才切换为游戏根目录；下方同步展示当前选中版本的「实际游戏目录」。
  3. **GC 预设与全局自定义 JVM 参数**（见 §1.1）。
  4. **游戏内存与物理内存优化**（本机总/可用内存与建议分配横条 + 「立即优化内存」 + 「采用建议值」 + 「自动分配游戏内存」 + 「内存优化（启动前自动整理系统内存）」 + 手动内存步进器与黄字提醒，见 §1.2）。

---

## 2. 分阶段增量拆分（2 个增量 → `0.14.1` 发版）

### 增量 1：`solo/gc-presets-mem-opt`（核心 GC 预设改名 + 物理内存优化与自动内存修正）
- **目标**：在不改动 UI 壳布局的前提下，完成核心层 GC 预设重构、Windows 免 UAC 工作集整理 API、自动内存软预留修正与新配置字段持久化，并补全单元测试。
- **涉及文件**：
  - `[MODIFY] mc_launcher/core/memory.py`（新增 `MemoryOptimizationResult`、`optimize_system_memory(...)` 文档化 Win32 `CreateToolhelp32Snapshot` + `EmptyWorkingSet`；修正 `recommend_memory_mb` 的可用内存软预留阶梯）
  - `[MODIFY] mc_launcher/core/profiles.py`（将 `LAUNCH_PRESETS` 升级为 5 项 GC 预设 `g1gc` / `g1gc_aikar` / `zgc` / `parallel` / `custom`，在 `normalize_launch_preset` 中保留 `balanced`/`modpack`/`lightweight` 无缝映射；`GlobalLaunchSettings` 增加 `memory_optimize_on_launch: bool = True`）
  - `[MODIFY] mc_launcher/core/settings.py`（持久化 `memory_optimize_on_launch`、`auto_java` 及辅助读写函数）
  - `[MODIFY] tests/test_memory_presets.py`（覆盖旧预设 ID 兼容映射、5 项 GC 预设含 ParallelGC 与 ZGC `< 21` 回退、`optimize_system_memory` mock/注入与前后可用内存重算、修正后的 8G/16G 低可用内存边界、新配置持久化）
- **验收**：`.\ci.ps1` 全绿（含 `test_core_cli_boundary` AST 纯标准库边界检查）。

### 增量 2：`solo/launch-settings-merge`（启动页精简 + 设置页合并 Java/内存/版本隔离）
- **目标**：落地精简后的「启动游戏」页与合并后的「设置 → 启动设置」页，实现自动/手动双选 Java、默认开启且不自动关闭的版本隔离、以及启动前物理内存优化闭环，并补齐 UI 冒烟测试。
- **涉及文件**：
  - `[MODIFY] mc_launcher/ui/pages/launch_page.py`（移除 Java/内存/版本隔离/实际游戏目录控件，保留账户与极简 1 行只读环境摘要 + Java 异常时「前往设置 / 获取 Java…」快捷入口）
  - `[MODIFY] mc_launcher/ui/pages/settings_page.py`（改名「GC 预设」5 项 + 底部小字说明；新增「立即优化内存」按钮与「启动前自动整理系统内存」复选框；合入「自动选择 Java」开关 + 已检测 Java 下拉 + 「浏览…」 + 「获取 Java…」 + Java 状态提示 + 「版本隔离」开关与实际游戏目录显示）
  - `[MODIFY] mc_launcher/ui/window.py`（同步持久化 `auto_java`、`memory_optimize_on_launch`、`isolated` 默认开启、新预设标签映射与摘要刷新）
  - `[MODIFY] mc_launcher/ui/controllers/launch_mixin.py`（移除切原版自动取消版本隔离逻辑；支持 `auto_java` 自动匹配与手动下拉/浏览切换；启动前若开启 `memory_optimize_on_launch` 先执行 `optimize_system_memory()` 再计算最终自动内存并输出日志）
  - `[MODIFY] tests/test_ui_smoke.py`（覆盖启动页精简摘要与 Java 异常快捷跳转、设置页 5 项 GC 预设 / `auto_java` / `memory_optimize_on_launch` / `isolated` 持久化、切版本不自动取消版本隔离、双向深浅色主题刷新）
- **验收**：`.\ci.ps1` 全绿 + 本地 `py .\launcher.py` 手工实测。

### 发版收尾：`0.14.1`（待 2 个增量验收并经用户确认后执行）
1. `mc_launcher/__init__.py` 升 `APP_VERSION = "0.14.1"`；
2. 同步 `README.md`、`docs/security.md`、`docs/history.md`、`process.md`、`AGENTS.md`（并按需刷新脱敏截图）；
3. `.\ci.ps1` → `.\build.ps1` → 回写 zip 大小/条目数/SHA-256 → `.\scripts\preflight.ps1 -Release`；
4. 合并并推送 `main` 与 `v0.14.1` Tag。

---

## 3. 架构与安全护栏（全过程必须遵守）
- `mc_launcher/core/` 与 `mc_launcher/launcher.py` 保持 **100% 纯 Python 标准库**（物理内存整理仅用文档化 Win32 `ctypes` API，不引入 `psutil`、不弹 UAC、不终止任何进程）。
- 严格保持既有安全底线（HTTPS + TLS、最小凭据白名单、跨主机剥离敏感头、SHA-1 + `.part` 原子替换、DPAPI 加密、严禁提交 `.env.local`/`_cf_builtin.py`/真实凭据）。
