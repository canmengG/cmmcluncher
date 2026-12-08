# 0.14.0 推进规划：全局启动设置（预设 / 自动内存）与内容前置依赖自动化

- **制定日期**：2026-12-08
- **基线版本**：`0.13.0`（`main` `7c014d2`，277 项测试通过，`core/` 与 CLI 100% 纯标准库）
- **目标版本**：`0.14.0`
- **工作流**：单代理 A，按 3 个独立可评审增量（`solo/*`）依次落地，每步跑通 `.\ci.ps1` 后再推进下一步。

---

## 1. 目标与已对齐产品决策

### 1.1 界面布局
- 侧边栏新增第 5 个独立一级页 **「设置」**，包含两张卡片：**「启动设置」** 与 **「下载设置」**，保持「启动游戏」「下载 / 安装」「内容 / 资源」主页面清爽不臃肿。

### 1.2 启动设置（预设 + 自动/建议内存）
- **4 套一键场景预设 + 自定义**：
  1. `balanced`（**均衡默认**）：通用 G1GC 参数，常规内存档位，适合原版与轻量模组；
  2. `lightweight`（**低配省内存**）：保守内存档位 + 低开销 G1GC，适合 8 GB 及以下主机或纯原版；
  3. `modpack`（**模组 / 整合包优化**）：Aikar / G1GC 大堆优化参数 + 较高内存档位，减少模组服/整合包 GC 卡顿；
  4. `zgc`（**低延迟 ZGC (Java 21+)**）：`-XX:+UseZGC -XX:+ZGenerational`；当选中版本的实际 Java 主版本 `< 21` 时，启动前**自动安全回退到 G1GC** 并在运行日志给出温和提示，绝不因不兼容 JVM 参数导致闪退；
  5. `custom`（**自定义**）：保留手动内存与自定义全局 JVM 参数。
- **优先级规则**：`单版本「版本设置…」已启用覆盖 > 全局「启动设置」预设 > 默认回退`。
- **自动内存与建议内存（综合感知策略）**：
  - 使用纯 Python 标准库 `ctypes.windll.kernel32.GlobalMemoryStatusEx` 读取 Windows **物理总内存（Total RAM）** 与 **当前可用内存（Available RAM）**（测试环境支持依赖注入/mock）。
  - 综合以下 4 个维度实时计算 **建议内存（512 MB 对齐）**：
    1. 本机物理总内存（如 ≤ 8 GB / 16 GB / 32 GB+）；
    2. 当前可用内存（强制为 Windows 预留安全余量：总内存 ≤ 8 GB 留 ≥ 2048 MB，> 8 GB 留 ≥ 3072–4096 MB，避免挤爆系统内存）；
    3. 当前选中版本类型（原版 vs 加载器/整合包，模组版本适当提高推荐档位）；
    4. 当前启动预设（`lightweight` 下调、`modpack` 上调）；
    5. 自动分配默认上限 **`12288 MB`**（防止过大堆引发 Java 停顿，下限 `1024 MB`，仍允许用户关闭自动后手动填到更高值并在超可用内存 / > 12 GB 时给出黄字提醒）。
  - **界面联动**：
    - 「设置 → 启动设置」显示：`本机内存：XX.X GB（可用 XX.X GB） · 建议分配：XXXX MB`，提供「自动分配游戏内存」开关（默认开启）与「采用建议值」按钮；
    - 「启动游戏」页内存行同步体现状态（开启自动时显示预计分配值，关闭自动时可手动调节并保留建议值参考）。

### 1.3 下载设置（前置依赖自动化 + 免弹窗 / 手动可选）
- **三组清晰设置项（均持久化至 `config.json`）**：
  1. **必需前置（Required）**：`auto`（自动下载，默认） / `skip`（不下载）；
  2. **可选前置（Optional）**：`skip`（不下载，默认） / `auto`（自动下载） / `ask`（安装时勾选）；
  3. **自动适配最优版本并免弹窗直接入队**（`bool`，默认开启）：
     - **开启时**：点击内容页「下载并安装」**不再每次弹窗确认**；后台按当前游戏版本 + 加载器自动解析本体与启用的必需/可选前置，匹配最优兼容版本（优先 `release`，自动跳过本地已安装项目与 `embedded` 内置项），批量加入「下载队列」，仅在状态栏/日志汇报汇总（如 `已加入队列：Sodium + 2 个前置`）；若检测到 `incompatible` 不兼容依赖仅温和提示，不自动下载。
     - **手动选择路径（双入口）**：
       - 在「下载设置」关闭“自动适配最优版本”（切为手动确认模式），或
       - 即使全局开启自动模式，在内容页详情区提供 **「自定义安装…」** 按钮：点击后弹出精简清单窗，展示本体与解析出的必需/可选前置，允许玩家**逐个勾选要下载的前置**，并**为每个前置单独切换版本**后再批量入队。
- **依赖递归深度与安全边界**：
  - 统一支持 **Modrinth** 与 **CurseForge** 双源；
  - 最多 **3 层递归解析**（`dep_max_depth = 3`），内置已访问集合防止循环依赖，设置单次解析节点上限（如 30 个）防止异常依赖图爆炸；
  - 所有解析出的前置文件仍严格走 `TaskQueue` + HTTPS + SHA-1 校验 + 文件名/路径安全检查，不放宽任何安全底线。

---

## 2. 分阶段增量拆分（3 个增量 → `0.14.0` 发版）

### 增量 1：`solo/launch-presets-memory`（核心内存探测 + 启动预设引擎）
- **目标**：在不改动 UI 壳的前提下，把系统内存探测、自动/建议内存计算与全局启动预设合入 `core/` 并补全单元测试。
- **涉及文件**：
  - `[NEW] mc_launcher/core/memory.py`（纯标准库：`SystemMemoryInfo`、`detect_system_memory()`、`recommend_memory_mb(...)`、`resolve_auto_memory_mb(...)`）
  - `[MODIFY] mc_launcher/core/profiles.py`（新增 4 套场景预设定义 `LAUNCH_PRESETS`、全局启动配置模型 `GlobalLaunchSettings`、Java < 21 选 ZGC 自动回退逻辑、合并 `单版本 > 全局` 的 `resolve_profile_launch_options`）
  - `[MODIFY] mc_launcher/core/settings.py`（持久化 `launch_preset`、`auto_memory`、`global_jvm_args` 及读取辅助）
  - `[NEW] tests/test_memory_presets.py`（覆盖 4G/8G/16G/32G 与低可用内存边界、原版 vs 模组/整合包档位、512 MB 对齐、12288 MB 上限、Java 17/21 ZGC 回退、单版本覆盖全局优先级）
- **验收**：`.\ci.ps1` 全绿（含 `test_core_cli_boundary` AST 纯标准库边界检查）。

### 增量 2：`solo/content-dependency-resolver`（双源前置依赖递归解析引擎）
- **目标**：构建纯标准库的 Modrinth / CurseForge 依赖解析与批量安装计划生成器，支持 3 层递归、去重、跳过本地已安装项与冲突告警。
- **涉及文件**：
  - `[NEW] mc_launcher/core/content/dependencies.py`（`DependencyPolicy`、`ResolvedDependency`、`DependencyResolutionResult`、`resolve_content_dependencies(...)`：处理 `required` / `optional` / `embedded` / `incompatible`、Modrinth 指定 `version_id` 与仅 `project_id` 查找、CurseForge `modId` 兼容版本匹配、`read_content_sidecar` 已安装跳过、环检测与深度/节点上限）
  - `[MODIFY] mc_launcher/core/content/__init__.py`（导出新增依赖解析接口）
  - `[MODIFY] mc_launcher/core/settings.py`（持久化 `dep_required_mode`、`dep_optional_mode`、`auto_select_best_version`、`dep_max_depth`）
  - `[NEW] tests/test_dependencies.py`（离线 stub 测试：Modrinth/CurseForge 必需/可选开关组合、3 层递归、循环依赖终止、已安装项跳过、不兼容告警、无兼容版本/缺 SHA-1 降级提示）
- **验收**：`.\ci.ps1` 全绿。

### 增量 3：`solo/settings-page-ui`（「设置」一级页 + 启动/内容页联动与手动前置弹窗）
- **目标**：落地完整玩家交互，不破坏现有页面简洁度，并补齐 UI 冒烟测试。
- **涉及文件**：
  - `[NEW] mc_launcher/ui/pages/settings_page.py`（侧边栏 5 号页「设置」：「启动设置」卡含场景预设/自动内存/实时建议内存/全局自定义 JVM；「下载设置」卡含必需前置/可选前置/自动适配免弹窗开关，并可与下载页多线程设置保持同步）
  - `[NEW] mc_launcher/ui/dialogs/dependency_install.py`（手动安装/自定义前置弹窗：勾选必需/可选前置、为每个前置独立下拉切换兼容版本、显示已安装标记与冲突提示）
  - `[MODIFY] mc_launcher/ui/window.py`（`NAV_ITEMS` 新增 `("settings", "⚙", "设置")`、配置读写持久化新字段、主题广播同步新页面/弹窗）
  - `[MODIFY] mc_launcher/ui/pages/launch_page.py` & `mc_launcher/ui/controllers/launch_mixin.py`（内存行联动自动分配显示预计 MB / 建议值提示、启动时按全局预设 + 自动内存 + 单版本覆盖解析参数）
  - `[MODIFY] mc_launcher/ui/pages/content_page.py` & `mc_launcher/ui/pages/content_install_mixin.py`（自动模式下点「下载并安装」免弹窗后台解析依赖并批量入队；新增「自定义安装…」打开 `DependencyInstallDialog`；文件覆盖冲突仍保持安全提示）
  - `[MODIFY] tests/test_ui_smoke.py`（覆盖 5 页导航切换、深浅色主题同步、`SettingsPage` 持久化、`DependencyInstallDialog` 打开/关闭与免弹窗自动入队冒烟）
- **验收**：`.\ci.ps1` 全绿 + 本地 `py .\launcher.py` 手工实测（含实网 Modrinth / CurseForge 带前置 Mod 安装验证）。

### 发版收尾：`0.14.0`（待 3 个增量验收并经用户确认后执行）
1. `mc_launcher/__init__.py` 升 `APP_VERSION = "0.14.0"`；
2. 同步 `README.md`、`docs/security.md`、`docs/history.md`、`process.md`、`AGENTS.md`（并按需刷新截图，严守防泄露与脱敏审计）；
3. `.\ci.ps1` → `.\build.ps1`（自动注入 `.env.local` CurseForge Key 并清理 `_cf_builtin.py`）→ 回写 zip 大小/条目数/SHA-256 → `.\scripts\preflight.ps1 -Release`；
4. 快进合并并推送 `main` 与 `v0.14.0` Tag（GitHub Actions 使用已配置的 `CURSEFORGE_API_KEY` Secret 自动生成 Draft Release）。

---

## 3. 架构与安全护栏（全过程必须遵守）

- `mc_launcher/core/` 与 `mc_launcher/launcher.py` 保持 **100% 纯 Python 标准库**（内存探测仅用标准库 `ctypes`，不引入 `psutil`）。
- 保持 `0.13.0` 安全底线：强制 HTTPS + TLS、最小凭据/更新白名单、跨主机重定向剥离 `Authorization` / `x-api-key`、SHA-1 与 `.part` 原子替换、ZIP 路径穿越防护、微软 DPAPI 加密。
- 绝不提交 `.env.local`、`_cf_builtin.py`、真实 CurseForge Key、真实 Azure client ID 或未脱敏玩家名。
