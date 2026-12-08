# 历史归档与开发者参考（0.1.x – 0.14.0）

> 本文档无损归档了 **0.1.x 至 0.14.0** 的完整实现说明、网络安全设计详述、历史问题清单、逐版本实施与回归验证记录、历史发布包 SHA-256 清单（§3–§8），以及从 `README.md` 迁出的 **0.14.0 开发者参考**（目录结构、精简 CLI、源码运行/测试/打包与本机数据路径，见 §9）。
> 面向玩家的使用指南见 [README.md](../README.md)；当前活动交接、运行模式与阶段规则见 [process.md](../process.md) 与 [AGENTS.md](../AGENTS.md)。

---

## 3. 实现说明

### 3.0 0.4.0 实现说明（保留）

### 3.1 Java 运行时清单与组件

- 模块 `core/java_runtime.py`：
  - 清单地址 `https://launchermeta.mojang.com/v1/products/java-runtime/2ec0cc96c44e5a76b9c8b7c39df7210883d12871/all.json`；BMCLAPI 同路径。
  - 6 小时缓存（`%APPDATA%\MinecraftLauncher\cache\<源>\java-runtime\all.json`），缓存损坏会重拉；网络失败时使用缓存并提示。
  - 只接受 `java-runtime*` / `jre-*` 组件，忽略 `minecraft-java-exe`；按版本号识别 Java 大版本，快照标记为实验。
  - `windows-x64` 当前 7 个组件；`default_platform()` 在 Windows ARM64 上返回 `windows-arm64`。
  - `COMPONENT_FOR_MAJOR`：8→`jre-legacy`、16→`java-runtime-alpha`、17→`java-runtime-gamma`、21→`java-runtime-delta`、25→`java-runtime-epsilon`；实际以清单为准。
  - `choose_component()`：优先精确大版本且稳定、版本最高；否则最近的更高版本；再否则更低版本。
  - 组件清单按 SHA-1 内容寻址缓存到 `.../java-runtime/components/<sha1>.json`，校验 SHA-1 和可选大小。
- 组件清单解析只接受：
  - `type=file` 且 `downloads.raw`（不使用 lzma）；
  - `type=directory`（显式创建）；
  - 拒绝 `type=link`、未知类型、缺少 raw、缺少 SHA-1、非法大小；
  - 路径经过 `safe_relative_path`（拒绝 `..`、绝对路径、驱动器、Windows 保留名），拒绝大小写重复路径、文件/目录冲突、层级过深；
  - 文件数 ≤ 6000，总大小 ≤ 4 GB。

### 3.2 用户可控的下载流程

- `install_java_runtime(plan, *, client, confirmed, ...)` **强制要求** `confirmed=True`；为假时直接抛错，不创建目录、不发请求。测试覆盖。
- UI：先勾选“我确认下载并安装/校验并补齐 … 到 …”，按钮才从禁用变可用；点击后再弹出一次汇总确认（组件、文件数、大小、来源、目标）。
- CLI：先打印组件、文件数、大小、来源、目标；交互询问 `y/N`；非交互必须 `--yes`，否则退出 2；`--dry-run` 只打印计划。
- 可选内容：
  - 组件（Java 8/16/17/21/25）；
  - 安装位置（默认 `<游戏目录>\runtime`；可浏览任意有写权限目录）；
  - 下载源（Mojang/BMCLAPI）；
  - 是否在完成后切换为该 Java；
  - 随时取消；
  - 手动下载网址（Mojang 清单 + Adoptium/Microsoft/Azul/Corretto/BellSoft/Oracle）；
  - 导入已有 `java.exe`。
- 安装布局：`<安装位置>\<组件名>\`，例如 `...\runtime\java-runtime-gamma\bin\java.exe`；与现有 `discover_java()` 的 `runtime/**/bin/java.exe` 扫描兼容。
- 安装前检查写入权限、磁盘剩余空间（需要下载量 + 64 MB）。
- 下载调度：默认 4-6 个文件并发；单文件按配置分段（0.5.3 起所有下载都支持，≥8 MB 且服务器支持 Range 时多段）；进度按“已落盘绝对字节”聚合，跳过已完整文件。
- 每文件 `.part`/`.part.segN` + SHA-1 + 原子替换；网络失败保留分片；暂停保留分片，取消删除本次文件与分片。
- 零字节文件（Mojang Java 清单中的 `lib/security/trusted.libraries` 等）会创建空的 `.part` 并完成 SHA-1 校验，不再触发“系统找不到指定的文件”。
- 成功后写 `.mc-launcher-runtime.json`：schema、组件、版本、平台、源、清单 SHA-1、安装时间、总大小、文件列表（相对路径/SHA-1/大小/可执行）；最后运行 `java -version` 确认可用。
- 安装记录损坏/缺失时 `verify_java_runtime()` 报告“不是由本启动器安装”；仍可检查 `bin\java.exe`。修复通过重新执行安装计划，只下载缺失/损坏文件。
- `scan_installed_runtimes()` 扫描安装根目录的直接子目录，识别 `bin\java.exe` 和安装记录；UI 表格显示“已安装/未安装”，启动器安装的组件可校验/补齐。

### 3.3 UI 行为

- 启动页 Java 行新增 **“获取 Java…”**；Java 提示行按匹配/过低/过高/未检测显示颜色和下一步建议。
- 未检测到 Java 时，日志和提示行明确给出“获取 Java…”入口；点“自动检测”没有 Java 时会询问是否打开 Java 管理。
- Fabric 加载器列表与安装 profile 由 `fetch_fabric_loaders()` / `fetch_fabric_profile()` 同时向官方 Meta 与 BMCLAPI 镜像发起请求；官方 `meta.fabricmc.net` 超时时镜像结果可直接使用，UI 不再长时间停在“正在获取版本列表”，安装 Fabric 也不会卡在 profile 获取。
- 启动前：
  - 未选择/找不到/无法运行 Java → 三选一对话框：打开 Java 管理 / 手动选择 java.exe / 取消；
  - Java 低于要求 → 三选一：打开 Java 管理 / 仍然尝试 / 取消；
  - Java 高于要求 → 日志警告，仍可启动。
- Java 管理窗口：
  - 顶部显示当前版本所需 Java、已检测 Java、当前使用；
  - 组件表（组件/Java/版本/平台/本机状态）；
  - 安装位置输入 + 浏览 + 默认位置；
  - 下载源 + 手动下载网址 + 导入已有 Java + 打开安装目录；
  - 复选框确认 + 开始下载/校验并补齐 + 校验选中安装；
  - 进度条、速度、当前文件、取消；
  - 操作日志；
  - 下载/校验完成后按用户选择切换 Java，并保存 `java_runtime_dir` / `java_component`。
- 手动下载网址窗口：Mojang 清单、所选组件清单、6 个发行版页面；支持打开、复制网址、复制全部；双击打开。

### 3.4 CLI

- `--java-info`：显示所需 Java、系统检测到的 Java、启动器安装的运行时；缺失时给出 `--install-java` / `--java-urls` 建议。
- `--list-java`：列出 Mojang 组件（不下载）；标注匹配当前所需大版本。
- `--install-java <组件|大版本>`：先显示计划；确认后下载；失败/取消返回非零。
- `--verify-java <组件>`：按安装记录校验；返回 0/1。
- `--java-urls`：只打印网址。
- `--java-dir`：安装根目录；`--required-java`：覆盖所需大版本；`--source`：官方/镜像。
- `--yes` 同样适用于 `--install-java`；`--dry-run` 优先于下载。

### 3.5 历史版本（保留）

- 0.3.0：版本管理/删除、缓存清理、大文件分段多线程下载。
- 0.2.1 / 0.2.2：进度绝对计数、续传分片保留、版本 JSON 自愈、下载顺序、Forge `-DignoreList` 修复。
- 0.2.0：安全 HTTP 层、清单/缓存、原版下载、校验/补齐、Fabric/Forge。

### 3.6 0.5.0 内容下载中心

数据源（`mc_launcher/core/content.py`）：

- `ContentSource` 接口：`search`、`categories`、`loaders`、`game_versions`、`versions`、`project`；`get_content_source()` 工厂。
- `ModrinthSource`（`https://api.modrinth.com/v2`，无需 Key）：
  - `/search`：`query/limit/offset/index/facets`；返回 `hits/total_hits/offset/limit`；结果解析 `project_id/slug/title/author/categories/display_categories/downloads/follows/date_modified/icon_url` 等，兼容 `id/followers/updated`。
  - `/tag/category`、`/tag/loader`、`/tag/game_version`：6 小时文件缓存 + 会话缓存；网络失败回退旧缓存；分类只取 `header=categories`。
  - `/project/{id}/version?game_versions=[...]&loaders=[...]`：服务端筛选 + 本地二次过滤/排序；最多解析 2000 个版本。
  - `/project/{id}`、`/projects?ids=[...]`：项目详情 / 依赖标题批量解析。
  - `build_facets()` 纯函数：datapack 使用 `project_type:mod` + `loaders:datapack`；mod/modpack 的 loader 用 `categories:<loader>`；资源包/光影不传 loader；游戏版本用 `versions:<gv>`。
  - `select_best_version()`：优先 release、匹配 loader/game version、最新发布日期；无 release 时回退 beta/alpha；`channel="latest"` 按日期。
- `CurseForgeSource`（`https://api.curseforge.com/v1`，`x-api-key`）：
  - classId：mod 6 / modpack 4471 / resourcepack 12 / datapack 6945 / shader 6552；loader：Forge 1 / Fabric 4 / Quilt 5 / NeoForge 6。
  - `/mods/search`、`/categories`、`/mods/{id}/files`、`/minecraft/version`。
  - `downloadUrl=null` 时保留空 URL，计划阶段给出“手动下载”说明；无 SHA-1 同样拒绝自动下载。
  - 无 Key 时 `enabled=False`、`missing_key_message()` 明确提示；403/429 映射为可操作错误。
- 版本/文件/项目都是 frozen dataclass；所有 id、URL、SHA-1、大小、日期、依赖都做类型/长度/格式清洗。

安装计划与执行：

- `build_content_plan(project, version, file, game_root, content_type, target_dir, world_dir, overwrite)`：
  - 文件名只取最后一段 + `safe_component` + 允许扩展名（mod `.jar`；资源包/光影/数据包 `.zip`；整合包 `.mrpack/.zip`）；
  - URL 必须是 HTTPS + `CONTENT_HOSTS`；必须 SHA-1；目标必须位于游戏目录/所选世界；拒绝磁盘根目录和 `%SystemRoot%`；`is_within` 再校验。
  - 目标目录：`mods`、`resourcepacks`、`shaderpacks`、`<world>/datapacks`、`modpacks`。
- `install_content()`：强制 `confirmed=True`；目标已存在且 SHA-1 一致时直接返回“已安装”；内容不同且未确认覆盖时拒绝；下载复用 `HttpClient.download_file`（分段、`.part`、SHA-1、原子替换、暂停/取消清理）。
- sidecar `.mc-launcher-content.json`：schema 1、相对路径为 key、最多 2000 条；损坏/缺字段时忽略，不阻塞安装；`is_content_installed()` 供 UI 标记。
- 数据包：`list_worlds()` 扫描 `<game>/saves/*/level.dat`；`validate_world_dir()` 必须存在 `level.dat`，否则拒绝。

整合包（`.mrpack`）：

- `validate_zip_archive()`：条目数 ≤ 20000、解压后总大小 ≤ 4 GB、单文件 ≤ 1 GB；拒绝加密、符号链接、`..`、绝对路径、驱动器、Windows 保留名。
- `read_mrpack()`：读取 `modrinth.index.json`（≤ 4 MB），校验 `formatVersion=1`、`name/versionId`、`dependencies`（minecraft/fabric-loader/forge/neoforge/quilt-loader）、`files[]`（path/hashes/downloads/fileSize/env）；文件路径不得在 `overrides/` 下；每个文件必须有 SHA-1 和至少一个允许主机的下载 URL。
- `build_modpack_plan()`：0.5.0 兼容函数，实例目录 `<game>/modpacks/<slug>-<versionId>`；新 UI/CLI 不再使用，改用 `core/modpack.py` 的 `build_instance_plan()`。
- `install_modpack()`：低层内容安装；先解压 `overrides/`、`client-overrides/`（可跳过已有文件），再按 `files[]` 下载/校验；`env.client=unsupported` 跳过；已存在且 SHA-1 一致跳过；未确认覆盖的差异文件记为失败；成功后写 `.mc-launcher-modpack.json`（`complete`、`launchable`、版本目录等）。失败聚合前 8 条后抛错。
- `download_and_install_modpack()`：0.5.0 兼容的“仅内容”下载入口；新入口为 `core/modpack.py` 的 `download_and_install_launchable_modpack()`，先下载 `.mrpack` 到缓存，再安装游戏/加载器并写版本 JSON。

UI（`mc_launcher/content_tab.py`）：

- 独立标签页“内容 / 资源”，不挤压现有下载页；顶部筛选（类型/来源/关键词/分类/游戏版本/加载器/排序），结果表（名称/作者/类型/分类/下载量/更新/已安装），详情（简介/项目链接/版本下拉/依赖/目标/进度/日志）。
- 异步：搜索/标签/分类/版本/依赖标题/安装全部在 daemon 线程，结果经 `queue` + `after(80)` 回 UI；`_search_gen` / `_version_gen` / `_install_gen` 丢弃过期结果。
- 搜索防抖 350 ms；Enter 立即搜索；数据包切换类型后强制显示“世界”下拉并可浏览选择；资源包/光影隐藏加载器/世界。
- 安装按钮只在有项目/版本/文件/URL/SHA-1 且非忙碌时可用；点击后弹出包含项目、版本、类型、文件、大小、目标的确认框；同名文件再确认覆盖；数据包无世界时不可安装。
- CurseForge Key 对话框：`show="*"`、只保存到本机 `config.json`；保存后清理旧 source 缓存并重新加载标签。
- 进度条与“内容日志”；取消按钮设置 `threading.Event`；安装完成刷新 sidecar/“已安装”；错误弹窗 + 日志给出“切换来源/清空筛选/检查网络/手动下载”等下一步。

CLI（`mc_launcher/launcher.py`）：

- `--content-search QUERY`（空字符串列出热门）、`--content-type`、`--content-source`、`--content-game-version`、`--content-loader`、`--content-category`、`--content-sort`、`--content-limit`。
- `--content-versions PROJECT`：只读列出并打印默认选择。
- `--content-install PROJECT`：`--content-version`、`--content-channel release|latest`、`--content-dir`、`--content-world`、`--yes`、`--dry-run`；打印计划后交互确认；非交互无 `--yes` 返回 2。
- `--curseforge-key` 或本机 `config.json` 的 `curseforge_api_key`；Key 不打印、不写日志。

模块边界：内容源不执行任何下载代码；只写游戏目录/世界/整合包实例；0.5.2 的 `core/modpack.py` 会注册可启动版本（Fabric/Forge/原版），NeoForge/Quilt 仍标记 `launchable=false`。

---

## 4. 网络安全设计

### 4.1 威胁模型

主要风险：

1. 恶意/被篡改的版本 JSON 让启动器访问任意 URL（SSRF）；
2. 下载到错误/损坏文件；
3. 远程路径穿越写出游戏目录；
4. 镜像/CDN 被劫持或返回错误内容；
5. Forge 安装器执行下载代码；
6. 启动器被误认为可远程管理；
7. 本地删除/清理功能误删用户数据；
8. 恶意 Java 清单/组件清单写入任意路径或诱导下载。

### 4.2 已实施控制

- HTTPS-only；初始 443；拒绝 userinfo/fragment/非法端口。
- 初始 URL 主机允许列表（Mojang/BMCLAPI/Fabric/Forge）。
- 重定向处理器逐个校验 Location；官方严格、镜像仅允许公网 HTTPS。
- DNS 解析检查，拒绝私网/回环/链路本地/IP 字面量重定向。
- SHA-1 + 大小校验；`.part` + 原子替换；失败删除/重试。
- 续传使用 `Range` 并校验 `Content-Range` 起点；校验失败的文件不会被续传复用。
- 分段下载：每段同样校验 URL/重定向/公网地址；只接受 `206` 与匹配的 `Content-Range`；合并后仍做完整大小 + SHA-1 校验；失败不替换正式文件。
- 路径穿越/Windows 保留名/绝对路径/驱动器检查。
- JSON 大小与条目数上限；索引对象数上限。
- Forge installer SHA-1 + UI 二次确认 + 固定参数列表，无 shell。
- Fabric 不执行下载 jar。
- 版本删除：只允许 `versions/` 直接子目录；拒绝链接/联接、隐藏目录、越界路径；运行中版本拒绝；先改名再删除。
- 缓存清理：只处理已知四类目标；每个路径 `resolve()` 后必须位于允许根目录内；不跟随链接；只删链接本身。
- Java 运行时：
  - 清单/组件/文件 URL 都走同一 HTTPS/允许列表/重定向策略；
  - 组件清单和每个文件必须有 SHA-1；组件清单还校验官方给出的大小；
  - 只接受 `raw`，拒绝 `link`；拒绝路径穿越、绝对路径、驱动器、保留名、重复路径、文件/目录冲突；
  - 文件数/总大小/单文件大小上限；安装记录中的路径同样校验；
  - `confirmed` 必须为真才下载；UI 复选框 + 二次确认；CLI 交互或 `--yes`；
  - 安装路径拒绝磁盘根目录和 Windows 系统目录；检查写入权限与磁盘空间；
  - 每个文件 `.part` + SHA-1 + 原子替换；取消/失败不写正式文件。
- 内容下载（0.5.0）：
  - 独立 `CONTENT_HOSTS`（Modrinth/CurseForge API + CDN），不并入游戏下载允许列表，版本 JSON 无法把游戏文件指向内容 CDN；
  - 内容 URL 在计划阶段和下载阶段都重新校验 HTTPS/主机/重定向公网地址；
  - 必须 SHA-1；文件名清洗、扩展名白名单、目标必须在游戏目录/世界内、拒绝盘符根和 Windows 目录；
  - ZIP/mrpack：条目数/总大小/单文件上限，拒绝加密、符号链接、`..`、绝对路径、驱动器、保留名；解压后再次 `is_within`；
  - 安装函数强制 `confirmed=True`；UI 二次确认、CLI 交互或 `--yes`；`--dry-run` 不写文件；
  - CurseForge Key 只存本机 `config.json`，不写日志/发布包。
- 无监听端口、无远程 API、无遥测；配置仅本机。
- TLS 默认上下文，最低 TLS 1.2，不提供跳过校验选项。

### 4.3 仍存在的信任边界

- BMCLAPI/CDN 是第三方；SHA-1 来自同一元数据，不能证明“发布者签名”。需要更强保证时用官方源。
- Forge 官方 installer 是执行代码；只能验证下载完整性和 SHA-1，不能审计其内部行为。
- Mojang Java 清单/组件同样来自 Mojang 元数据；SHA-1 不提供发布者签名，但比手工下载更难被中间人篡改。
- 本机缓存/配置可被本机攻击者修改；这不是远程攻击面。
- `.part`/`.part.segN` 续传文件会暂存未校验数据；只有最终 SHA-1 通过才会替换正式文件。
- 版本删除是永久删除，没有回收站/撤销；隔离存档会随版本文件夹一起删除。
- Java 下载会写入用户选择的目录；用户若选择共享目录，启动器不会清理其他 Java/文件，但同名文件会被替换（提示框已说明）。
- Modrinth/CurseForge 是第三方；项目/版本/文件元数据和 SHA-1 都来自同一 API，不能证明作者签名。CurseForge `downloadUrl` 允许作者禁止第三方分发，此时只能手动下载。
- `.mrpack` 的 `overrides` 会写入实例目录，可能包含任意脚本/配置；启动器只校验路径和大小，不审计内容。用户应只安装可信整合包。
- 已安装内容 sidecar 可被本机修改；它能提示“已安装”，但不能证明文件来源。
- 内容安装目标目录由用户选择（游戏目录内/世界），同名文件可能被覆盖；覆盖前 UI/CLI 会确认。

---

## 5. 问题与限制

### 5.1 P0（历史，已缓解）：沙箱写入权限

0.1.1 已加入写入预检；0.2.x/0.3.0/0.4.0 保留。请从资源管理器双击 exe，不要从 DSH 工作区/受限沙箱启动。

### 5.2 P1：Java 下载是“按需确认”，不是后台自动

0.4.0 **不会**在后台自动下载 Java，这是刻意设计：无匹配 Java 时提醒，用户打开 Java 管理、选择组件/路径/源并勾选确认后才下载。若希望“一键补齐”，仍需用户点击一次；这是可控性要求，不是缺陷。

### 5.3 P2：NeoForge / Quilt（0.6.0 已完成，边界仍存在）

已实现自动安装：NeoForge 1.20.1 走 legacy `net.neoforged:forge`，1.20.2+ 走现代 `neoforge`；Quilt 走 Meta profile。边界：NeoForge 镜像无官方 `.sha1` 时只做结构校验；Quilt 没有 BMCLAPI 镜像；版本前缀依赖 Minecraft 版本映射，安装器内部 `minecraft` 会二次校验。

### 5.4 P3：Forge 旧版本 / Java 8

Forge 1.12.2 等旧版本需要 Java 8 和旧 installer；当前逻辑会按版本 `javaVersion` 选 Java，但未实测。安装器参数 `--installClient` 对旧版本可能不同，需补测试。`jre-legacy` 是 Java 8u51，较旧；旧版游戏/模组可能需要自行下载新版 Java 8。

### 5.5 P4：Fabric 部分库没有发布 SHA-1

`intermediary` / `fabric-loader` 在 profile 中没有 sha1/size；下载后计算并记录实际哈希。首次下载依赖 HTTPS + Maven 坐标，后续检查可发现损坏。

### 5.6 P5：UI 仍以本地单实例为主

- 下载页、内容页与启动页共用游戏目录；
- 下载中关闭窗口会等待最多 5 秒；
- 0.6.0 已有进程内下载队列（默认并发 1、上限 3），但队列不跨重启保留；
- 即时安装与队列是两条路径，同一时间仍应避免对同一版本重复操作；
- 深度校验大版本需要几秒到几十秒；
- 内容页的结果/版本请求没有单独取消按钮，切换项目时旧结果按 generation 丢弃。

### 5.7 P6：测试目录

- `D:\game\.minecraft`：1.20.1 + Fabric + Forge + NeoForge 1.20.1-47.1.106 + NeoForge 21.11.48 + Quilt 0.27.0 + 其他版本；本轮新增 NeoForge/Quilt 测试版本，其余版本只读/深度校验。
- `_download_test\game`：1.0 全新安装（约 96 MB）。
- `_download_test\game-1.6.4`：1.6.4 + `virtual/legacy`（约 264 MB）。
- `_download_test\game-1.5.2`：1.5.2 + `resources/`（约 99 MB）。
- `_download_test\game-26.3`：26.3 中断续传测试（约 587 MB）。
- `_download_test\java-test`：0.4.0 下载的 Java 17.0.15（约 87 MB，403 文件）。
- `build\content-test-game`：0.5.0 临时游戏目录，含 JEI、Translations for Sodium、BSL、Terralith、`saves/TestWorld`；可整体删除。
- `build\live-cache`：0.5.0 实网测试缓存（标签、Fabulously Optimized `.mrpack`）；可整体删除。
- 如需回收磁盘，可删除整个 `_download_test`，不影响 `.minecraft`。

### 5.8 P7：续传的适用范围

- 续传依赖服务器支持 `Range`；服务器返回 200 时会从头覆盖，进度会归零重算（不会算错总量）。
- 分片按目标文件路径保留；如果版本/源内容变化（哈希变化），旧分片会在校验失败后删除并重下。
- 临时失败保留分片会占用磁盘；安装成功/校验失败/目标已完整时自动清理。

### 5.9 P8：分段下载限制

- 依赖服务器支持 `Range` 且返回 206；`200`、416、`Content-Range` 不匹配都会回退单线程。
- 分段只在目标 `.part` 不存在时启用；单流断点续传仍按原逻辑工作。
- 取消会删除分段，无法跨“取消”继续；进程被强制结束时留下的分段可在下次继续，但要求服务器内容未变化。
- 段数/并发过高可能被镜像限速；默认 6 文件 × 4 段，可在 UI/CLI 调低。
- 进度只显示聚合字节，不显示每段详情。
- **Java 运行时下载从 0.5.3 起使用配置的分段数**（≥8 MB 且服务器支持 Range），不再固定单流。
- 0.5.3 起暂停保留分片；取消删除本次下载文件与分片。

### 5.10 P9：版本删除限制

- 没有回收站/撤销；删除版本文件夹内的隔离存档会一并删除（确认框已提示）。
- 运行中的版本通过“UI 选中版本 + 进程存在”以及 Windows 文件占用拒绝；若游戏从其他启动器启动，改名会因占用失败并报错。
- 目标为符号链接/目录联接时直接拒绝，需用户手动处理。
- 删除是同步操作，大版本可能需要几秒；期间 UI 不显示进度条。

### 5.11 P10：缓存清理限制

- 只识别四类已知缓存；不清理未知的 `cache/<目录>`、`.tmp` 或第三方启动器缓存。
- `*.part` 清理按文件名匹配，不解析内容；用户自己命名为 `*.part` 的文件也会被删除。
- 大目录的 `rglob` 统计在机械硬盘上可能需要几秒；统计过程在 UI 线程同步执行。

### 5.12 P11：Java 运行时限制

- 只支持 Mojang 官方清单中的 Windows 组件（x64/ARM64）；Linux/macOS、其他发行版不自动安装。
- 只下载 `raw` 文件，不使用 lzma；Java 17 约 87 MB / 403 文件，Java 8 `jre-legacy` 约 143 MB / 192 文件；国内官方源可能较慢。
- 组件清单和文件都依赖 Mojang/BMCLAPI；BMCLAPI Java 清单首次请求可能较慢或超时，可切换官方源或稍后重试。
- 不支持“只下载不安装”“选择单个文件”“自定义 JVM 参数”；不支持断点续传之外的分段加速。
- 安装目录可以是任意有写权限的文件夹，但启动器重启后只自动扫描 `<游戏目录>/runtime` 和配置中记录的位置；其他目录需在启动页“浏览…”选择 `java.exe` 或再次打开 Java 管理。
- 安装记录文件可被本机修改；校验能发现安装后损坏，但不能证明来源。
- Java 下载支持分段与暂停；取消会删除本次文件和分片。再次安装会续传（暂停时）或重新下载（取消后），官方文件更新（SHA-1 变化）时旧分片会被删除重下。

### 5.13 P12：Java 版本推断

- 优先使用版本 JSON 的 `javaVersion.majorVersion`；缺失时按版本号推断（1.17→16、1.18-1.20.4→17、1.20.5+/1.21→21、26.x→21）。26.3 的 `javaVersion` 以实际 JSON 为准；若与 README 表格冲突以 JSON 为准。
- Java 8 组件只有 Mojang `jre-legacy`（8u51）；如游戏/模组要求更高 Java 8 小版本，请手动下载并导入。

### 5.14 P13：内容下载限制（0.5.3）

- 只支持 Modrinth / CurseForge 两个来源，不做聚合；CurseForge 需要 Key，且没有可用 Key 的完整实网验收。
- 整合包自动启动支持 **原版 / Fabric / Forge / NeoForge / Quilt**；NeoForge 1.20.1 的版本目录名为 `1.20.1-forge-<版本>`，1.20.2+ 为 `neoforge-<版本>`，Quilt 为 `quilt-loader-<版本>-<游戏版本>`。
- 整合包实例固定在 `versions/<实例>/`：版本 JSON 为 `versions/<实例>/<实例>.json`，`mods/config/saves` 与 `.mc-launcher-modpack.json` 直接放在版本目录；新安装不再创建嵌套 `.minecraft`。0.5.1 的嵌套旧实例仍可识别/修复。
- 加载器版本必须能在 Fabric Meta / Forge Maven 中找到；找不到时安装失败并提示，不会静默降级到其他版本。
- CurseForge 整合包 `manifest.json` 未适配；本地压缩包只接受 `.mrpack` 或包含 `modrinth.index.json` 的 ZIP；`downloadUrl=null` 的文件拒绝自动下载。
- 依赖只展示，不递归下载；版本冲突需用户自行处理。
- 数据包只能安装到已有世界（含 `level.dat`）；不能创建世界，不能自动启用资源包/光影。
- 内容文件按单个文件下载（复用 `.part`/SHA-1/取消/续传）；整合包 `files[]` 逐个串行下载。
- 0.5.3 起内容/整合包/Java 下载也使用配置的分段数（≥8 MB 且服务器支持 Range）；服务器忽略 Range 时自动回退单流。
- 0.5.3 暂停保留 `.part`/`.part.segN` 并可从断点继续；取消会删除本次下载的完整文件、`.part` 和分段。Forge 官方安装器执行阶段不能暂停，只能取消等待。
- 搜索/标签/版本列表有长度与大小上限；游戏版本下拉默认来自远程标签（约 900+ 项），首次加载需要网络。
- 同名文件覆盖前必须确认；sidecar 只记录最近 2000 条，超出后旧记录会被淘汰。
- 没有“已安装内容管理/卸载/更新”页面；删除仍需用户手动操作文件。

### 5.15 P14：0.5.x 实施结果（整合包可启动，已完成）

- 读取 `.mrpack` 的 `dependencies.minecraft` + `fabric-loader` / `forge`；无加载器按原版处理；
- 复用 `install_selected()` 安装对应游戏版本与加载器，再调用 `install_modpack()` 把内容写入隔离实例；
- 注册 `versions/<实例>/<实例>.json`，`inheritsFrom` 指向实际加载器 profile；`mcLauncher` 元数据记录整合包名、版本、加载器；
- 0.5.2 起版本目录本身就是游戏目录；`version_game_dir()` 在无 `.minecraft` 时回退到版本目录，版本隔离仍由 `mods/`、`.mc-launcher-modpack.json` 等标记识别；
- UI 安装完成自动刷新版本列表并选中新实例；CLI 打印启动命令；
- 新增“从压缩包安装…”，支持 `.mrpack` / 含 `modrinth.index.json` 的 ZIP；CLI `--modpack-archive`、`--modpack-name`、`--modpack-no-launch`；
- 已实网安装 Fabulously Optimized 5.2.8（Fabric 0.14.22 / 1.20.1 / 52 文件）到测试游戏目录，迁移到直接布局，修复 BMCLAPI Maven `+` 编码 404；
- 剩余：CurseForge `manifest.json`、实际进入标题界面由用户复验；NeoForge/Quilt 已在 0.6.0 补齐。

### 5.16 P15：0.6.0 限制（NeoForge / Quilt / 队列）

- **NeoForge 安装器 SHA-1**：BMCLAPI 的 NeoForge Maven 不提供 `.sha1`，官方 `maven.neoforged.net` 在本机 DNS 污染/不可达；启动器会警告并校验 ZIP 结构、`install_profile.json.minecraft` 与 `version.json.id`。这不是官方哈希校验，信任边界弱于 Forge。
- **NeoForge 版本映射**：`1.20.2+` 的版本前缀由 Minecraft 版本推导（`1.21.1 → 21.1.*`、`26.3 → 26.3.0.*`）；安装前会用安装器内部 `minecraft` 字段二次校验，但未知/未来版本仍可能没有匹配项。
- **Quilt 无镜像**：`meta.quiltmc.org` / `maven.quiltmc.org` 只能走官方，国内网络可能慢或失败；没有像 Fabric 那样的 BMCLAPI Meta 镜像。
- **队列不跨重启**：内存队列，关闭启动器即清空；暂停/取消按任务生效；Forge/NeoForge 安装器执行阶段不能暂停。
- **队列并发**：默认 1、UI 上限 3；同一目标文件有进程内锁，但不同任务仍共享带宽/磁盘。
- **即时安装与队列并存**：两者互不阻塞；同一游戏目录/版本同时操作仍可能产生重复校验或版本 JSON 竞争，建议一次只用一个入口。

---

## 6. 后续进展

### 6.1 立即待办

- [x] 0.4.0 Java 清单/组件与缓存
- [x] 0.4.0 确认后才下载（UI/CLI）
- [x] 0.4.0 选择组件/安装路径/下载源
- [x] 0.4.0 校验/补齐/安装记录
- [x] 0.4.0 导入已有 Java
- [x] 0.4.0 手动下载网址（Mojang + 发行版）
- [x] 0.4.0 无匹配 Java 提醒与启动前拦截
- [x] 19 个 Java 运行时测试 + 2 个回归测试（总计 90）
- [x] 真实网络 Java 17 安装、修复、校验
- [x] 零字节 `trusted.libraries` 修复与 `jre-legacy` 192 文件校验
- [x] Fabric 加载器列表官方/镜像并发修复
- [x] 更新 README/process/截图
- [x] 生成 `release\MinecraftLauncher-0.4.0-win64.zip`
- [x] 打包 exe 冒烟测试（标题 `Minecraft Launcher 0.4.0`）
- [x] 用户确认 0.4.0 测试完成、两个问题修复、功能确认完成
- [x] 0.5.0 `core/content.py`：Modrinth 搜索/分类/游戏版本/加载器/排序、版本选择、facets
- [x] 0.5.0 Mod/资源包/光影/数据包安装（确认、SHA-1、sidecar、路径安全）
- [x] 0.5.0 `.mrpack` 下载/解析/ZIP 安全/overrides/实例记录
- [x] 0.5.0 内容页 UI（筛选/结果/版本/依赖/目标/进度/取消/日志）
- [x] 0.5.0 CurseForge 可选 Key 适配与错误提示
- [x] 0.5.0 内容 CLI（搜索/版本/安装/dry-run/yes）
- [x] 61 个内容测试（总计 151）
- [x] Modrinth 实网五类搜索；JEI/资源包/光影/数据包下载与 SHA-1
- [x] Fabulously Optimized `.mrpack` 实网下载/解析
- [x] 更新 README/process/截图（content-tab/content-modpack/content-datapack；ui/download 更新）
- [x] 生成 `release\MinecraftLauncher-0.5.0-win64.zip`（13,556,619 字节 / 1007 条目）
- [x] exe 冒烟测试（标题 `Minecraft Launcher 0.5.0`，正常响应）
- [x] 0.5.1 `core/modpack.py`：`.mrpack` 依赖解析、隔离实例计划、版本 JSON、游戏+加载器编排
- [x] 0.5.1 整合包自动安装 Fabric/Forge/原版
- [x] 0.5.1 UI 安装后刷新并选中新版本；“从压缩包安装…”（.mrpack / ZIP）
- [x] 0.5.1 CLI `--modpack-archive`、`--modpack-name`、`--modpack-no-launch`
- [x] 0.5.1 修复 BMCLAPI Maven `+` 编码导致 Fabric 0.14.22 `sponge-mixin` 404
- [x] 0.5.1 新增 16 个测试（15 个整合包 + 1 个 Maven `+` 回归）
- [x] 0.5.1 实网完整安装 Fabulously Optimized 5.2.8 并启动到 Fabric 加载阶段
- [x] 0.5.1 发布 zip 与 exe 冒烟
- [x] 0.5.2 新安装直接以 `versions/<实例>` 为游戏目录（不再嵌套 `.minecraft`）
- [x] 0.5.2 0.5.1 嵌套旧实例兼容/修复；真实实例已迁移到直接布局
- [x] 0.5.2 新增 2 个布局测试（直接目录 + 旧布局复用；总计 169）
- [ ] 用户非沙箱复验 0.5.2 整合包实际进入标题界面
- [x] 0.5.2 发布 zip 与 exe 冒烟
- [x] 0.5.3 全下载移除 `segments=0`，内容/整合包/Java 使用配置分段数
- [x] 0.5.3 下载页/内容页/Java 窗口“暂停/继续”，保留 `.part`/分段
- [x] 0.5.3 取消删除本次下载文件与分片；暂停不删除
- [x] 0.5.3 新增 2 个暂停/取消测试（总计 171）
- [x] 0.5.3 发布 zip 与 exe 冒烟
- [x] 0.6.0 NeoForge legacy/现代版本映射、安装器 URL、BMCLAPI `/releases` 重写
- [x] 0.6.0 NeoForge installer 预取、结构校验、用户确认后执行
- [x] 0.6.0 Quilt Meta 列表/profile、库下载、`quilt-loader-<v>-<game>` 注册
- [x] 0.6.0 整合包依赖解析允许 NeoForge/Quilt 并注册可启动版本
- [x] 0.6.0 下载队列 core（顺序/并发/暂停/取消/失败隔离）与目标文件锁
- [x] 0.6.0 队列窗口、下载页/内容页/本地整合包入队
- [x] 0.6.0 新增 28 个测试（队列/加载器/锁/识别）；总计 200
- [x] 0.6.0 实网安装 NeoForge 1.20.1-47.1.106、NeoForge 21.11.48、Quilt 0.27.0 并深度/快速校验
- [x] 0.6.0 更新 README/process、版本 0.6.0
- [x] 0.6.0 发布 zip 与 exe 冒烟
- [x] 0.6.1 修复内容页游戏版本默认值（`base_game_version`）
- [x] 0.6.1 新增 1 个回归测试（总计 201）
- [x] 0.6.1 更新 README/process、重新打包与 exe 冒烟
- [x] 0.6.2 修复 Mojang 源下加载器客户端拒绝 BMCLAPI 镜像
- [x] 0.6.2 新增 1 个镜像允许列表回归测试（总计 202）
- [x] 0.6.2 更新 README/process、重新打包与 exe 冒烟
- [x] 0.6.3 加载器/整合包版本默认隔离（`inheritsFrom` 判定）
- [x] 0.6.3 更新隔离相关测试断言与 README/process
- [x] 0.6.3 重新打包与 exe 冒烟
- [ ] 用户非沙箱复验 NeoForge/Quilt 实际进入游戏与队列 UI
- [x] 0.7.0 `core/msauth.py`：设备代码、Xbox/XSTS/Minecraft 令牌链、刷新、错误映射
- [x] 0.7.0 `core/secure_store.py`：DPAPI 加密令牌、原子写、损坏检测、无明文回退
- [x] 0.7.0 GUI 账户行/微软登录对话框/自动刷新/退出登录
- [x] 0.7.0 CLI `--login-microsoft`/`--account-info`/`--logout-microsoft`/`--ms-client-id`/`--offline`
- [x] 0.7.0 启动参数使用正版 UUID/token/`userType=msa`；日志/CLI 输出对 `--accessToken` 打码
- [x] 0.7.0 新增 22 个测试（总计 224）；`compileall` 通过
- [x] 0.7.0 `.github/workflows/ci.yml`、`ci.ps1`、`build.ps1` Python 回退
- [x] 0.7.0 README/process 更新
- [x] 0.7.0 CI run `41206762835` 全部 success（Python 3.11/3.13 + PyInstaller）
- [x] 0.7.0 仓库公开并推送 `canmengG/cmmcluncher`
- [x] 2026-10-31 提交 Mojang Minecraft AppID 审核
- [x] 审批通过后完成微软实网登录，并以正版账户启动 1.20.1 并加入正版验证服务器
- [x] 登录验收通过后打包 0.7.0、更新 SHA-256/exe 冒烟与截图
- [x] 下载队列持久化与重启恢复（已合并 `main` `6700c70`，231 测试通过）
- [x] CurseForge `manifest.json` 本地整合包导入支持（已合并 `main` `56dea2c`，236 测试通过；无真实 Key 实网验收）
- [x] 0.8.0 发版：升版本、236 测试与 `ci.ps1`、`build.ps1` 打包、SHA-256 与包内 README 一致性校验、exe 冒烟（`Minecraft Launcher 0.8.0`）

### 6.2 0.5.x 实施结果（0.5.0 → 0.5.3）

> 本节取代 0.5.0 的原始设计稿。旧稿中的“整合包只整理、不可启动”“内容只能单流下载”“暂停留到 0.6.0”等表述已经过时，统一以本节和 §6.4/§6.5/§6.6 的实施记录为准。

**用户需求**：增加 Mod、整合包、数据包、资源包、光影包下载；必须支持版本选择、搜索、分类和来源选择；后续追加整合包可启动、本地 `.mrpack`/ZIP 安装、所有下载多线程、暂停/继续、取消删除。

**实际完成**：

- **0.5.0 内容中心**：Modrinth 搜索/分类/游戏版本/加载器/排序/版本选择；CurseForge 可选 Key；Mod/资源包/光影/数据包安全安装；内容页与 CLI；SHA-1、sidecar、ZIP 安全。
- **0.5.1 整合包可启动**：解析 `.mrpack` 的 `dependencies`，自动安装 Minecraft + Fabric/Forge/原版，注册版本 JSON 并自动选中；本地 `.mrpack`/含 `modrinth.index.json` 的 ZIP 安装；NeoForge/Quilt 仅整理内容并标记 `launchable=false`。
- **0.5.2 直接版本目录**：新实例直接使用 `versions/<实例>/` 作为游戏目录，版本 JSON、`mods/`、`config/`、`saves/`、`.mc-launcher-modpack.json` 同级；0.5.1 的嵌套 `.minecraft` 旧实例仍可修复。
- **0.5.3 下载控制**：游戏文件、加载器依赖、Java、内容、整合包归档/内容全部使用配置的分段数；下载页/内容页/Java 窗口支持暂停/继续；取消删除本次下载文件、`.part` 和 `.part.segN`，暂停保留。
- **0.5.4 Fabric Maven 修复**：Fabric profile 库的 `maven.fabricmc.net` URL 优先替换为 BMCLAPI Maven，官方作为回退；修复 `intermediary` 等官方超时导致 Fabric 安装失败。

**安装布局**：

```text
versions/<实例>/
  <实例>.json              # inheritsFrom = 实际加载器 profile
  mods/ config/ saves/ ...  # 版本目录本身就是隔离游戏目录
  .mc-launcher-modpack.json
```

- 旧 `<game>/modpacks/` 仅保留给 0.5.0 兼容函数，不再作为新 UI/CLI 安装目标。
- 删除 `versions/<实例>` 会同时删除该整合包的 mods/config/saves，不影响共享 `libraries`/`assets` 或其他版本。

**下载控制语义**：

- 分段条件：文件 ≥ 8 MB 且服务器支持 `Range`；否则自动回退单流。分段失败也会回退，不会留下未校验的正式文件。
- 暂停：停止读取，保留 `.part`/`.part.segN`，继续时从断点恢复。
- 取消：停止所有并发任务，删除本次下载完成的文件、当前 `.part` 和分段；操作前已存在且校验通过的文件不在清理集合内。
- Forge 官方安装器执行阶段无法暂停，只能取消等待；这是安装器子进程的限制。

**测试与实网验证**：

- `py -m unittest discover -v`：**171 个测试通过**；`compileall` 通过。
- Fabulously Optimized 5.2.8（Fabric 0.14.22 / 1.20.1）实网完整安装：52 文件 / 25.8 MB + 27 overrides；迁移到直接版本目录；启动到 Fabric 加载阶段（日志 `Loading Minecraft 1.20.1 with Fabric Loader 0.14.22`）。
- 暂停/取消单元测试覆盖：暂停时线程阻塞且不落盘、继续后完成；暂停中取消删除 `.part`。
- 0.5.3 发布包与 exe 冒烟通过；实际进入标题界面/非沙箱复验仍待用户。

**0.6.0 已完成（原“仍未完成”项）**：

- NeoForge、Quilt 自动安装（见 §6.8）；
- 多任务下载队列（排队/并发上限/每任务暂停取消，见 §6.8）。

**仍未完成（后续版本）**：

- CurseForge `manifest.json` 整合包适配；
- Java lzma、微软登录、CI、Linux/macOS；
- Forge/NeoForge/Quilt 整合包的真实网络安装/启动验证（各加载器安装链路已分别实测，整合包编排由 fixture 覆盖）。

### 6.3 0.5.x 回归检查清单

#### 0.5.0

- [x] `py -m unittest discover -v`：151 个通过
- [x] `py -m compileall -q mc_launcher`
- [x] `--content-search jei --content-type mod --content-game-version 1.20.1 --content-loader fabric`（Modrinth 38 个结果）
- [x] `--content-versions jei ...`（212 个版本，默认 release `15.56.0.205`）
- [x] `--content-install jei ... --dry-run`（只打印计划，退出 0，不写文件）
- [x] 实网安装 JEI/Translations for Sodium/BSL/Terralith，SHA-1 全部通过
- [x] 数据包安装到临时世界 `saves/TestWorld/datapacks`
- [x] Fabulously Optimized `.mrpack` 下载/解析（52 文件 / 25.8 MB）
- [x] UI：内容页实网搜索、版本下拉、目标、安装按钮、安装完成
- [x] 截图 `content-tab.png`、`content-modpack.png`、`content-datapack.png`；`ui.png`、`download-tab.png` 更新为 0.5.0
- [x] 打包 zip 包含 README/screenshots，排除 debug.log/.venv
- [x] 打包 exe 冒烟：窗口标题 `Minecraft Launcher 0.5.0`
- [ ] 用户非沙箱复验内容下载/整合包

#### 0.5.1

- [x] `py -m unittest discover -v`：167 个通过
- [x] `py -m compileall -q mc_launcher tests`
- [x] Fabulously Optimized 5.2.8 实网完整安装（Fabric 0.14.22 / 52 文件 / 25.8 MB / 27 overrides）
- [x] `versions/Fabulously-Optimized-5.2.8/.minecraft` 隔离目录；marker `launchable=true`；49 mod / 26 config
- [x] `--list-versions --details` 显示 `Fabric 0.14.22` / 25.8 MB / 隔离
- [x] `--game-version Fabulously-Optimized-5.2.8 --dry-run` 使用隔离 `--gameDir`
- [x] 本地 `.mrpack` `--dry-run` 不创建游戏目录；UI“从压缩包安装…”按钮存在
- [x] 修复 BMCLAPI Maven `+` 编码 404 并加回归测试
- [x] 生成 `release\MinecraftLauncher-0.5.1-win64.zip`（13,578,431 字节 / 1007 条目；SHA-256 `304186B0D53AEBECADFE59B6BEC9DCC8E5E028495DC5A2AE81DF40B6DAC2D7F9`）
- [x] exe 冒烟：窗口标题 `Minecraft Launcher 0.5.1`，进程正常响应
- [ ] 用户非沙箱实际进入整合包游戏/复验本地压缩包安装

#### 0.5.2

- [x] `py -m unittest discover -v`：169 个通过
- [x] `py -m compileall -q mc_launcher tests`
- [x] 新建实例 `game_dir == version_dir`（`versions/<实例>`），不再创建 `.minecraft`
- [x] 0.5.1 嵌套 `.minecraft` 实例仍可识别并复用其游戏目录
- [x] 真实 `Fabulously-Optimized-5.2.8` 已从 `.minecraft` 迁移到版本目录；版本 JSON/marker/mods 同级
- [x] `--game-version Fabulously-Optimized-5.2.8 --dry-run` 的 `--gameDir` 指向版本目录
- [x] `--list-versions --details` 显示 `Fabric 0.14.22` 与隔离状态
- [x] 启动到 Fabric 加载阶段（`Loading Minecraft 1.20.1 with Fabric Loader 0.14.22`）
- [x] 生成 `release\MinecraftLauncher-0.5.2-win64.zip`（13,578,203 字节 / 1007 条目；SHA-256 `2189356657E25B24EEAF2BF9E8D4DA029D71051EB4C4BEC666B392191C7634D0`）
- [x] exe 冒烟：窗口标题 `Minecraft Launcher 0.5.2`，进程正常响应
- [ ] 用户非沙箱实际进入标题界面

#### 0.5.3

- [x] `py -m unittest discover -v`：171 个通过
- [x] `py -m compileall -q mc_launcher tests`
- [x] 内容/整合包/Java 下载路径不再出现 `segments=0`
- [x] 下载页、内容页、Java 窗口均有“暂停/继续”按钮
- [x] 暂停保留 `.part`/`.part.segN`，继续后完成
- [x] 暂停中取消删除 `.part`；取消删除本次下载文件与分片
- [x] 生成 `release\MinecraftLauncher-0.5.3-win64.zip`（13,583,536 字节 / 1007 条目；SHA-256 `EF9F8EB8F94258FBD2238FF197BC3D3E2C6EED1DB726866E5848E9449ABAE2F2`）
- [x] exe 冒烟：窗口标题 `Minecraft Launcher 0.5.3`
- [ ] 用户非沙箱复验暂停/取消与整合包进入标题界面

#### 0.5.4

- [x] `py -m unittest discover -v`：172 个通过
- [x] `py -m compileall -q mc_launcher tests`
- [x] Fabric profile 库 URL 优先 BMCLAPI Maven，官方回退
- [x] 1.21.11 + Fabric 0.19.3 的 `intermediary` URL 顺序验证
- [x] 生成 `release\MinecraftLauncher-0.5.4-win64.zip`（13,585,530 字节 / 1007 条目；SHA-256 `42B9265BFBB4360B140207BB73B6B85B2018D67E94BC5302C97D8F434E3D3AEC`）
- [x] exe 冒烟：窗口标题 `Minecraft Launcher 0.5.4`
- [ ] 用户复验 Fabric 1.21.11 安装

#### 0.6.0

- [x] `py -m unittest discover -v`：200 个通过
- [x] `py -m compileall -q mc_launcher tests`
- [x] NeoForge legacy（1.20.1-47.1.106）实网安装 + 3675 文件校验 + `--verify --fast`
- [x] NeoForge 现代（21.11.48 + 1.21.11）实网安装 + 4695 文件校验 + 启动 dry-run
- [x] Quilt（0.27.0 + 1.20.1）实网安装 + 3653 文件校验 + 版本详情
- [x] 队列核心测试与 UI 冒烟（入队/暂停/继续/完成刷新）
- [x] 生成 `release\MinecraftLauncher-0.6.0-win64.zip`（13,619,670 字节 / 1007 条目；SHA-256 `780C146E9BA7AFD3C139A334A9B6FC7B5DFD2CBB0E1526770D901D9D71744E1E`）
- [x] exe 冒烟：窗口标题 `Minecraft Launcher 0.6.0`
- [ ] 用户非沙箱复验 NeoForge/Quilt 进入游戏、队列实际下载

#### 0.6.1

- [x] `py -m unittest discover -v`：201 个通过
- [x] `py -m compileall -q mc_launcher tests`
- [x] 新增 `base_game_version()` 与回归测试（modpack → loader → vanilla）
- [x] 真实目录 UI 冒烟：内容页默认 `26.2`（选中 `fabulously-optimized-14.1.1`）
- [x] 生成 `release\MinecraftLauncher-0.6.1-win64.zip`（13,620,896 字节 / 1007 条目；SHA-256 `91972BA4739EE661F5AFC43B47F93DA31E367FF979AF4D095397E0E8F00D3008`）
- [x] exe 冒烟：窗口标题 `Minecraft Launcher 0.6.1`
- [ ] 用户复验内容页默认游戏版本与实际下载

#### 0.6.2

- [x] `py -m unittest discover -v`：202 个通过
- [x] `py -m compileall -q mc_launcher tests`
- [x] 新增加载器镜像允许列表回归测试
- [x] 真实网络验证 Mojang 源 + NeoForge 元数据成功
- [x] 生成 `release\MinecraftLauncher-0.6.2-win64.zip`（13,621,178 字节 / 1007 条目；SHA-256 `684E5E2945863670A9A3FE1387F828F08B18243ECBB89CE7FB0C040982606F20`）
- [x] exe 冒烟：窗口标题 `Minecraft Launcher 0.6.2`
- [ ] 用户复验 Mojang 源下 NeoForge 实际下载安装

#### 0.6.3

- [x] `py -m unittest discover -v`：202 个通过
- [x] `py -m compileall -q mc_launcher tests`
- [x] `has_isolated_game_data()` 把 `inheritsFrom` 版本视为默认隔离
- [x] 真实目录验证 NeoForge/Quilt/Forge/Fabric 均为隔离
- [x] `--dry-run` 验证 NeoForge/Quilt 的 `--gameDir` 指向版本目录
- [x] 生成 `release\MinecraftLauncher-0.6.3-win64.zip`（13,623,033 字节 / 1007 条目；SHA-256 `FBFE9A85CA3B697A883F8468923D8004892BBB9B9B3EC7161601378EAC0F54EC`）
- [x] exe 冒烟：窗口标题 `Minecraft Launcher 0.6.3`
- [ ] 用户复验 NeoForge/Quilt 实际启动不再读取共享 mods

#### 0.4.0 基线（保留，已于 2026-10-31 由用户确认）

- [x] 90 个测试通过；Java 17.0.15 403 文件 / 86.9 MB；`--verify-java` 403 通过
- [x] 未确认下载退出 130；`--dry-run` 只打印计划
- [x] `jre-legacy` 192 文件（含 0 字节）通过；Fabric 元数据并发修复
- [x] Java 管理 UI/CLI、截图、0.4.0 打包、exe 标题冒烟、用户确认

### 6.4 0.5.1 历史记录（嵌套 `.minecraft`，已被 0.5.2 取代）

**设计**：整合包不再放进 `<game>/modpacks/`，而是成为普通版本：

```text
versions/<实例>/
  <实例>.json              # inheritsFrom = 实际加载器 profile
  .minecraft/              # 隔离游戏目录
    mods/ config/ saves/ resourcepacks/ ...
    .mc-launcher-modpack.json
```

- `core/modpack.py` 负责依赖解析、实例计划、游戏+加载器安装、版本 JSON、内容-only 分支；
- `core/content.py` 的 `ModpackPlan`/`ModpackOutcome` 增加 `version_dir`/`version_id`/`launchable`/`loader_label`，marker 由 `write_modpack_marker()` 统一写入；
- `content_tab.py` 安装完成设置 `app._preferred_version` 并刷新版本列表；新增“从压缩包安装…”，读取索引后显示预览，确认才安装；
- `launcher.py` 新增 `--modpack-archive`、`--modpack-name`、`--modpack-no-launch`；`--content-install ... --content-type modpack` 也走可启动路径；
- 版本隔离完全复用 `version_game_dir()`/`has_isolated_game_data()`：看到 `.minecraft` 即使用隔离目录，删除版本会连同整合包内容一起删除。

**兼容**：旧 `build_modpack_plan()` 的 `<game>/modpacks` 路径与 `install_modpack()` 保留，避免破坏 0.5.0 测试/调用；新 UI/CLI 一律走 `modpack.py` 的隔离实例。

**验证命令**：

```powershell
py -m unittest discover -v                    # 167 passed
py -m compileall -q mc_launcher tests
py .\launcher.py --game-dir "D:\game\.minecraft" `
  --modpack-archive build\live-cache\fabulously-optimized.mrpack --dry-run
py .\launcher.py --game-dir "D:\game\.minecraft" `
  --game-version Fabulously-Optimized-5.2.8 --dry-run
py .\launcher.py --game-dir "D:\game\.minecraft" --list-versions --details
```

**实网结果**：Fabulously Optimized 5.2.8（Fabric 0.14.22 / 1.20.1）安装成功；52 个文件 / 25.8 MB + 27 个 overrides；`versions/Fabulously-Optimized-5.2.8/.minecraft` 含 49 个 mod、26 个 config 文件；marker `launchable=true`、`complete=true`；版本详情显示 `Fabric 0.14.22`；启动 dry-run 的 `--gameDir` 指向隔离目录；实际启动 25 s 进程保持运行，`logs/latest.log` 显示 `Loading Minecraft 1.20.1 with Fabric Loader 0.14.22`。

**修复**：Fabric 0.14.22 的 `sponge-mixin-0.12.5+mixin.0.8.5` 在 BMCLAPI Maven 上只有字面 `+` 路径，原 `_maven_url()` 把 `+` 编码成 `%2B` 导致 404；改为 `safe="/+"` 并加回归测试。

**剩余**：NeoForge/Quilt 自动安装、CurseForge `manifest.json`、实际进入游戏与非沙箱 exe 复验。

### 6.5 0.5.2 实施记录（直接版本目录）

**用户反馈**：安装时可以直接以 `versions/<实例>` 为游戏主要目录，不需要再添加 `.minecraft` 文件夹。

**改动**：

- `build_instance_plan()` 新实例的 `game_dir` 从 `version_dir / ".minecraft"` 改为 `version_dir`；
- 版本 JSON、`mods/`、`config/`、`saves/`、`.mc-launcher-modpack.json` 全部位于 `versions/<实例>/`；
- `ISOLATION_MARKERS` 增加 `.mc-launcher-modpack.json`，即使整合包为空也能识别为隔离版本；
- `_existing_instance_game_dir()` 先查版本目录、再查旧 `.minecraft`；0.5.1 实例修复时继续使用旧目录；
- UI 目标/确认文案和 CLI 目标改为版本目录本身；
- 测试更新：新布局 `game_dir == version_dir`、无 `.minecraft`；新增旧布局复用测试。

**验证**：

- `py -m unittest discover -v`：169 个通过；
- 真实 `Fabulously-Optimized-5.2.8` 已迁移：`.minecraft` 内容上移、删除空目录、marker `game_dir` 更新；
- `--dry-run` 的 `--gameDir` 为 `versions\Fabulously-Optimized-5.2.8`；
- 实际启动 25 s，日志仍为 `Loading Minecraft 1.20.1 with Fabric Loader 0.14.22`。

**兼容**：0.5.1 旧实例保留 `.minecraft` 布局，可继续修复/启动；新安装一律直接布局。

### 6.6 0.5.3 实施记录（多线程 / 暂停 / 取消清理）

**需求**：所有下载都能多线程；增加暂停；取消时删除已下载文件。

**实现**：

- `net.py` 新增 `PauseToken`，`download_file(pause=...)` 在打开连接前、单流读取每个 chunk、分段任务、分段合并时检查；暂停时阻塞并保留 `.part`/`.part.segN`，取消时抛出 `CancelledError` 并删除分片。
- 移除内容/Java 路径上的 `segments=0`；`get_content_source(segments=...)`、Java UI/CLI 都使用配置的分段数。
- `install_plan`/`install_selected`/`install_fabric`/`install_forge`/`prefetch_forge_libraries`/`install_java_runtime`/`install_content`/`install_modpack`/`modpack.py` 全链路增加 `pause` 参数。
- 取消清理：`download_file` 删除 `.part`/分段；`_download_tasks`、Java 安装、内容/整合包安装记录本次成功下载的路径并在取消时删除；已有且校验通过的文件不在清理集合内。
- UI：下载页、内容页、Java 管理窗口新增“暂停/继续”按钮；取消文案改为“本次下载的文件和未完成分片已删除”。
- 测试：新增暂停时线程阻塞、继续完成、暂停中取消删除 `.part` 的测试；总计 171。

**验证**：`py -m unittest discover -v` 171 通过；`py -m compileall -q mc_launcher tests` 通过；0.5.3 exe 窗口标题 `Minecraft Launcher 0.5.3` 冒烟通过。

**限制**：暂停/取消是按当前安装/下载操作生效；已经完成的旧文件不会因为后续取消而回滚。Forge 安装器执行阶段本身无法暂停，只能取消等待。

### 6.7 0.5.4 修复记录（Fabric Maven 超时）

**用户日志**：Fabric 1.21.11 + Loader 0.19.3 安装时，`intermediary-1.21.11.jar` 只尝试 `https://maven.fabricmc.net/...`，两次读取超时，导致安装失败。

**原因**：Fabric profile 的库条目使用 `library.url = https://maven.fabricmc.net/`；`_check_urls()` 只在所选源提供重写时生成镜像 URL。选择 Mojang 官方源时列表只有官方地址，BMCLAPI 没有进入回退链。

**修复**：`install._fabric_library_urls()` 对 `maven.fabricmc.net` 的库 URL 始终生成 BMCLAPI Maven 地址并排在第一位，官方地址保留为回退；SHA-1 仍会校验。验证 1.21.11 的 `intermediary` URL 顺序为 BMCLAPI → 官方；实际重跑安装成功，最终 4677 个文件校验通过。

**测试**：新增 SourcePolicy 回归测试，总计 172 个通过。

### 6.8 0.6.0 实施记录（NeoForge / Quilt + 下载队列）

**需求**：NeoForge / Quilt 自动安装；多任务下载队列（用户确认：队列覆盖内容下载，默认并发 1，NeoForge 无官方 SHA-1 时使用结构校验）。

**NeoForge 实现**：

- `mirrors.py` 重写表改为 `(host, base, strip_prefix)`，新增 `maven.neoforged.net/releases/...` → `bmclapi2.bangbang93.com/maven/...`。
- `loaders.py`：`neoforge_artifact()`（1.20.1 legacy / 其他现代）、`neoforge_version_prefixes()`（`1.21.1 → 21.1.`、`26.3 → 26.3.0.`）、`fetch_neoforge_builds()`、`neoforge_installer_official_url()`、`install_neoforge()`。
- 抽取 `_install_with_installer()`：原版前置 → 下载安装器（Forge 强制 SHA-1，NeoForge 可选）→ 读取 `install_profile.json` / `version.json` 校验目标与 ID → Java 选择 → 预取依赖 → 执行 `--installClient` → 本地补齐/校验。
- `prefetch_forge_libraries()` 支持 `fallback_maven` / `url_resolver` / `label`；NeoForge 依赖固定 BMCLAPI Maven 优先。首次预取失败（实测 `de.siegmar:fastcsv:2.0.0`）会再重试一轮。
- `_installer_sha1_optional()` 在镜像/官方都没有 `.sha1` 时返回 `None` 并写入警告；随后做 ZIP/JSON 结构校验。

**Quilt 实现**：

- `fetch_quilt_loaders()`（Meta v3，按版本排序，稳定通道取最新非 `-beta`）、`fetch_quilt_profile()`、`build_quilt_plan()`、`install_quilt()`。
- 复用 `_build_profile_plan()`；`maven.fabricmc.net` 库仍由 `_fabric_library_urls()` 镜像优先，`org.quiltmc:*` 走官方 Quilt Maven。

**整合包**：`LAUNCHABLE_LOADERS` 加入 `neoforge`/`quilt`，`resolve_modpack_dependencies()` 不再返回 `launchable=false`；`install_instance()` 通过 `install_selected()` 安装对应加载器。

**队列实现**：

- 新增 `core/taskqueue.py`：`TaskQueue` 调度线程、任务状态（queued/running/paused/cancelling/succeeded/failed/cancelled）、并发上限、每任务 `cancel`/`PauseToken`、进度快照、`stop()`。
- `net.py`：`destination_lock()` 按目标路径串行化 `download_file()`，避免同路径 `.part` 并发写；引用计数回收锁。
- UI：下载页“加入队列/下载队列…”；内容页“加入队列”；本地整合包确认框可加入队列；`_DownloadQueueDialog` 表格与暂停/继续/取消/移除/清空/并发控件；关闭窗口不停止队列；应用退出时取消并等待最多 5 秒。
- 队列覆盖：原版/加载器安装、Mod/资源包/光影/数据包、在线整合包、本地整合包。

**验证**：

- `py -m unittest discover -v`：**200 通过**；`py -m compileall -q mc_launcher tests` 通过。
- NeoForge 1.20.1-47.1.106：3675 文件全部通过；`--verify --fast` 通过；启动 dry-run 使用 Java 17。
- NeoForge 21.11.48 + 1.21.11：4695 文件全部通过；启动 dry-run 使用 Java 22。
- Quilt 0.27.0 + 1.20.1：3653 文件全部通过；`--list-versions --details` 显示 `Quilt`。
- 队列 UI 冒烟：窗口/表格/入队/暂停/继续/完成刷新正常。

**限制**：见 §5.16。

### 6.9 0.6.1 修复记录（内容页游戏版本默认值）

**问题**：打开“内容 / 资源”页时，游戏版本筛选默认显示所选实例 ID（例如 `fabulously-optimized-14.1.1`），而不是真正的 Minecraft 版本。

**原因**：`content_tab.refresh_context()` 直接使用 `app.selected_version.version_id` 初始化筛选值；对整合包/加载器实例，这个值是实例目录名，不是游戏版本。

**修复**：

- `core/version.py` 新增 `base_game_version(root, summary)`：沿 `inheritsFrom` 链取最后一个父版本（无父版本时返回自身 ID）。
- `content_tab` 使用 `base_game_version()`，并对 `root_info` 为空的情况回退到版本 ID。
- 新增回归测试：`test-pack-1.0 → fabric-loader-0.19.5-1.20.1 → 1.20.1`。

**验证**：真实目录 `fabulously-optimized-14.1.1` 内容页默认 `26.2`；`neoforge-21.11.48` → `1.21.11`；`quilt-loader-0.27.0-1.20.1` → `1.20.1`；201 个测试通过。

### 6.10 0.6.2 修复记录（Mojang 源下 NeoForge 元数据被允许列表拒绝）

**用户日志**：

```text
无法下载元数据。
  - https://bmclapi2.bangbang93.com/maven/net/neoforged/neoforge/maven-metadata.xml：
    下载地址不在允许的主机列表中：bmclapi2.bangbang93.com
  - https://maven.neoforged.net/releases/.../maven-metadata.xml：网络错误：timed out
```

**原因**：下载源选择“Mojang 官方源”时，`DownloadSource.allowed_hosts` 不包含 `bmclapi2.bangbang93.com`；但 NeoForge/加载器代码为保证国内可用，始终把 BMCLAPI Maven 放在第一顺位。`fetch_neoforge_builds()` 使用了调用方传入的严格客户端（只允许 Mojang 主机），于是镜像 URL 被 `validate_url` 拒绝，随后官方主机又超时。

**修复**：

- `mirrors.loader_allowed_hosts(source)`：加载器客户端允许“所选源 + BMCLAPI 镜像”，`mojang.allowed_hosts` 本身保持严格。
- `loaders._client()` 使用该集合并关闭严格重定向（BMCLAPI 会 302 到公网 CDN；重定向目标仍必须是公网 HTTPS）。
- `loaders._fabric_http()` 始终构造允许官方 Meta + BMCLAPI 的元数据客户端，不再复用调用方的严格客户端；NeoForge/Quilt 元数据与 profile 也改用它。
- UI 下载页/队列与 CLI 的安装客户端改用 `loader_allowed_hosts()`，确保 NeoForge 安装器和预取依赖能使用镜像。

**验证**：`get_source("mojang")` + 严格 `HttpClient` 调用 `fetch_neoforge_builds("1.21.11")` 返回 46 个版本（最新/稳定 `21.11.48`）；新增回归测试检查镜像 URL 通过允许列表；202 个测试通过。

### 6.11 0.6.3 修复记录（加载器版本读取共享 mods）

**问题**：启动 NeoForge / Quilt 版本时，游戏目录仍是 `D:\game\.minecraft`，因此会直接读取共享的 `.minecraft/mods`，而不是版本自己的 Mod。

**原因**：`has_isolated_game_data()` 只检查版本文件夹里是否已有 `mods/`、`saves/`、`logs/` 等游戏数据。刚安装的 NeoForge/Quilt/Forge/Fabric 版本只有版本 JSON 和安装清单，没有任何标记，于是“版本隔离”自动关闭，游戏回退到共享根目录。

**修复**：

- `paths.has_isolated_game_data()` 增加版本 JSON 判定：只要版本声明了 `inheritsFrom`（加载器/整合包 profile），就默认视为隔离版本。
- 因此 NeoForge、Quilt、Forge、Fabric 等版本即使尚未生成任何游戏数据，也默认使用 `versions/<版本>/` 作为游戏目录。
- 仍可手动取消“版本隔离”复选框，显式恢复共享 `.minecraft` 布局。
- 版本详情中的“隔离”列同步显示为“是”，与默认启动行为一致。

**验证**：

- `neoforge-21.11.48`、`quilt-loader-0.27.0-1.20.1`、`1.20.1-forge-47.4.0`、`fabric-loader-0.19.3-1.21.11` 的 `has_isolated_game_data` 均为 True。
- `--dry-run`：NeoForge 的 `--gameDir` 为 `F:\...\versions\neoforge-21.11.48`，Quilt 为 `F:\...\versions\quilt-loader-0.27.0-1.20.1`，`isolated: true`。
- 202 个测试通过；`compileall` 通过。

### 6.12 0.6.3 用户验收（2026-10-31）

- 用户确认 **0.6.3 在沙箱外可正常启动**。
- 0.6.3 的加载器默认隔离修复生效：NeoForge/Quilt 使用 `versions/<版本>/` 作为游戏目录，不再读取共享 `.minecraft/mods`。
- 当前发布包 `release\MinecraftLauncher-0.6.3-win64.zip`（13,623,033 字节 / SHA-256 `FBFE9A85CA3B697A883F8468923D8004892BBB9B9B3EC7161601378EAC0F54EC`）即为用户复验的版本。
- 下一阶段尚未开始：Java lzma、微软登录、CI、Linux/macOS、CurseForge `manifest.json`、Forge 旧版本/Java 8 实网验证、NeoForge/Quilt 整合包实网安装与队列持久化等。

### 6.13 0.7.0 候选实施记录（微软登录 / CI，2026-10-31；历史，结果见 §6.15）

**用户决策**：按方案 B 推进——CI + 微软 OAuth 全链路（含 UI），用户提供 Azure client ID 并由用户完成实网登录复验；Java lzma 暂不启用。

**Azure client ID**：`<client-id>`（公开标识，不是密钥；登录成功后会写入本机 `config.json` 的 `ms_client_id`，也可用 `--ms-client-id` 或 `MC_LAUNCHER_MS_CLIENT_ID`）。真实 `devicecode` 请求成功，说明公共客户端流和个人账户端点配置正确。

**微软登录实现**：

- `core/msauth.py`：`request_device_code` → `poll_device_code`（`authorization_pending`/`slow_down`/`expired_token`/`authorization_declined`）→ `authenticate_xbox` → `authorize_xsts` → `login_with_xbox` → `fetch_profile`；`refresh_account`/`ensure_account_fresh` 在启动前刷新；XSTS `2148916233`（无 Xbox 账户）、`2148916238`（儿童账户）、`2148916235`（地区）映射为中文提示；profile 404 表示没有 Java 版。
- `core/secure_store.py`：`CryptProtectData`/`CryptUnprotectData`（ctypes，当前 Windows 用户 + 固定 entropy），原子写 `%APPDATA%\MinecraftLauncher\account.dat`；DPAPI 不可用或解密失败时不落明文，只保留内存会话。
- `core/settings.py`：`config.json` 读写与 client ID 优先级（显式参数 > 环境变量 > 配置）。
- `core/models.py`：新增 `MicrosoftAccount`（token 字段 `repr=False`）与 `LaunchOptions.account`。
- `core/launch.py`：MSA 使用 `account.uuid`/`account.access_token`/`userType=msa`/`auth_xuid`/`clientid`；离线仍用 `offline_uuid_hex` 和 `accessToken=0`。
- GUI：账户行“微软登录…/退出登录”、`_MicrosoftLoginDialog`（后台线程轮询、显示/复制代码、打开浏览器、取消）、登录后锁定玩家名、启动前自动刷新、刷新失败提示重新登录。
- CLI：`--login-microsoft`、`--account-info`、`--logout-microsoft`、`--ms-client-id`、`--offline`；`--dry-run` 输出 `account` 字段，`command`/`command_line` 的 `--accessToken` 打码。
- 安全：认证主机独立于下载允许列表（`login.microsoftonline.com`、`user.auth.xboxlive.com`、`xsts.auth.xboxlive.com`、`api.minecraftservices.com`）；POST 仍走 HTTPS/主机/重定向/公网地址检查；token 不写 config/日志；UI 启动命令日志打码。

**CI 实现**：

- `.github/workflows/ci.yml`：Windows runner，Python 3.11/3.13 matrix，`python -m unittest discover -v` + `compileall`；`package` job 在测试通过后 `pip install -r requirements-dev.txt`、`build.ps1 -NoZip`、上传 `dist/MinecraftLauncher`。
- `ci.ps1`：本地等价 test job（`py`）。
- `build.ps1`：新增 `-Python` 参数；无 `.venv` 时回退到 `python`，供 CI 使用。
- CI 验证：已推送到 `canmengG/cmmcluncher` 公开仓库；run `41206762835` 的 Python 3.11/3.13 测试与 PyInstaller package 全部 success。首次失败为 Windows 短路径（`RUNNER~1`）与 `Path.resolve()` 长路径断言不一致，已在相关测试临时根路径上修复。

**Java lzma 评估（本轮不添加）**：

| 组件 | raw | lzma 覆盖 | 实际下载 | 节省 |
|---|---:|---:|---:|---:|
| `java-runtime-gamma` | 86.9 MB | 31.8 MB（185/403 文件） | 66.9 MB | 23.0% |
| `jre-legacy` | 143.2 MB | 131.9 MB（158/192 文件） | 43.0 MB | 70.0% |
| `java-runtime-delta` | 94.5 MB | 35.3 MB（187/402 文件） | 71.5 MB | 24.3% |

结论：不是功能必需；Java 17 节省有限，收益主要在 Java 8；会新增压缩下载、流式解压、解压后 raw SHA-1/大小校验、原子替换、暂停/取消/清理和解压炸弹上限。本轮保持 raw 路径，后续若做需默认 raw 回退并在新临时目录实网验证。

**验证**：

- `py -m unittest discover -v`：224 通过；`py -m compileall -q mc_launcher tests` 通过。
- 真实 `devicecode` 请求成功（`https://www.microsoft.com/link`，900 秒有效）；用户完成浏览器登录后，Microsoft/Xbox/XSTS 链通过，`login_with_xbox` 返回 **HTTP 403**，响应体 `{"errorMessage":"Invalid app registration","path":"/authentication/login_with_xbox"}`。账号截图确认拥有 Minecraft: Java，因此原因是 **Azure 应用未获 Minecraft Services allowlist 批准**，不是账号所有权；未保存令牌。代码已把该错误单独映射为可操作提示。
- CLI `--dry-run`：离线/临时 DPAPI 微软账户两种路径均成功，token 已打码。
- UI 冒烟：账户行状态正确；登录对话框已创建；完整成功登录待 allowlist 批准后复验。
- 上传前脱敏：`screenshots/ui.png` 已把玩家名 `<玩家名>` 和 `F:\game...` 替换为 `Steve` / `D:\game\.minecraft`；README/process 的测试路径改为通用路径；真实 client ID 从文档/测试移到 `<client-id>`/假 GUID。
- 未打包 0.7.0；0.6.3 发布包/SHA 未变。

**Minecraft AppID 审核（已提交，等待结果）**：

- 当前官方入口：[Java Edition Game Service API Review or Application Process](https://help.minecraft.net/hc/en-us/articles/16254801392141-Java-Edition-Game-Service-API-Review-or-Application-Process)。
- Microsoft Q&A 上开发者给出的当前申请表单：<https://forms.cloud.microsoft/Pages/ResponsePage.aspx?id=v4j5cvGGr0GRqy180BHbR-ajEQ1td1ROpz00KtS8Gd5UNVpPTkVLNFVROVQxNkdRMEtXVjNQQjdXVC4u>（来自 2026-08 的 Minelys 案例，提交后由 Mojang Enforcement 邮件确认 allowlist）。
- **2026-10-31 已提交申请**（Application ID + Tenant ID 由用户填写；Tenant ID 未写入仓库）。等待 Mojang Enforcement 的批准邮件/allowlist 生效。
- 批准前同一个 client ID 始终 403；**不要反复重投**，先检查邮箱（含垃圾箱）和 allowlist 状态。
- 批准后无需改代码，直接用真实 client ID 重试即可；真实 ID 见本机 `%APPDATA%\MinecraftLauncher\HANDOFF.local.md` 和 `config.json` 的 `ms_client_id`，不在公开仓库。

**剩余 / 下一步**：

1. 等待 allowlist 批准邮件；确认 Application ID 已加入 allowlist；
2. 批准后运行 `py .\launcher.py --login-microsoft --ms-client-id <真实 client ID>`；
3. `py .\launcher.py --account-info` 确认账户；GUI 启动 1.20.1 并确认正版服务器/皮肤；
4. 登录验收通过后升 `APP_VERSION=0.7.0`、打包、更新 SHA-256/exe 冒烟/截图；
5. 之后再做 Java lzma（可选）、Linux/macOS、CurseForge `manifest.json`、Forge 旧版本/Java 8、队列持久化。

### 6.14 最终交接（2026-10-31，等待 Mojang allowlist；历史，已由 §6.15 取代）

**当前状态**

- 发布包仍是 `release\MinecraftLauncher-0.6.3-win64.zip`（13,623,033 字节 / 1007 条目 / SHA-256 `FBFE9A85CA3B697A883F8468923D8004892BBB9B9B3EC7161601378EAC0F54EC`）；**0.7.0 未打包、未改 APP_VERSION**。
- 源码在 0.6.3 基础上新增微软登录、DPAPI 令牌存储、CI；**224 个测试通过**；GitHub Actions run `41206762835` 的 Python 3.11/3.13 测试与 PyInstaller package 全部 success。
- 公开仓库：<https://github.com/canmengG/cmmcluncher>；`main` 已推送。remote 使用 SSH（`git@github.com:canmengG/cmmcluncher.git`），并添加了仓库级写权限 deploy key `Minecraft Launcher push`（本地 `~/.ssh/id_ed25519_canmengG`）；不需要时可在 Settings → Deploy keys 删除。
- 本机细节（真实 client ID、测试目录 `<test-game-dir>`、审批状态）在 `%APPDATA%\MinecraftLauncher\HANDOFF.local.md`；该文件不在仓库。`%APPDATA%\MinecraftLauncher\config.json` 的 `ms_client_id` 也已写入真实 client ID。
- 仓库已脱敏：无真实 token/client secret/account.dat；`screenshots/ui.png` 的 `<玩家名>` 和本地路径已替换；文档用 `<client-id>`，测试用假 GUID。

**新会话接手顺序**

1. 读 `process.md` §0、§1、§2、§6 和 README，再读本机 `%APPDATA%\MinecraftLauncher\HANDOFF.local.md`。
2. `py -m unittest discover -v`（应为 224 通过）；`py -m compileall -q mc_launcher tests`。
3. `git status` / `git log --oneline -3`；确认远程 `origin/main` 与本地一致。
4. 检查审批邮件/allowlist。**未批准前不要改版本号、不要重新打包、不要反复提交申请。**
5. 批准后按 §6.13 的登录步骤实网验证；成功后再做 0.7.0 发布。

**审批通过后的验收命令**

```powershell
py .\launcher.py --login-microsoft --ms-client-id "<真实 client ID>"
py .\launcher.py --account-info
py .\launcher.py --game-dir "<test-game-dir>" --game-version 1.20.1 --dry-run
py -m unittest discover -v
powershell -NoProfile -ExecutionPolicy Bypass -File .\ci.ps1
```

**禁止/注意**

- 未获 allowlist 前不要把登录失败误判为“账号没有 Java 版”；应检查 `errorMessage` 是否为 `Invalid app registration`。
- 不要把真实 client ID、`config.json`、`account.dat`、`HANDOFF.local.md` 提交进公开仓库。
- 0.7.0 打包前必须完成：真实登录成功、正版服务器/皮肤确认、再更新 README/process/截图/SHA-256。

---

### 6.15 0.7.0 实网验收与发布（2026-11-03）

**触发**：用户确认 Mojang allowlist 审批已完成，要求完成登录/启动/正版服务器验收并发布 0.7.0。

**验收过程**：

- `py .\launcher.py --login-microsoft --ms-client-id <真实 client ID>`：打印设备代码与 `https://www.microsoft.com/link` 后，用户完成浏览器登录，进程退出码 0 并输出“登录成功”；`%APPDATA%\MinecraftLauncher\account.dat`（1912 字节，DPAPI）与 `config.json` 的 `ms_client_id` 已写入。
- `py .\launcher.py --account-info`：显示账户、UUID、令牌有效期约 24 小时、client ID；不打印令牌内容。
- 启动：用保存的微软账户 + Java 17 构建 1.20.1 启动计划；命令含 `--uuid <正版 UUID>`、`--userType msa`、`--accessToken <redacted>`；客户端日志 `Setting user: <玩家名>`、`Backend library: LWJGL 3.3.1`、`Sound engine started`，进入主菜单。
- 正版服务器：公开服务器（Hypixel `mc.hypixel.net`、CubeCraft）均提示 1.20.1 版本过低；改为本机官方 1.20.1 服务端（`piston-data` 下载，47,791,053 字节，SHA-1 校验通过），`online-mode=true` 启动后客户端以 `--quickPlayMultiplayer 127.0.0.1:25565` 进入；服务端日志 `UUID of player <玩家名> is <UUID>`、`logged in with entity id 218`、`joined the game`，证明 Mojang 会话校验通过。
- 备注：登录响应未返回 `xid`，保存账户的 `xuid` 为空；1.20.1 正版服务器校验不依赖该字段（登录与加入均通过），后续若做 Realms/遥测可再补。

**发布**：

- `APP_VERSION` 0.6.3 → 0.7.0；`py -m unittest discover -v` **224 通过**，`compileall` 通过。
- `build.ps1` 打包：`release\MinecraftLauncher-0.7.0-win64.zip`，13,696,427 字节 / 1008 条目，SHA-256 `88CC4B0118623CF589908006EE89373F4C2FDA3519CE12C07DE666EBB978B2E4`。
- exe 冒烟：`dist\MinecraftLauncher\MinecraftLauncher.exe` 窗口标题 `Minecraft Launcher 0.7.0`，进程 `Responding=True`。
- 截图更新：`screenshots/ui.png`（微软账户已登录，演示账户名 Steve、游戏目录 `D:\game\.minecraft`）、`screenshots/ms-login.png`（设备代码对话框；代码与 client ID 替换为占位符，避免泄露真实 client ID 或可用于登录的代码）。
- 文档：README 更新为 0.7.0 已发布；process 更新 §0/§1/§2/§6/§7；真实账户名/UUID、client ID 不写入公开仓库。
- 推送：提交 `2f92574`；GitHub Actions run `41586310681`（Python 3.11/3.13 测试 + PyInstaller package）全部 success。

**后续**：Java lzma（可选）、Linux/macOS、CurseForge `manifest.json`、Forge 旧版本/Java 8、NeoForge/Quilt 整合包实网、队列持久化。

---

### 6.16 项目迁移与 Antigravity 交接（2026-11-29）

- 迁移时全部文件（21,690 个 / 785,303,953 字节，含 `.git`、`.venv`、`build`、`dist`、`release`、`screenshots`）从 `D:\wd\deepseek-harness\default-workspace` 迁移到 `F:\project\mclunch`；原目录已清空。迁移后新增 `AGENTS.md`、`HANDOFF.local.md` 等，当前约 21,701 个文件。
- 迁移后校验：`git status` 干净、HEAD 仍为 `61d59e8`、`py -m unittest discover` 224 通过、`compileall` 通过、`.venv` 的 pip 与 PyInstaller 6.22.3 可用、0.7.0 发布包 SHA-256 未变（`88CC4B01…`）。
- 本机交接细节写入项目根目录 `HANDOFF.local.md`（已加入 `.gitignore`，不随公开仓库发布）；`%APPDATA%\MinecraftLauncher\HANDOFF.local.md` 也已同步更新。
- 代码、版本号与发布包均未改动；后续在 Antigravity 中打开 `F:\project\mclunch` 继续。

---

### 6.17 下载队列持久化与重启恢复（2026-11-29，分支 `solo/queue-persistence`）

- **模式与基线**：单代理 A（Antigravity 独立），从 `main`（`f1fd5b3`）开分支 `solo/queue-persistence`；当前 `APP_VERSION` 保持 `0.7.0`，未重打包发布包（合并与发布由用户确认后再统一升版本、打包并同步包内 README）。
- **核心改动**：
  - `mc_launcher/core/taskqueue.py`：新增 `queue_state_path()`（`%APPDATA%\MinecraftLauncher\queue.json`）、`schema: 1` 原子写持久化（`.tmp` + `os.replace`）、读取体积上限（4 MB）与损坏/非法条目安全回退告警；支持 `stop(..., preserve_pending=True)` 退出前先以 `paused` 落盘再安全中止运行中线程；重启恢复统一为 `paused` 状态（避免启动静默拉取流量）并新增 `resume_all()`；新增 4 类任务纯 JSON 规格序列化与安全重校验函数（`install` / `content` / `modpack online` / `modpack archive`），不落盘微软令牌或 CurseForge API Key，恢复时重走 HTTPS/允许列表/SHA-1/路径穿越校验。
  - `mc_launcher/app.py`：接入 `state_path` 与统一 `_build_queue_runner()`；启动日志提示恢复数量或告警；`_DownloadQueueDialog` 新增“全部继续”按钮并更新说明；`_on_close()` 使用 `preserve_pending=True` 保存未完成队列。
  - `mc_launcher/content_tab.py`：顺带修复 `_install()` 与 `_enqueue_selected()` 中未定义变量 `game_dir`（应为 `self._game_dir()`）的缺陷，保证隔离版本下内容入队与直接安装路径一致。
  - `tests/test_taskqueue.py`：新增 7 个单元测试，覆盖退出保存与重启恢复、`resume_all`、崩溃恢复（`running`→`paused`）、完成/取消/移除清理、损坏/超大/部分非法文件回退，以及 4 类任务 `spec` 往返与安全重校验（不含密钥、拒绝非法主机/HTTP/路径穿越/缺 SHA-1）。
  - `README.md` / `process.md`：同步队列跨重启持久化与安全边界说明。
- **验证**：
  - `py -m unittest tests.test_taskqueue -v`：18 通过；
  - `py -m unittest discover -v`：**231 个测试全部通过**（原基线 224 + 新增 7）；
  - `py -m compileall -q mc_launcher tests` 与 `.\ci.ps1`：通过；
  - 隔离 `%APPDATA%` 的 Tkinter UI 冒烟：启动恢复 1 条任务为 `paused`、队列弹窗“全部继续”可用、退出后 `queue.json` 保留该暂停任务。
- **下一步**：
  1. 用户评审 `git diff main...solo/queue-persistence` 并决定是否合并到 `main`；
  2. 如合并后准备发版（例如 `0.7.1` / `0.8.0`），需升 `APP_VERSION`、`build.ps1` 重打包（使包内 README 与仓库一致）、更新 SHA-256 与 exe 冒烟；
  3. 后续候选阶段：Java `lzma` 压缩下载（带 raw 回退）、CurseForge `manifest.json` 本地整合包导入、Linux/macOS 或 Forge 旧版本/Java 8 实网。

---

### 6.18 CurseForge `manifest.json` 本地整合包导入支持（2026-11-29，分支 `solo/curseforge-modpack`）

- **模式与基线**：单代理 A（Antigravity 独立）；先将 `solo/queue-persistence` 快进合并到 `main`（`6700c70`）并推送 `origin/main`，随后从 `main` 开分支 `solo/curseforge-modpack`。当前 `APP_VERSION` 保持 `0.7.0`，未重打包。
- **核心改动**：
  - `mc_launcher/core/content.py`：新增 `CurseForgeManifestFile`、`read_curseforge_manifest()`、`read_modpack_archive()`（`read_mrpack()` 兼容代理），支持识别 CurseForge `manifest.json`（校验 `manifestType=minecraftModpack`、`manifestVersion=1`、`minecraft.version`、`modLoaders` 映射 Forge/Fabric/NeoForge/Quilt 及未知加载器兜底、自定义 `overrides` 目录名路径穿越校验、正整数 `projectID`/`fileID` 校验）。
  - `mc_launcher/core/content.py`：`CurseForgeSource` 新增 `_post_json()` 与 `resolve_manifest_files()`（批量 `POST /v1/mods/files`，按 200 分批；校验 `modId==projectID`、HTTPS + `CONTENT_HOSTS`、SHA-1、`safe_component` 与 `.jar`/`.zip` 扩展名；`.jar` 放 `mods/`，`.zip` 放 `resourcepacks/`；对 `downloadUrl=null`、缺失 SHA-1、非法主机/扩展名或未返回条目拒绝自动下载并写入手动清单）；`install_modpack()` 按 `index.overrides_dir` 解压覆盖文件，有 Key 时下载允许文件，无 Key 或存在受限文件时生成 `<实例>/curseforge-manual-downloads.txt`（重装补齐后自动清理），marker 记录 `format` 与 `manual_files`。
  - `mc_launcher/core/modpack.py`：`resolve_modpack_dependencies()` 对未知加载器返回 `launchable=False` 与明确提示；`install_instance()` / `install_modpack_archive()` 透传 `curseforge_api_key` / `curseforge_source`；`format_instance_plan()` 显示整合包格式与 CurseForge 条目数。
  - `mc_launcher/launcher.py` / `mc_launcher/content_tab.py` / `mc_launcher/app.py`：CLI `--modpack-archive`（含 `--dry-run` 与 `--curseforge-key`）、UI“从压缩包安装…”和队列本地整合包任务均接入 `curseforge_api_key`（运行时从本机 `config.json` 读取，不写入 `queue.json`）。
  - `tests/fixtures/content/curseforge_manifest.json` 与 `tests/test_modpack.py`：新增 fixture 与 5 个单元测试，覆盖加载器映射与自定义 `overrides`、安全拒绝（路径穿越/非法类型与版本/zip-slip）、无 Key 安装与手动清单、有 Key 批量解析与 5 类不安全/受限条目过滤 + 补齐清理、以及 `format_instance_plan` 与 CLI `--dry-run`。
  - `README.md` / `process.md`：同步文档与边界说明（明确标注无真实 CurseForge API Key 的完整实网验收）。
- **验证**：
  - `py -m unittest tests.test_modpack -v`：22 通过；
  - `powershell -NoProfile -ExecutionPolicy Bypass -File .\ci.ps1`（含 `py -m unittest discover -v` 与 `py -m compileall -q mc_launcher tests`）：**236 个测试全部通过**（231 + 新增 5），字节码编译通过。
- **下一步**：
  1. 用户评审 `git diff main...solo/curseforge-modpack` 并决定是否合并到 `main`；
  2. 决定是否现在发版（例如 `0.8.0`：升 `APP_VERSION`、跑 `build.ps1` 重打包同步包内 README、更新 SHA-256 与 exe 冒烟），或继续下一个功能阶段（如 Java `lzma` 压缩下载）后统一发版。

---

### 6.19 0.8.0 合并与发布（2026-11-29）

- **合并**：将 `solo/curseforge-modpack` 快进合并到 `main`（`56dea2c`）并清理本地临时分支。
- **版本与文档**：`APP_VERSION` 从 `0.7.0` 升至 `0.8.0`；在打包前先同步 `README.md`（保证包内 README 与仓库逐字节一致）。
- **验证与打包**：
  - `py .\launcher.py --version` → `0.8.0`；
  - `powershell -NoProfile -ExecutionPolicy Bypass -File .\ci.ps1`：**236 个单元/安全测试全部通过**，`compileall` 通过；
  - `powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1`：构建 `dist\MinecraftLauncher\MinecraftLauncher.exe` 并打包 `release\MinecraftLauncher-0.8.0-win64.zip`（**13,725,575 字节 / 1008 条目**，SHA-256 `FBB74F312756789F1DE2686C47F9187DA5CBDA4345096D4D08B0B8ADC925B787`）；校验包内 `README.md` 与仓库 `README.md` 逐字节一致；
  - exe 冒烟（隔离临时 `APPDATA`）：窗口标题 `Minecraft Launcher 0.8.0`，`Responding=True`，无提前退出并正常关闭。
- **下一步**：等待用户提出下一阶段需求（候选项含 Java `lzma`、Linux/macOS、Forge 旧版本/Java 8 实网、CurseForge 真实 API Key 实网验收等）。

---

## 7. 交接检查清单

- [x] 安全 HTTP 层
- [x] Mojang/BMCLAPI 源选择
- [x] 正式版/快照/远古版本
- [x] 原版下载
- [x] 完整性检查/补齐
- [x] 续传/重试/进度加固（0.2.1）
- [x] Fabric 安装
- [x] Forge 安装 + 镜像预取 + 启动修复（0.2.2）
- [x] 旧版 virtual/map_to_resources
- [x] UI 下载页
- [x] 版本管理（详情/打开/删除，0.3.0）
- [x] 缓存清理（统计/分类/保护，0.3.0）
- [x] 多线程分段下载（回退/取消/续传，0.3.0）
- [x] Java 运行时清单/组件（0.4.0）
- [x] Java 用户确认后下载、可选路径/源、取消（0.4.0）
- [x] Java 校验/修复/扫描/导入/手动网址（0.4.0）
- [x] Java UI/CLI/无匹配提醒（0.4.0）
- [x] 内容源 Modrinth 搜索/分类/版本（0.5.0）
- [x] 内容安装 Mod/资源包/光影/数据包/整合包（0.5.0）
- [x] 内容页 UI + CLI（0.5.0）
- [x] CurseForge 可选 Key（0.5.0，未实网验收）
- [x] 整合包可启动：依赖解析 + 游戏/加载器 + 隔离版本（0.5.1/0.5.2）
- [x] 本地 `.mrpack`/ZIP 安装 UI + CLI（0.5.1/0.5.2）
- [x] 新实例直接以 `versions/<实例>` 为游戏目录（0.5.2）
- [x] 0.5.1 嵌套 `.minecraft` 旧实例兼容（0.5.2）
- [x] BMCLAPI Maven `+` 编码修复（0.5.1）
- [x] 全下载使用配置的分段数（0.5.3）
- [x] 暂停/继续：下载页/内容页/Java（0.5.3）
- [x] 取消删除本次文件与分片（0.5.3）
- [x] Fabric Maven 库优先 BMCLAPI（0.5.4）
- [x] NeoForge 自动安装（legacy + 现代，0.6.0）
- [x] Quilt 自动安装（0.6.0）
- [x] 整合包支持 NeoForge/Quilt 可启动（0.6.0）
- [x] 多任务下载队列（core/UI/内容/整合包，0.6.0）
- [x] 目标文件锁（0.6.0）
- [x] 内容页游戏版本默认值修复（0.6.1）
- [x] 加载器镜像允许列表修复（0.6.2）
- [x] 加载器版本默认隔离（0.6.3）
- [x] CLI
- [x] 202 个测试
- [x] README/process.md 更新（截图沿用 0.5.0）
- [x] 0.5.4 发布 zip（13,585,530 字节 / 1007 条目；SHA-256 `42B9265BFBB4360B140207BB73B6B85B2018D67E94BC5302C97D8F434E3D3AEC`）
- [x] 0.5.4 exe 窗口标题冒烟（`Minecraft Launcher 0.5.4`）
- [x] 0.6.0 发布 zip 与 SHA-256（见 §2.1）
- [x] 0.6.0 exe 窗口标题冒烟（`Minecraft Launcher 0.6.0`）
- [x] 0.6.1 发布 zip 与 SHA-256（见 §2.1）
- [x] 0.6.1 exe 窗口标题冒烟（`Minecraft Launcher 0.6.1`）
- [x] 0.6.2 发布 zip 与 SHA-256（见 §2.1）
- [x] 0.6.2 exe 窗口标题冒烟（`Minecraft Launcher 0.6.2`）
- [x] 0.6.3 发布 zip 与 SHA-256（见 §2.1）
- [x] 0.6.3 exe 窗口标题冒烟（`Minecraft Launcher 0.6.3`）
- [x] 0.7.0 候选：微软登录 core/GUI/CLI/DPAPI/22 个测试（总计 224）
- [x] 0.7.0 候选：CI workflow、`ci.ps1`、`build.ps1` Python 回退
- [x] 0.7.0 候选：README/process 更新
- [x] 0.7.0 候选：GitHub Actions run `41206762835` 全部 success
- [x] 0.7.0 候选：仓库公开并推送 `canmengG/cmmcluncher`
- [x] 2026-10-31 提交 Mojang Minecraft AppID 审核
- [x] 2026-11-03 allowlist 获批：微软实网登录 + 正版 1.20.1 启动 + `online-mode` 服务器加入
- [x] 0.7.0 打包/SHA-256/exe 冒烟（13,696,427 字节 / 1008 条目；`88CC4B01…`；标题 `Minecraft Launcher 0.7.0`）
- [x] 0.7.0 截图更新（`ui.png`、`ms-login.png`）
- [x] 0.8.0 下载队列持久化与重启恢复（+7 测试，总计 231；隔离 UI 冒烟通过）
- [x] 0.8.0 CurseForge `manifest.json` 本地整合包导入（+5 测试 + fixture，总计 236；无真实 Key 实网验收）
- [x] 0.8.0 打包/SHA-256/包内 README 校验/exe 冒烟（13,725,575 字节 / 1008 条目；`FBB74F31…`；标题 `Minecraft Launcher 0.8.0`）
- [x] 任务列表已清空（§0.5）
- [x] 非沙箱双击 0.4.0 exe 完整复验（用户确认）
- [x] 非沙箱双击 0.6.3 exe / NeoForge / Quilt 读取自身 mods 复验（用户确认可正常启动）

0.8.0 在 0.7.0 基础上新增下载队列持久化与 CurseForge `manifest.json` 本地整合包导入，236 个测试与 `ci.ps1` 全部通过，发布包 13,725,575 字节 / 1008 条目（包内 README 与仓库一致），exe 冒烟标题 `Minecraft Launcher 0.8.0`。后续未完成项见 §6.2 / §6.19。

> 0.8.0 发布包 SHA-256：`FBB74F312756789F1DE2686C47F9187DA5CBDA4345096D4D08B0B8ADC925B787`（13,725,575 字节 / 1008 条目）

> 0.7.0 发布包 SHA-256：`88CC4B0118623CF589908006EE89373F4C2FDA3519CE12C07DE666EBB978B2E4`（13,696,427 字节 / 1008 条目）

> 0.6.3 发布包 SHA-256：`FBFE9A85CA3B697A883F8468923D8004892BBB9B9B3EC7161601378EAC0F54EC`（13,623,033 字节 / 1007 条目）
> 0.6.2 发布包 SHA-256：`684E5E2945863670A9A3FE1387F828F08B18243ECBB89CE7FB0C040982606F20`（13,621,178 字节 / 1007 条目）
> 0.6.1 发布包 SHA-256：`91972BA4739EE661F5AFC43B47F93DA31E367FF979AF4D095397E0E8F00D3008`（13,620,896 字节 / 1007 条目）
> 0.6.0 发布包 SHA-256：`780C146E9BA7AFD3C139A334A9B6FC7B5DFD2CBB0E1526770D901D9D71744E1E`（13,619,670 字节 / 1007 条目）
> 0.5.4 发布包 SHA-256：`42B9265BFBB4360B140207BB73B6B85B2018D67E94BC5302C97D8F434E3D3AEC`（13,585,530 字节 / 1007 条目）
> 0.5.3 发布包 SHA-256：`EF9F8EB8F94258FBD2238FF197BC3D3E2C6EED1DB726866E5848E9449ABAE2F2`（13,583,536 字节 / 1007 条目）
> 0.5.2 发布包 SHA-256：`2189356657E25B24EEAF2BF9E8D4DA029D71051EB4C4BEC666B392191C7634D0`（13,578,203 字节 / 1007 条目）
> 0.5.1 发布包 SHA-256：`304186B0D53AEBECADFE59B6BEC9DCC8E5E028495DC5A2AE81DF40B6DAC2D7F9`（13,578,431 字节 / 1007 条目）
> 0.5.0 发布包 SHA-256：`FE824BA317FFF9C102AEE1F940E10DE6E69647A98853EDE658DD3331076160AF`（13,556,619 字节 / 1007 条目）
> 0.4.0 发布包 SHA-256：`76B9E6C2BD69B6C92B43860B63CDE0C9613D975E3422EBB0B2FFDA2A2EBCD9DD`

---

## 8. 0.9.0 – 0.13.0 版本变更、安全扩展与验证记录

> 以下内容完整保留 `0.9.0` 至 `0.13.0` 的逐版本能力、安全策略演进、下载源/加载器实现机制与验收明细。

### 8.1 逐版本能力摘要与验证记录

#### 0.13.0（2026-12-05，网络安全减法、UI 精简与 CurseForge 构建期内置）

- **网络安全减法底座（`solo/net-security-slim`）**：删除 `core/net.py` 中的 DNS 预解析、公网 IP 检查与 `_dns_cache`（解决 Clash FakeIP / TUN 代理误杀）；移除普通下载与图标的 6 套 CDN 域名白名单、`strict_redirects` 与 `mirrors.loader_allowed_hosts()` 补丁，仅保留最小凭据/更新白名单（`AUTH_HOSTS`、`CURSEFORGE_API_HOSTS`、`UPDATE_HOSTS`）；收敛为单一 `validate_url`（支持非标 HTTPS 端口），并在 `SafeRedirectHandler` 新增跨主机重定向自动剥离 `Authorization` / `x-api-key`。
- **多线程设置合并、UI 干净化与 Java 单次确认（`solo/ui-download-polish`）**：下载页将「文件并发」与「大文件分段」合并为单一步进器「多线程下载」（1–16，默认 8；`1` 走单线程关闭分段，`>1` 自动映射 `segments=min(4, N)`）；清理侧边栏、下载页、内容页、队列页多余解释性文案；`JavaRuntimeDialog` 移除冗余复选框改为单次汇总弹窗确认。
- **CurseForge 构建期混淆注入与实网验收（`solo/curseforge-builtin`）**：新增纯标准库 `core/cf_key.py`（随机掩码 SHA-256 计数流 XOR 混淆），`build.ps1` 与 `release.yml` 在构建期注入临时 `_cf_builtin.py`（`--hidden-import`）并于 `finally` 自动清理；删除 `CurseForgeKeyDialog` 与「CurseForge Key…」按钮；`preflight.ps1` 新增 `.env.local` / `_cf_builtin.py` 禁入库与 bcrypt Key 防泄露扫描；完成 CurseForge 分类/搜索/版本/整合包批量解析/图标/Mod SHA-1 完整实网验收。
- **验证与打包**：**277 个单元/UI 冒烟/安全测试全部通过**；`compileall`、`ruff check`、`ci.ps1` 与 `preflight.ps1 -Release` 通过；刷新 4 张脱敏 `0.13.0` 截图；exe 冒烟标题 `Minecraft Launcher 0.13.0`。

#### 0.12.1（2026-12-01，全仓减法重构与交互收口）

- **GUI 下载通路统一收口至后台队列**：下载页与内容页所有安装/整合包导入操作统一经由 `TaskQueue` 后台执行，支持暂停/继续/取消、实时速度/ETA 与断点持久化，删除 ~720 行重复直装线程、进度/暂停/取消控件与旧“下载队列…”按钮；保留「检查完整性」页内执行。
- **代码瘦身与去重**：净删 3,146 行冗余/死代码与 6 个过期文件（含 `minecraft_releases.py`、`app.py`、`content_tab.py` 兼容门面、`ui/dialogs/java_links.py` 等），精简 `core/content/__init__.py` 63 个未使用导出；将跨模块重复的符号链接检测、目录清理、原子写盘、文件校验、弹窗置顶与日志格式化收敛至既有基础模块。
- **交互与 CLI 精简**：移除二级弹窗 `JavaLinksDialog`（改为“官网下载 Java”一键打开 Adoptium 官网）；`mc_launcher/launcher.py` 聚焦启动、安装/校验、微软账户、崩溃诊断与更新检查，裁剪 1,088 行与 GUI 重叠的重型交互 CLI（CurseForge 在线 API 与本地 `manifest.json` 完整保留）。
- **验证与打包**：**272 个单元/UI 冒烟/安全测试全部通过**；`py -m compileall -q mc_launcher tests`、`py -m ruff check mc_launcher tests`、`.\ci.ps1` 与 `.\scripts\preflight.ps1 -Release` 通过；`mc_launcher/core/` 与 `launcher.py` 通过递归 AST 纯标准库边界校验；exe 冒烟标题 `Minecraft Launcher 0.12.1`。

#### 0.12.0（2026-12-01，工程稳固、模块解耦与只读更新提醒）

- **CI 门禁与 Tag 自动发版**：新增 `pyproject.toml`（`ruff` `E/F/W` 规则），在 `ci.ps1` 与 `.github/workflows/ci.yml` 接入 `ruff check` 与 `scripts/preflight.ps1`；新增 `.github/workflows/release.yml`，推送 `v*` Tag 自动校验版本号与全门禁、打包便携压缩包、生成 `SHA256SUMS.txt` 并创建 Draft GitHub Release。
- **核心与 UI 大模块解耦**：将 3,053 行的 `core/content.py` 拆分为纯标准库子包 `mc_launcher/core/content/`（`models` / `sources` / `curseforge` / `installer` / `modpack_archive`）；将 `ui/window.py`（3,284 行）与 `ui/pages/content_page.py`（2,185 行）分别拆为控制器/浏览器/安装 Mixin 模块，全仓消除 2,000+ 行单文件。
- **只读 GitHub Releases 更新提醒**：新增纯标准库 `core/updates.py` 与 `UPDATE_HOSTS`（`api.github.com`）独立白名单，支持 24 小时本地缓存、SemVer 严格对比、仓库 Releases URL 校验与 `draft`/`prerelease` 过滤；侧边栏底部展示状态提示与 `UpdateDialog` 详情窗（支持关闭自动检查、跳过指定版本与仅浏览器打开发布页），并新增 CLI `--check-update`。
- **验证与打包**：**277 个单元/UI 冒烟/安全测试全部通过**；`compileall`、`ruff`、`ci.ps1` 与 `preflight.ps1 -Release` 通过；exe 冒烟标题 `Minecraft Launcher 0.12.0`。

#### 0.11.0（2026-11-30，实时速度/ETA、异步缩略图与浅色模式巡检）

- **实时下载速度与剩余时间 ETA**：在纯标准库 `core/net.py` 抽离暂停感知的滑动窗口 `SpeedTracker` 与 `format_speed` / `format_eta`，接入下载队列页（「速度 / 剩余」列 + 顶部总速率）、游戏/加载器下载、内容安装与 Java 运行时弹窗。
- **内容页异步图标缩略图与安全缓存**：`core/icons.py` 仅允许 HTTPS 与独立 `ICON_HOSTS` 图标域名白名单，流式限长 2 MB 并严格校验 PNG/JPEG/WebP/GIF 魔数；原子写入 `%APPDATA%\MinecraftLauncher\cache\icons\`（50 MB / 500 张 / 30 天 TTL 自动淘汰），并纳入「缓存清理…」管理；GUI 层固定引入 `pillow==12.0.0`（`ui/icon_loader.py`），主线程创建 Tk 图像并防像素炸弹，异步渲染列表 24×24 与详情 56×56 图标（缺失 Pillow 时降级占位图）。
- **浅色模式全页巡检与视觉修复**：提升浅色主色与分段切换器对比度，补齐 `CacheDialog` 与全部弹窗主题同步，收敛 `QueuePage` 列宽并消除 Treeview 深色白边。
- **验证与打包**：**270 个单元/UI 冒烟/安全测试全部通过**；`ci.ps1` 与 `preflight.ps1 -Release` 通过；exe 冒烟标题 `Minecraft Launcher 0.11.0`。

#### 0.10.0（2026-11-30，玩家体验深化）

- **按版本独立配置与启动增强**：新增 `core/profiles.py`、`VersionProfileDialog` 与启动页「版本设置…」（`versions/<版本>/.mc-launcher-profile.json`），支持独立内存、独立 Java、自定义 JVM 参数（含 G1GC / Aikar / ZGC 预设，保留 Windows 反斜杠路径并防注入）、自定义分辨率/全屏、直连服务器（1.20+ `--quickPlayMultiplayer` / 旧版 `--server` + `--port`）及游戏运行中「结束游戏」强行终止。
- **已安装内容管理与手动更新**：新增 `core/installed.py`、`InstalledContentPanel` 与内容页「在线浏览 | 已安装管理」切换，扫描 `mods/`、`resourcepacks/`、`shaderpacks/` 与世界 `datapacks/`，支持 `.disabled` 安全启停与删除、手动检查更新（含 Modrinth `/version_files/update` 批量 SHA-1 识别）及经 `TaskQueue` 的 `replace_path` 原子替换更新。
- **崩溃自动诊断与脱敏导出**：新增 `core/diagnostics.py`、`CrashDiagnosticsDialog` 与日志栏「崩溃诊断…」，游戏非零退出自动分析崩溃报告、`hs_err_pid*.log` 与运行日志，匹配 12 类常见原因并提取疑似模组，支持一键复制或导出自动脱敏（剥离令牌 / UUID / API Key / 系统用户名 / 玩家名 / 连接 IP）的 `.zip` 诊断包。
- **验证与打包**：**256 个单元/UI 冒烟/安全测试全部通过**；`ci.ps1` 与 `preflight.ps1 -Release` 通过；exe 冒烟标题 `Minecraft Launcher 0.10.0`。

#### 0.9.0（2026-11-30，CustomTkinter UI 现代化改版）

- **现代化界面与导航布局**：GUI 层固定引入 `customtkinter==5.2.2`（`core/` 与 CLI 保持 100% 纯标准库）；采用左侧导航栏（`启动游戏` / `下载 / 安装` / `内容 / 资源` / `下载队列` 及实时未完成角标）、圆角卡片与双色语义配色，支持深色 / 浅色 / 跟随系统主题切换并持久化至 `config.json`。
- **统一可折叠日志与独立队列页**：底部新增默认折叠的统一运行日志抽屉；下载队列提升为侧边栏一级页面；全部管理/登录对话框同步重设计；UI 拆分为 `mc_launcher/ui/` 模块化目录。
- **验证与打包**：**240 个单元/UI 冒烟/安全测试全部通过**；`ci.ps1` 与 `preflight.ps1 -Release` 通过；exe 冒烟标题 `Minecraft Launcher 0.9.0`。

### 8.2 0.9.0 – 0.12.1 新增网络安全约束（续 §4）

18. **内容图标缩略图（0.11.0）**：
    - 使用独立的 `ICON_HOSTS`（`cdn.modrinth.com`、`cdn-raw.modrinth.com`、`media.forgecdn.net`、`mediafilez.forgecdn.net`、`edge.forgecdn.net`），与游戏版本下载主机和内容安装包主机分离，强制 HTTPS 与 `strict_redirects=True`；
    - 图标响应上限 2 MB，按二进制魔数严格校验 PNG / JPEG / WebP / GIF（拒绝 HTML / SVG 等非位图），并在 GUI 解码前检查像素上限防止解压炸弹；
    - 磁盘缓存位于 `%APPDATA%\MinecraftLauncher\cache\icons\`（上限 50 MB / 500 张 / 30 天 TTL），支持「缓存清理…」一键清理。
19. **只读启动器更新提醒（0.12.0）**：
    - 使用独立的 `UPDATE_HOSTS`（`api.github.com`）只读查询本仓库 `releases/latest` 元数据（512 KB 上限），严格不加入版本/内容/图标允许列表；
    - 返回的发布页 URL 必须为本仓库 `https://github.com/canmengG/cmmcluncher/releases/` 前缀，仅通过系统浏览器打开，**绝不自动下载或执行远端程序**；
    - 结果按 24 小时 TTL 缓存在 `%APPDATA%\MinecraftLauncher\cache\update_check.json`，可在更新弹窗中关闭自动检查或跳过特定版本（写入 `config.json`），亦可通过环境变量 `MC_LAUNCHER_DISABLE_UPDATE_CHECK=1` 禁用启动检查。

### 8.3 下载源与加载器实现机制

- **Fabric**：游戏版本与加载器列表来自 Fabric Meta；加载器列表与 profile JSON 同时向官方 Meta 与 BMCLAPI 镜像并发竞争取先返回结果；profile 中的 `maven.fabricmc.net` 库优先 BMCLAPI Maven 再回退官方；安装只写 JSON 与下载库，不执行下载的代码。
- **Forge**：版本列表来自 Forge Maven `maven-metadata.xml` 与 `promotions_slim.json`；安装流程为：先校验原版 → 下载官方 installer 并校验 `.sha1` → 通过所选源预取依赖 → 用户确认后以固定参数执行 `java -jar forge-installer.jar --installClient <游戏目录>`（不经 shell）→ 补齐校验库；启动时把实际客户端 jar 加入 `-DignoreList` 避免 BootstrapLauncher 模块冲突。
- **NeoForge**：1.20.1 使用 legacy 坐标 `net.neoforged:forge:1.20.1-<版本>`，1.20.2+ 使用 `net.neoforged:neoforge:<版本>` 并按 Minecraft 版本推导前缀（1.21.1 → `21.1.*`，26.3 → `26.3.0.*`）；将 `/releases/...` 优先重写至 BMCLAPI Maven；若镜像无 `.sha1` 且官方主机不可达，日志发出警告并改用 ZIP / `install_profile.json` / `version.json` 一致性结构校验。
- **Quilt**：版本列表来自 `meta.quiltmc.org/v3/versions/loader/<游戏版本>`；profile 中的 Fabric Maven 库优先 BMCLAPI，`org.quiltmc:*` 走官方 Quilt Maven（Quilt Meta 与 Quilt Maven 暂无 BMCLAPI 镜像）。
- **BMCLAPI 特殊处理**：元数据与游戏主文件优先 BMCLAPI 并与官方并发竞争，资源对象默认优先 Mojang 资源 CDN 避免小文件限流；302 重定向至公开 CDN 时强制校验非内网/非 IP 字面量，失败自动回退官方 URL。

### 8.4 0.9.0 – 0.13.0 发布包 SHA-256 归档

> 0.13.0 发布包 SHA-256：`AA128B2EC3BA72FCA6591447EB9C48B6F13A4897A8C5F6105A0041FC960A0854`（21,279,005 字节 / 1021 条目）
> 0.12.1 发布包 SHA-256：`4F7A3075C46ECA313B81707CC989782DA4CE5DE9EF1896AAC9413CBEA4BDF605`（21,746,490 字节 / 1027 条目）
> 0.12.0 发布包 SHA-256：`A48C2139CDCAFDA2C5B4133A93930EF4557917D9959829E8D5C97CDBDADFDD7D`（21,832,495 字节 / 1028 条目）
> 0.11.0 发布包 SHA-256：`E0E5447DE10802DD0D566486D64CAF3C901416F4662A4E99718A6419BC31F145`（21,788,299 字节 / 1028 条目）
> 0.10.0 发布包 SHA-256：`742B8EDC3593094ACF022D6F28AA5065D7DE3B2DAB4008667655138C74013F38`（14,396,002 字节 / 1019 条目）
> 0.9.0 发布包 SHA-256：`93389B607F42A155E15E65785C5702AF77179323B89C61FD1526347C98FCCC7E`（14,291,474 字节 / 1019 条目）

---

## 9. 开发者参考（0.13.0 基线）

### 9.1 仓库目录结构

```text
launcher.py                       # PyInstaller 与源码 GUI/CLI 入口
mc_launcher/
├─ __init__.py                    # APP_VERSION 唯一版本源
├─ __main__.py                    # python -m mc_launcher 入口
├─ launcher.py                    # 精简核心 CLI（严格纯标准库）
├─ ui/                            # CustomTkinter 模块化 GUI（依赖 requirements.txt）
│  ├─ window.py                   # 主窗口壳、导航栏与主题广播
│  ├─ theme.py                    # 配色、组件工厂与缩放/DPI 辅助
│  ├─ icon_loader.py              # Pillow 异步缩略图解码与占位图
│  ├─ controllers/                # launch_mixin / download_mixin / queue_mixin
│  ├─ pages/                      # launch_page / download_page / content_page (+ browser/install mixins) / installed_panel / queue_page
│  └─ dialogs/                    # cache_dialog / crash_dialog / java_runtime / ms_login / update_dialog / version_manager / version_profile
└─ core/                          # 严格纯 Python 标准库核心层
   ├─ auth.py                     # 离线 UUID、用户名校验
   ├─ cache.py                    # 5 类缓存统计与安全清理（manifests/icons/installers/natives/partial）
   ├─ cf_key.py                   # CurseForge 构建期随机掩码混淆注入与运行时优先级解析
   ├─ content/                    # 内容子包（models / sources / curseforge / installer / modpack_archive）
   ├─ diagnostics.py              # 崩溃日志分析、12 类规则引擎、脱敏与 ZIP 诊断包导出
   ├─ errors.py                   # LauncherError / VersionError
   ├─ icons.py                    # HTTPS 图标安全下载、魔数校验与 cache/icons/ 缓存
   ├─ install.py                  # 安装计划、校验、补齐、虚拟资源与下载调度
   ├─ installed.py                # 已安装内容扫描、.disabled 启停、删除与手动更新检查
   ├─ java.py                     # Java 探测与版本评分
   ├─ java_runtime.py             # Mojang Java 清单/组件、确认后下载与校验
   ├─ launch.py                   # 启动参数、natives、进程启动与停止
   ├─ loaders.py                  # Fabric/Forge/NeoForge/Quilt 元数据、安装器与依赖预取
   ├─ manifest.py                 # 版本清单、版本 JSON 与元数据缓存
   ├─ mirrors.py                  # Mojang / BMCLAPI 源与 URL 重写
   ├─ models.py                   # 核心数据模型
   ├─ modpack.py                  # 整合包依赖解析、隔离实例与游戏/加载器编排
   ├─ msauth.py                   # Microsoft 设备代码、Xbox/Minecraft 令牌链（AUTH_HOSTS）
   ├─ net.py                      # HTTPS、最小凭据白名单、跨主机重定向剥离敏感头、单流/分段下载、SpeedTracker、文件锁
   ├─ paths.py                    # 游戏目录、空目录初始化与版本隔离
   ├─ profiles.py                 # 按版本独立配置（.mc-launcher-profile.json）与 JVM 预设
   ├─ safety.py                   # 路径/名称/哈希/符号链接安全校验
   ├─ secure_store.py             # Windows DPAPI 令牌存储
   ├─ settings.py                 # config.json 读写、client ID 与更新偏好
   ├─ storage.py                  # 本机缓存/安装器/日志路径
   ├─ taskqueue.py                # 下载任务队列（并发/暂停/取消/queue.json 原子持久化）
   ├─ updates.py                  # UPDATE_HOSTS 只读 GitHub Releases 更新检查与 24h 缓存
   ├─ version.py                  # 版本扫描、inheritsFrom 合并与库/资源解析
   └─ version_admin.py            # 本地版本详情、加载器识别与安全删除
tests/
├─ test_core.py / test_download.py / test_segments.py / test_speed_eta.py
├─ test_cache.py / test_cf_key.py / test_version_admin.py / test_java_runtime.py
├─ test_content.py / test_modpack.py / test_loaders.py / test_icons.py
├─ test_taskqueue.py / test_msauth.py / test_profiles.py / test_installed.py
├─ test_diagnostics.py / test_updates.py / test_ui_smoke.py
├─ fixtures/content/              # Modrinth / CurseForge 离线测试 fixture
└─ manual_download_check.py       # 手工联网集成检查（不被 unittest 自动收集）
assets/icon.ico
pyproject.toml                    # ruff 静态检查配置
requirements.txt                  # GUI 固定依赖（customtkinter==5.2.2, pillow==12.0.0）
requirements-dev.txt              # 开发/打包依赖（pyinstaller==6.22.3, ruff==0.12.0）
build.ps1 / ci.ps1 / scripts/preflight.ps1
.github/workflows/ci.yml / release.yml
```

### 9.2 命令行参考（0.12.1 精简 CLI）

> 缓存清理、Java 运行时管理、版本删除、内容中心浏览/安装与已安装内容管理均在图形界面中统一提供；CLI 聚焦启动、版本安装/校验、微软账户认证、崩溃诊断与只读更新检查。

```powershell
# 版本号与只读更新检查
py .\launcher.py --version
py .\launcher.py --check-update

# 远程版本与安装（支持 vanilla / fabric / forge / neoforge / quilt）
py .\launcher.py --list-remote --source bmclapi --remote-type release
py .\launcher.py --game-dir "D:\game\.minecraft" --install 1.20.1 --source bmclapi --threads 8 --segments 4
py .\launcher.py --game-dir "D:\game\.minecraft" --install 1.20.1 --loader fabric --loader-version 0.16.9 --source bmclapi
py .\launcher.py --game-dir "D:\game\.minecraft" --install 1.20.1 --loader forge --loader-version 47.4.0 --source bmclapi
py .\launcher.py --game-dir "D:\game\.minecraft" --install 1.20.1 --loader neoforge --loader-version 47.1.106 --source bmclapi
py .\launcher.py --game-dir "D:\game\.minecraft" --install 1.21.11 --loader neoforge --loader-version 21.11.48 --source bmclapi
py .\launcher.py --game-dir "D:\game\.minecraft" --install 1.20.1 --loader quilt --loader-version 0.27.0 --source bmclapi

# 完整性校验与本地版本查询
py .\launcher.py --game-dir "D:\game\.minecraft" --verify 1.20.1 --source bmclapi
py .\launcher.py --game-dir "D:\game\.minecraft" --verify 1.20.1 --fast
py .\launcher.py --game-dir "D:\game\.minecraft" --list-versions --details

# 启动诊断与按版本配置覆盖（--dry-run 只打印启动计划）
py .\launcher.py --game-dir "D:\game\.minecraft" --game-version 1.20.1 --profile-show
py .\launcher.py --game-dir "D:\game\.minecraft" --game-version 1.20.1 `
  --username Steve --offline --jvm-args "-XX:+UseG1GC" `
  --width 1280 --height 720 --fullscreen `
  --quick-play-server "play.example.com:25565" --dry-run

# 微软账户设备代码登录（需自备已获批 Azure client ID）
py .\launcher.py --login-microsoft --ms-client-id "<client-id>"
py .\launcher.py --account-info
py .\launcher.py --logout-microsoft

# 崩溃诊断与脱敏 ZIP 导出
py .\launcher.py --game-dir "D:\game\.minecraft" --game-version 1.20.1 --diagnose-crash
py .\launcher.py --crash-log "D:\game\.minecraft\crash-reports\crash-latest.txt" --diagnose-crash
py .\launcher.py --game-dir "D:\game\.minecraft" --game-version 1.20.1 `
  --diagnose-crash --export-diagnostics "D:\tmp\mc-diagnostics.zip"
```

### 9.3 从源码运行、测试与打包

需要 Python 3.10+（开发/打包基线为 Python 3.13）和 Tkinter；GUI 依赖固定于 `requirements.txt`，`mc_launcher/core/` 与 CLI 保持 100% 纯标准库：

```powershell
# 安装 GUI 依赖并运行
py -m pip install -r requirements.txt
py .\launcher.py

# 本地完整 CI（unittest + compileall + ruff check + preflight.ps1）
powershell -NoProfile -ExecutionPolicy Bypass -File .\ci.ps1

# 手工联网集成检查（会真实下载到目标目录）
py .\tests\manual_download_check.py install --game-dir "F:\tmp\mc" --version 1.6.4 --source bmclapi
py .\tests\manual_download_check.py repair  --game-dir "F:\tmp\mc" --version 1.6.4
py .\tests\manual_download_check.py resume  --game-dir "F:\tmp\mc" --version 26.3 --cancel-mb 20
py .\tests\manual_download_check.py verify  --game-dir "D:\game\.minecraft" --version 1.20.1

# 打包便携版 onedir 与 release zip
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt
powershell -NoProfile -ExecutionPolicy Bypass -File .\build.ps1
```

GitHub Actions：`.github/workflows/ci.yml` 在 Windows runner 上执行 Python 3.11/3.13 单元测试、`compileall`、`ruff check`、`scripts/preflight.ps1` 与 PyInstaller `build.ps1 -NoZip` 构建；`.github/workflows/release.yml` 在推送 `v*` Tag 时自动执行全门禁打包、生成 `SHA256SUMS.txt` 并创建 Draft Release。

### 9.4 本机数据路径与已知技术边界

- **本机数据路径**：
  - 配置与偏好：`%APPDATA%\MinecraftLauncher\config.json`（含公开 client ID、CurseForge Key、主题与更新偏好，不含微软令牌）
  - 微软刷新令牌：`%APPDATA%\MinecraftLauncher\account.dat`（Windows DPAPI 当前用户加密）
  - 下载队列状态：`%APPDATA%\MinecraftLauncher\queue.json`（纯 JSON 任务规格，不含令牌与 API Key）
  - 缓存：`%APPDATA%\MinecraftLauncher\cache\<源>\`、`cache\content\`、`cache\icons\`、`cache\update_check.json`
  - 加载器安装器与临时 natives：`%LOCALAPPDATA%\MinecraftLauncher\installers\`、`natives\mc-launcher-natives-*`
  - 游戏目录内记录：`versions/<版本>/.mc-launcher-files.json`、`.mc-launcher-profile.json`、`.mc-launcher-modpack.json`、`<游戏目录>\.mc-launcher-content.json`、`runtime\<组件>\.mc-launcher-runtime.json`
- **已知技术边界**：
  - 仅在 Windows 10/11 64 位实测；Java 运行时下载当前仅用 `raw`（未启用 `lzma`）；`jre-legacy` 为旧版 Java 8u51。
  - CurseForge API 与 `manifest.json` 批量解析已完成完整实网验收；官方发布包内置构建期混淆 Key，源码运行需自备 `.env.local` 或环境变量；作者禁止第三方分发（`downloadUrl=null`）或缺少 SHA-1 时拒绝自动下载。
  - 下载队列持久化仅单实例生效，不跨多进程共享，不保留已结束历史；Forge/NeoForge 安装器执行阶段本身不可暂停。
  - 内容搜索结果不落盘（标签缓存 6 小时）；0.14.0 起支持 Modrinth / CurseForge 前置依赖 3 层递归自动解析（可配 1–5 层、单次 30 节点上限、防环、已安装跳过及「自定义安装…」逐项勾选与换版本），所有前置文件同样严格走 SHA-1 校验与路径安全检查；数据包仅安装到含 `level.dat` 的已有世界。
