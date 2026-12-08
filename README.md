# Minecraft 启动器

轻量、透明的 Windows 本地 Minecraft 启动器，集**游戏启动、版本与加载器下载、Mod / 整合包内容中心、Java 管理、GC 预设与物理内存优化、崩溃诊断**于一体（当前版本：`0.14.1`）。

- **适用平台**：Windows 10 / 11（64 位）
- **核心特点**：支持离线与微软正版登录；支持原版、Fabric、Forge、NeoForge、Quilt；极简「启动游戏」页搭配统一「设置」页（自动/手动 Java、默认开启版本隔离、5 项 GC 预设、免 UAC 物理内存优化与自动建议内存、Modrinth / CurseForge 前置依赖自动解析与自定义安装）及深色 / 浅色 / 跟随系统主题。

## 界面预览

| 启动游戏 | 下载 / 安装 |
| :---: | :---: |
| ![启动游戏](screenshots/ui.png) | ![下载与安装](screenshots/download-tab.png) |
| **内容 / 资源** | **下载队列** |
| ![内容下载中心](screenshots/content-tab.png) | ![下载队列](screenshots/queue-page.png) |

## 下载与快速上手

1. 前往本仓库 [Releases 页面](https://github.com/canmengG/cmmcluncher/releases) 下载最新 Windows 压缩包并完整解压。
   - 发布包为独立目录版，请保持 `MinecraftLauncher.exe` 与 `_internal` 文件夹在同一目录，**切勿只复制单个 exe**。
   - 请在 Windows 资源管理器中直接双击运行，避免在只读沙箱或受限目录中启动。
2. 打开启动器，在「启动游戏」页选择你的 `.minecraft` 游戏目录（也可选择空文件夹，启动器会自动初始化）。
3. 已有版本可直接选择并点击 **启动游戏**；首次使用请先切到「下载 / 安装」页安装所需版本。

### 推荐 Java 版本

| Minecraft 版本 | 建议 Java 版本 | 说明 |
| --- | --- | --- |
| 1.16.5 及更早 | Java 8 | 旧版若不兼容 Mojang 内置 8u51，可手动安装新版 Java 8 后导入 |
| 1.17 | Java 16 | — |
| 1.18 – 1.20.4 | Java 17 | — |
| 1.20.5 – 1.21.x / 26.x | Java 21 | 以版本要求为准，启动页会自动检测并提示是否匹配 |

## 相关文档

- **安全与隐私**：下载安全、本地凭据保护、确认边界与安全问题反馈见 [docs/security.md](docs/security.md)。
- **开发者与版本历史**：完整的 **0.1.x – 0.14.1** 更新记录、架构与安全实现详述、精简 CLI 命令及源码构建/测试指南见 [docs/history.md](docs/history.md)（协作与发版规范另见 [AGENTS.md](AGENTS.md) 与 [process.md](process.md)）。
