<div align="center">

<img src="desktop/frontend/public/mark.png" alt="NekoPilot Logo" width="96" />

# NekoPilot

**安全可控的本地电脑操控 MCP 服务器与 Windows 原生桌面控制端**

[![Version](https://img.shields.io/badge/VERSION-v0.9.6-C4B5FD?style=for-the-badge&labelColor=555555)](server/pyproject.toml)
[![Platform](https://img.shields.io/badge/PLATFORM-WINDOWS-8EC5FC?style=for-the-badge&labelColor=555555)](#环境要求)
[![Python](https://img.shields.io/badge/PYTHON-3.11%2B-A7F3D0?style=for-the-badge&logo=python&logoColor=white&labelColor=555555)](server/pyproject.toml)
[![Go](https://img.shields.io/badge/GO-1.23%2B-FF85B3?style=for-the-badge&logo=go&logoColor=white&labelColor=555555)](desktop/go.mod)
[![WebUI](https://img.shields.io/badge/WEBUI-REACT%20%2B%20VITE-FFE082?style=for-the-badge&logo=react&logoColor=white&labelColor=555555)](desktop/frontend/package.json)

让云端 Web 智能体（Gemini / ChatGPT / Claude / Dify / Coze）与本地客户端，以**严格沙箱、可审计、可人工二次确认、可一键急停**的方式安全调用本机文件系统、终端命令、窗口 GUI/OCR、GUI Agent 闭环任务、游戏实时感知操控、系统进程与原生浏览器自动化能力。

<br />

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/screenshots/console-sakura-light.webp" alt="NekoPilot 樱花暮玫主题控制端" width="100%" /><br />
      <sub><b>樱花暮玫</b>（浅色樱花粉 / 深色暮玫夜）</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/screenshots/console-azure-light.webp" alt="NekoPilot 海盐天青主题控制端" width="100%" /><br />
      <sub><b>海盐天青</b>（浅色海盐青 / 深色星海夜）</sub>
    </td>
  </tr>
</table>

</div>

---

## 核心特性

- **双端口物理隔离架构**：
  - **数据面 (`127.0.0.1:8765`)**：提供标准 **MCP 无状态 Streamable HTTP (`/mcp`)** 与兼容 **SSE (`/sse`，按来源 Token 严格绑定 `session_id`)**，内置 **OAuth 2.1**（公开/动态客户端强制 PKCE `S256`、RFC 8414 / 9728 / 7591 自动发现与动态注册、待审批状态设备 Proof 校验）、高熵 Bearer Token、**v2 时间受限签名设备凭据与本地 2FA 信任审批**、Host 防重绑定（支持 cpolar / Cloudflare 等公网隧道域名）以及 CORS + PNA 预检。
  - **管理面 (`127.0.0.1:8766`)**：仅监听本地回环，强制校验随机 `NEKOPILOT_ADMIN_SECRET` 及环回 `Host`/`Origin`，拒绝代理转发头并永不经公网隧道暴露，用于桌面端实时同步健康指标、任务控制、审计流与急停开关。
- **严格沙箱 + 可选 Turbo 无限制模式**：
  - 默认严格沙箱按模块粒度管控 `filesystem`、`terminal`、`gui`（含 `agent` 与 `game`）、`system`、`browser` 五大能力，支持单工具禁用、跨模块文件读写 Scope 校验与调用并发/速率限制。
  - 按需开启 **Turbo 无限制模式**（需高风险确认）可解除路径、命令、窗口与应用白名单，并解锁 `term_run_shell`、全屏截屏/OCR 与全桌面坐标/全局热键操控，同时依旧保留急停锁定、统一软删除、8766 管理面隔离、子进程密钥脱敏与敏感信息打码防线。
- **GUI Agent 1.0 闭环自动化与任务中心**：
  - 内置基于 SQLite（`.cache/workflows.db`）的持久化任务管理器与桌面端「**任务中心**」，覆盖 `Plan -> Validate -> Confirm -> Resolve -> Execute -> Verify -> Recover` 完整闭环。
  - 多源目标解析融合 UIA 控件树、WinRT OCR 与视觉桥接；支持执行后条件核验、意外弹窗识别与有界局部重规划（Local Replan）；所有高风险/不可逆操作均强制暂停等待桌面端人工一次性确认，且执行后核验暂停态严格防重放。
- **Game Automation 1.0 与零拷贝 DXGI 加速**：
  - 内置独立隔离捕获子进程，支持 **零拷贝 SharedMemory DXGI 高速采集（~25ms）** 与 MSS / PrintWindow 优雅降级、跨请求连续帧序列与带去抖保护的证据评分状态机（`GameStateEngine`）、结构化 HUD/场景语义感知及 Win32 硬件 ScanCode 按键与前台焦点安全校验。
  - 设置页提供 **游戏感知加速组件（DXGI / OpenCV / ONNX Runtime）** 一键下载、独立开关、超时与取消回收；内置 Windows System32 VC++ 运行时预加载自愈机制，避免 Anaconda 环境下 ONNX Runtime 原生崩溃。
- **零依赖 Windows 原生视觉、OCR 与视觉桥接**：
  - `gui_screenshot` 与 `gui_ocr_window` 自动感知窗口遮挡状态，后台或被遮挡窗口优先通过 Win32 `PrintWindow` 后台采集，前台窗口走高速 `mss` 抓取；支持 `copy_to_clipboard=true` 直接写入系统图像剪贴板。
  - 内置零外部依赖的 **常驻热复用 WinRT 本地 OCR 引擎**（预热 Worker 消除冷启动，深色主题自适应 2× 放大反色与对比度增强），配合 **`gui_snapshot`** 融合 UIA 控件树与 OCR 输出去重编号的 `@u1/@u2` 语义元素表。
  - 支持 `fs_read_image`、`gui_analyze_image`（`.env` 视觉桥接 + OCR 自动回退）、全链路 `[DESKTOP_LOCKED]` 锁屏拦截、单次往返 **`act + observe`（`observe_after`）**、后台无响应自动切前台重试，以及最多 **25 步条件驱动 `gui_action_batch`**（`wait_until` / `click_text` / `if_exists_click` / `@uN` 引用），大幅压缩云端 Agent 操控往返耗时。
- **原生 CDP 浏览器自动化（`browser` 模块）**：
  - 零 Playwright/Selenium 重依赖，直接通过原生 Chrome DevTools Protocol 托管或附着本机 Edge/Chrome，提供 `@e1/@e2` 纯文本语义快照、精确点击/输入/下拉/滚动/上传/JS 执行与控制台网络日志诊断，并永久禁止访问本地管理面及全部环回别名（`127.0.0.0/8` / `[::ffff:127.x]` / `localhost.` / 3xx 跳转）。
- **全链路安全与密钥隔离**：
  - **`.env` 密钥隔离与子进程脱敏**：Python 端与 Go 桌面端统一将 MCP Token、OAuth 审批码、静态 Client Secret、网页额度凭据与视觉桥接密钥写入 `.env`（`0600`），`config.yaml` 仅保存 `*_env` 变量名引用；所有子进程（终端、应用启动、OCR/捕获 Worker、托管浏览器）统一剥离 `NEKOPILOT_ADMIN_SECRET` 及内部凭据环境变量。
  - **原子写入、防 TOCTOU 与统一软删除**：`fs_write_file` 与 `fs_edit_file` 均采用同目录临时文件 + `fsync` + `os.replace` 原子替换并校验句柄真实路径（`GetFinalPathNameByHandleW`），拦截符号链接、NTFS Junction 及 Windows 保留设备名；开启 `soft_delete` 后删除均移入 `.mcp_trash` 或 `.cache/trash`（回收站还原同步受 `PathGuard` 约束）。
  - **深度脱敏与急停响应保障**：审计日志递归脱敏嵌套参数及文本内嵌凭据；`sys_list_processes` 即使在 Turbo 模式下也不自动暴露进程命令行；同步磁盘/PIL/Vision/Win32 操作全面下沉至工作线程，确保急停接口在重负载下依然毫秒级响应。
- **Wails v2 原生桌面控制端**：
  - 无边框毛玻璃双配色四主题 UI（**樱花暮玫**：浅色樱花粉 / 深色暮玫夜；**海盐天青**：浅色海盐青 / 深色星海夜，支持顶栏与设置页一键切换），支持最小化系统托盘、一键本地 Python 引擎初始化向导、Ed25519 强制验签软件自动更新、系统级屏幕流光操控提醒与 **`Ctrl + Alt + Shift + K`** 全局急停锁定。
  - 内置总览仪表盘（含 Claude / ChatGPT Codex / Gemini 网页端多窗口额度监控与 OAuth 缺模块重授权提醒）、沙箱策略编辑器、**自动化任务中心**（步骤时间线 / 核验依据 / 人工确认与中止）、实时审计（SSE 推送 / 文件 Diff 回滚 / 回收站 / Git 大提交双层懒加载）、结构化引擎运行日志台（1MB 大行缓冲）与公网隧道管理（Cloudflare Tunnel / FRP / 外部隧道自动探测）。

---

## 系统架构

```text
                      ┌─────────────────────────────────────────┐
                      │  Web Agents / MCP Clients (Cloud/Local) │
                      │ OAuth 2.1 (PKCE S256) / Bearer + 2FA    │
                      └────────────────────┬────────────────────┘
                                           │ HTTPS (Tunnel / Localhost)
                                           ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                    Python MCP Core Engine (nekopilot)                      │
│  ┌───────────────────────────────────┐  ┌───────────────────────────────┐  │
│  │  Data Plane  127.0.0.1:8765       │  │  Admin Plane  127.0.0.1:8766  │  │
│  │  • /mcp (Stateless Streamable)    │  │  • Loopback + Host/Origin Gate│  │
│  │  • /sse + /messages/ (Token Bound)│  │  • Health / OAuth / 2FA Trust │  │
│  │  • /.well-known/oauth-* + /oauth  │  │  • Tasks / Addons / Panic SSE │  │
│  └─────────────────┬─────────────────┘  └───────────────▲───────────────┘  │
│                    ▼                                    │                  │
│ Security Middleware → Guarded Tools (fs/term/gui/agent/game/sys/browser)   │
│   └─ SQLite TaskStore (.cache/workflows.db) • Isolated DXGI SHM Worker     │
└─────────────────────────────────────────────────────────┼──────────────────┘
                                                          │ Local IPC / HTTP
                      ┌───────────────────────────────────┴───┐
                      │   NekoPilot Desktop (Wails v2 + Go)   │
                      │   React + TypeScript + Vite + Systray │
                      │ Supervisor•TunnelMgr•Bootstrap•Updater│
                      └───────────────────────────────────────┘
```

---

## 内置 MCP 工具一览（共 60 个）

所有模块均可在 `config.yaml` 或桌面端「沙箱策略」页按模块或单工具粒度动态开关。

### 文件系统 (`filesystem`)

| 工具名 | 说明 | 安全策略 |
| --- | --- | --- |
| `fs_list_dir` | 递归列出目录结构（支持深度与隐藏文件控制） | 严格校验沙箱根别名与 `deny_globs` |
| `fs_read_file` | 按行范围读取 UTF-8 文本文件 | 体积上限保护，自动拒绝二进制文件 |
| `fs_read_image` | 读取本地图片（PNG/JPG/WebP 等）返回标准 `ImageContent`，可选附带 OCR 或写入图像剪贴板 | 校验沙箱边界与支持格式，自适应压缩；剪贴板复制受 `allow_clipboard` 管控 |
| `fs_search_files` | 按文件名 Glob 与内容正则搜索文件 | 自动跳过隐藏目录、二进制与敏感文件 |
| `fs_write_file` | 原子创建或覆写 UTF-8 文本文件 | 同目录临时文件 + `fsync` + `os.replace` |
| `fs_edit_file` | 精确查找替换编辑文本文件 | 与写入共用原子写盘与体积上限校验 |
| `fs_move_file` | 移动或重命名文件/目录 | 源路径与目标路径双重沙箱校验 |
| `fs_delete_file` | 删除文件或目录 | 默认软删除（工作区内入 `.mcp_trash`，Turbo 外部路径入 `.cache/trash` + `.meta.json`） |

### 终端执行 (`terminal`)

| 工具名 | 说明 | 安全策略 |
| --- | --- | --- |
| `term_list_rules` | 查看已配置的命令白名单模板与超时上限 | 只读 |
| `term_exec` | 按白名单 `command_id` 执行命令（`shell=False`） | 校验子命令白名单、禁止危险参数、裁剪敏感环境变量、超时强杀进程树 |
| `term_run_shell` | 执行任意 PowerShell / CMD 命令 | **仅 Turbo 模式注册**，实时流式回显、高危指令拦截与审计脱敏 |

### 桌面 GUI 与视觉 (`gui`)

| 工具名 | 说明 | 安全策略 |
| --- | --- | --- |
| `gui_list_windows` | 列出可见桌面窗口（含 `window_id`、标题、进程、提权状态与 `desktop_locked` 锁屏标志） | 严格模式下按 `allowed_windows` 过滤；Turbo 下支持 `include_untitled=true` |
| `gui_focus_window` | 还原并聚焦指定窗口，返回 `is_foreground_after` 真实置前校验 | 校验窗口白名单与桌面未锁屏（`[DESKTOP_LOCKED]`） |
| `gui_screenshot` | 截取窗口（Turbo 下支持 `window_id=0` 全屏），可选附带 OCR 或写入图像剪贴板 | 遮挡窗口自动切换 `PrintWindow` 后台截屏；写入剪贴板校验锁屏状态 |
| `gui_analyze_image` | 分析本地图片或实时窗口/全屏截图，以纯文本返回视觉理解结果与可选 OCR | 走 `.env` 视觉桥接器（默认 Gemini `gemini-3.5-flash-lite` / OpenAI 兼容 / 本地 Ollama VLM），未配置时回退 WinRT OCR；读取本地文件时额外校验 `filesystem` 模块开关与 Token 权限 |
| `gui_ocr_window` | 调用常驻热复用 WinRT OCR 提取窗口文本及点击中心坐标 | 零外部依赖，常驻预热 Worker 消除冷启动，深色界面自动 2× 放大反色增强，返回相对坐标 `(rel_x, rel_y)` |
| `gui_inspect_ui_tree` | 读取 Windows UI Automation 控件树及相对坐标 | 校验窗口白名单与最大深度 |
| `gui_snapshot` | 统一桌面语义快照：融合 UIA 控件树与热 WinRT OCR，输出去重编号的 `@u1/@u2/...` 精简元素表并按窗口缓存 | 遵循窗口白名单与全屏限制，支持纯 UIA 极速模式与关键词过滤 |
| `gui_mouse_action` | 执行点击、双击、右键、中键、移动、纵横滚轮、拖拽与修饰键点击（支持坐标或 `@uN` 语义引用、`observe_after` 单轮回传与 `retry_foreground_on_no_change` 自动前台重试） | 窗口/虚拟桌面坐标安全裁剪 + 前台锁屏拦截 |
| `gui_keyboard_input` | 输入文本、Unicode 直发、剪贴板粘贴或发送组合键（支持 `ref='@uN'` 自动先聚焦输入、`observe_after` 与 Turbo 全局热键） | 严格模式下拦截 `alt+f4`、`win+r`、`ctrl+alt+del` 等高危热键 + 前台锁屏拦截 |
| `gui_action_batch` | 单次 RPC 串行执行 1–25 步条件驱动 GUI 微动作（`@uN` 引用 / `wait_until` / `click_text` / `if_exists_click` / 键鼠 / 延时），支持 `observe_after` 与后台无响应自动前台重试 | 执行前全量预校验所有步骤、坐标与热键，无像素变化时告警或自动自愈 |
| `gui_manage_window` | 管理窗口状态与几何位置（最小化、最大化、还原、关闭、移动、缩放、置顶/取消置顶） | 永久禁止关闭系统关键窗口与 NekoPilot 自身窗口 |
| `gui_wait_for` | 轮询等待目标窗口、OCR 文本或 UIA 控件出现（上限 30s） | 减少多轮盲等与重复截屏，遵循窗口与全屏权限边界 |
| `gui_clipboard` | 读写本机纯文本剪贴板（无字符长度限制） | 需显式开启 `allow_clipboard` 或 Turbo 模式，并校验桌面未锁屏 |
| `gui_list_tray_icons` | 枚举 Windows 10/11 系统托盘、隐藏溢出区及可选任务栏图标列表（不抢焦点） | 需开启 Turbo 模式或 `allow_fullscreen_capture` |
| `gui_tray_action` | 按名称子串原生唤醒或点击/双击/右键托盘与溢出区图标，自动展开溢出区并返回唤醒窗口 `window_id` | 仅 Turbo 模式可用，并校验桌面未锁屏（解决 Electron 托盘假醒） |

### GUI Agent 闭环自动化与工作流 (`agent`，归属 `gui` 模块)

| 工具名 | 说明 | 安全策略 |
| --- | --- | --- |
| `agent_create_task` | 创建并持久化自定义多步骤自动化工作流任务至 SQLite | 校验步骤动作白名单，受全局急停与桌面输入互斥锁管控 |
| `agent_get_task` | 查询任务执行状态、进度、步骤结果与审计事件流 | 只读 |
| `agent_cancel_task` | 立即触发任务取消令牌并安全释放已按住的键鼠输入 | 联动 `InputStateTracker` 防卡键 |
| `agent_resume_task` | 恢复暂停/等待确认的任务继续执行 | 严格校验步骤恢复边界，不重放已执行副作用 |
| `agent_list_workflows` | 列出已注册的可复用声明式工作流模板 | 只读 |
| `agent_run_workflow` | 按模板 ID 与参数实例化并运行工作流 | 继承 `agent_create_task` 与急停/取消约束 |
| `agent_plan_task` | 根据目标描述自动生成并校验结构化 `AgentPlan`（支持 `steps_override`） | 自动分类低/中/高/不可逆风险等级并注入前置确认门槛 |
| `agent_run_task` | 运行已规划的 GUI Agent 闭环任务（解析 → 执行 → 核验 → 有界恢复/局部重规划） | 严格遵守步数/恢复/重规划预算，高危操作自动挂起等待人工确认 |
| `agent_get_trace` | 获取任务完整结构化追踪（计划版本演进、预算消耗与分阶段事件） | 只读 |
| `agent_confirm_action` | 对挂起在 `NEEDS_CONFIRMATION` 的步骤显式批准或拒绝 | 严格校验 `step_id` 匹配，一次性令牌用后即焚且执行后暂停态不重放 |

### 游戏实时感知与自动化操控 (`game`，归属 `gui` 模块)

| 工具名 | 说明 | 安全策略 |
| --- | --- | --- |
| `game_list_windows` | 枚举当前允许捕获与操控的游戏/图形窗口（含分辨率、前台与提权状态） | 遵循窗口白名单并标记 Windows UIPI 提权状态 |
| `game_capture_frame` | 捕获单帧游戏画面（支持零拷贝 DXGI / MSS / PrintWindow / Replay 离线回放） | 独立隔离子进程执行捕获（防 GDI/COM 崩溃牵连主引擎），自动拦截无效/最小化异常帧 |
| `game_analyze_frame` | 对游戏帧执行结构化感知分析（帧差、颜色/模板/ONNX、WinRT OCR、HUD/场景解析与可选 Vision 桥接） | 支持 `reuse_last_frame` 同帧复分析与 Vision 冷却/预算管控 |
| `game_get_state` | 基于多源证据评分与多帧去抖状态机返回游戏状态（`IN_GAME` / `PAUSED` / `MAIN_MENU` / `LOADING` / `DIALOG` / `INTERACTION` / `ERROR` / `UNKNOWN`） | 禁止仅凭画面运动量误判 `IN_GAME`，自动防乱序帧与重复帧推进 |
| `game_start_task` | 启动有界游戏自动化闭环任务（L1 菜单/UI 点击、L2 目标交互与按键持续控制，支持 `dry_run` 演练） | 强制最大 tick/时长预算、前台窗口焦点复核、Win32 ScanCode 注入与停止态自动退出 |
| `game_stop_task` | 立即停止运行中的游戏自动化任务并强制抬起所有按住的游戏按键 | 零卡键安全停止 |

### 系统与应用管理 (`system`)

| 工具名 | 说明 | 安全策略 |
| --- | --- | --- |
| `sys_get_capabilities` | 获取当前生效的能力快照、沙箱/Turbo 模式、服务端本地日期及推荐当日工作目录与调用规范（兼容不透传 `resources` 的 Web 宿主） | 只读自省 |
| `sys_get_status` | 获取本机 CPU、内存、OS 版本与工作区磁盘状态 | 脱敏只读遥测 |
| `sys_list_processes` | 列出运行中进程（支持名称过滤与仅看受管进程） | 默认隐藏命令行（Turbo 亦不自动暴露）；显式开启后仍自动脱敏敏感参数 |
| `sys_launch_app` | 按别名启动桌面应用并追踪受管 PID（支持按需 `elevate=true` 提权） | 严格校验 `allowed_apps`、提权开关、参数开关与控制字符 |
| `sys_close_app` | 优雅关闭受管或白名单应用进程（超时回退强杀） | 保护系统关键 PID 与引擎自身进程树，校验 `create_time` 防 PID 复用误杀 |
| `sys_restart_engine` | 优雅重启 Python MCP 引擎并由桌面端自动拉起 | 需显式开启 `allow_engine_restart` |

### 原生浏览器自动化 (`browser`)

| 工具名 | 说明 | 安全策略 |
| --- | --- | --- |
| `browser_tabs` | 管理本机 Chromium（Edge/Chrome）标签页（`list` / `new` / `switch` / `close` / `status`） | `managed` 模式下自动拉起独立隔离配置目录与本地 CDP 端口 |
| `browser_navigate` | 导航到目标 URL 或执行前进、后退、刷新 | `BrowserGuard` 校验协议与域名白/黑名单，**永久封禁 `127.0.0.1:8766` 管理面**与 `javascript:` 注入 |
| `browser_snapshot` | 提取当前页面纯文本语义快照（标题、滚动位置、精简文本及 `@e1`/`@e2` 交互元素清单） | 自动遮蔽密码框，适配不支持图像的 Web MCP 宿主 |
| `browser_screenshot` | 后台静默截取当前页面或指定 `@eN`/CSS 元素（支持 `full_page`、`copy_to_clipboard` 与 `analyze_prompt` 视觉分析） | 无需抢占前台焦点，支持 Vision Bridge / 本地 OCR 纯文本回退 |
| `browser_click` | 按 `@eN` 索引或 CSS 选择器点击、双击或右键页面元素 | 自动滚入视口并派发真实 CDP 鼠标事件 |
| `browser_type` | 聚焦输入框/富文本并输入 Unicode 文本（兼容 React/Vue 受控组件，支持清空与回车） | 校验目标元素有效性 |
| `browser_select` | 选择 `<select>` 下拉选项或设置复选框/单选框状态 | 按 `@eN` 或 CSS 选择器精确定位 |
| `browser_scroll_and_key` | 滚动页面或容器，并可选发送组合键（如 `Enter`、`Escape`、`PageDown`） | 仅作用于受管浏览器当前活动标签页 |
| `browser_wait` | 等待目标 `@eN`/CSS 选择器、可见文本或 URL 子串出现（上限 30s） | 避免盲等与频繁轮询 |
| `browser_upload_file` | 通过 CDP `DOM.setFileInputFiles` 直接向 `<input type="file">` 注入本地文件（无原生弹窗） | 文件路径经 `PathGuard` 严格沙箱校验，且强制校验 `filesystem` 模块开关与调用方 Token 权限 |
| `browser_eval_js` | 在活动标签页执行 JavaScript 并返回可序列化 JSON 结果 | 需显式开启 `allow_eval_js` 或 Turbo 模式，返回值自动脱敏凭据 |
| `browser_inspect_logs` | 查看当前标签页控制台日志、未捕获 JS 异常与 `>=400` 失败网络请求 | 自动脱敏 Token 与敏感请求头 |

---

## 安全模型与密钥管理

### 严格沙箱 vs Turbo 无限制模式

| 维度 | 严格沙箱模式（默认） | Turbo 无限制模式（需二次确认） |
| --- | --- | --- |
| 文件路径访问 | 仅限 `allowed_roots` 且受 `deny_globs` 拦截 | 允许访问本机任意路径 |
| 文件删除策略 | 软删除至工作区 `.mcp_trash` | `soft_delete: true` 时统一软删除至 `.cache/trash` 并记录原路径 |
| 终端命令 | 仅允许 `term_exec` 白名单命令（`shell=False`） | 解锁 `term_run_shell`（PowerShell / CMD） |
| 窗口与截屏 | 仅限 `allowed_windows`，禁止全屏与高危热键 | 允许全窗口、无标题弹层操作与 `window_id=0` 全屏截屏/全局键鼠 |
| 浏览器导航 | 仅 `http/https`，受 `allowed_domains`/`denied_domains` 与内网元数据防护限制 | 放开域名白名单与 JS 执行；**`denied_domains` 与 `127.0.0.1:8766` 管理面封禁依然强制生效** |
| 进程命令行 | 默认隐藏 | 依旧默认隐藏；仅在显式设置 `expose_process_cmdline: true` 时返回脱敏后的命令行 |
| 急停与审计 | 全局急停热键 + 全量脱敏审计日志 | 同等强制生效 |

### 密钥隔离机制

NekoPilot 将所有敏感凭据与配置文件分离，优先级为：**进程环境变量 > 同目录 `.env` 文件 > 旧版明文回退**。

```yaml
auth:
  tokens:
    - id: "default-web-agent"
      token_env: "NEKOPILOT_TOKEN"
      allowed_modules: ["filesystem", "terminal", "gui", "system", "browser"]
  oauth:
    enabled: true
    approval_passcode_env: "NEKOPILOT_OAUTH_PASSCODE"
    static_client_id: "nekopilot-client"
    static_client_secret_env: "NEKOPILOT_OAUTH_CLIENT_SECRET"
```

- 通过 `nekopilot init` 或桌面端保存配置时，密钥自动写入 `.env`（权限 `0600`），`config.yaml` 不再保留明文。
- 桌面端首次加载含明文密钥的旧版 `config.yaml` 时，会自动迁移密钥到 `.env` 并原子重写去敏后的 `config.yaml`。

---

## 快速开始

### 方式一：下载 Release 开箱即用（推荐）

前往仓库 **GitHub Releases** 页面按需下载：

- **便携完整包（`NekoPilot-v*-windows-amd64-portable.zip`）**：已内置独立的 Python 3.11 运行时与全部引擎依赖，**解压后直接双击 `NekoPilot.exe` 即可运行**，无需手动安装 Python。
- **标准轻量包（`NekoPilot-v*-windows-amd64.zip`）**：体积小巧，首次启动若未检测到 Python 3.11+ 环境或依赖缺失，桌面端会自动弹出 **「本地 Python 引擎一键初始化」** 向导（支持自动经 `uv` 拉取独立 Python 3.11 及国内镜像加速）。

### 方式二：源码构建开发

#### 环境要求

- **操作系统**：Windows 10 / 11（64 位，OCR 功能依赖系统内置 Windows.Media.Ocr 语言包）
- **Python**：`>= 3.11`
- **Go**：`>= 1.23`（编译桌面端时需要）
- **Node.js**：`>= 22`（构建与测试 React + TypeScript 前端时需要）
- **开源协议**：本项目基于 [MIT License](LICENSE) 开源

### 1. 安装 Python 核心引擎

```powershell
cd server
python -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"
```

### 2. 构建并启动桌面控制端（推荐）

```powershell
cd desktop
.\build.ps1
.\build\bin\NekoPilot.exe
```

> `build.ps1` 会自动完成前端 TypeScript 校验、Vite 打包与 Wails v2 `desktop,production` 原生可执行文件编译，并将编译缓存统一收纳在仓库 `.cache/` 目录中。

首次启动桌面端会自动初始化 `config.yaml`、`.env` 和 `sandbox_workspace/`，并在「仪表盘」直接展示 MCP 接入地址、OAuth 确认码与新设备审批通知。

### 3. 独立 CLI 模式（无界面 / 本地调试）

```powershell
# 初始化工作区、config.yaml 与 .env 随机密钥
.\server\.venv\Scripts\nekopilot.exe init --dir .

# 校验配置与沙箱边界
.\server\.venv\Scripts\nekopilot.exe check-config --config .\config.yaml

# 启动双端口 HTTP + SSE + Admin 服务
.\server\.venv\Scripts\nekopilot.exe serve --config .\config.yaml

# 或以 stdio 模式直连本地 MCP 客户端
.\server\.venv\Scripts\nekopilot.exe serve --config .\config.yaml --transport stdio
```

---

## 使用引导

首次启动桌面端时会自动弹出 **4 步交互式使用引导**（后续可随时点击右上角书本图标重新打开）。完整接入流程如下：

### 第 1 步：确认引擎运行与沙箱策略
1. 启动 `NekoPilot.exe` 后，左侧状态栏显示「沙箱运行中 :8765」即表示 Python 核心引擎已就绪。
2. 前往「**沙箱策略**」按需启用能力模块：
   - 日常文件协作：保持默认的 `filesystem`（限定在 `sandbox_workspace` 目录）与 `system`。
   - 需要执行命令行、操控桌面窗口或自动化网页：按需开启 `terminal` / `gui` / `browser`，并配置命令模板、窗口白名单或浏览器域名策略。
   - 如需全盘读写、执行任意 PowerShell/CMD（`term_run_shell`）或全屏截屏/OCR，再通过二次确认开启 **Turbo 无限制模式**。

### 第 2 步：选择本地直连或公网隧道
- **本地 MCP 客户端**：直接连接本机数据面 `127.0.0.1:8765/mcp`（兼容 `/sse`），无需隧道。
- **云端 Web 智能体（Gemini / ChatGPT / Claude / Dify / Coze）**：
  1. 前往「**公网隧道**」启动内置的 Cloudflare Tunnel 或 FRP；也可使用 cpolar 等外部穿透工具将 `127.0.0.1:8765` 映射为 HTTPS 公网地址。
  2. 若使用外部隧道，请在「**设置**」中将生成的公网域名填入 `public_base_url` 并保存重启引擎。
  3. **安全红线**：仅映射数据面端口 `8765`，**切勿将管理端口 `8766` 暴露到公网**。

### 第 3 步：完成 OAuth 2.1 授权或 Bearer Token 绑定
- **方式 A · OAuth 2.1 自动发现（推荐）**：
  1. 在 Web 智能体的自定义 MCP 配置中直接填入公网 `/mcp` 地址。
  2. 客户端会自动发现 `/.well-known/oauth-protected-resource` 并跳转至本机授权确认页。
  3. 输入桌面端「**总览**」页展示的 **6 位动态确认码**（默认每 60 秒自动刷新且用后即焚、带 15 秒宽限期与连续输错 5 次防爆破冷却，亦支持免重启一键热刷新），并在桌面端弹出的新设备 2FA 弹窗中点击「允许并加入信任名单」。
- **方式 B · 静态 Bearer Token**：
  1. 在「**总览**」页复制主 Bearer Token，以请求头 `Authorization: Bearer <NEKOPILOT_TOKEN>` 传入。
  2. 首次来自新设备的请求会触发桌面端 2FA 审批弹窗，批准后自动加入本机信任名单，后续免重复确认。

### 第 4 步：日常监控、急停与故障排查
- **一键急停**：任意时刻按下全局热键 **`Ctrl + Alt + Shift + K`**（或点击左下角「一键急停」），立即拒绝所有远端请求、终止正在执行的子进程并自动抬起所有按住的键鼠输入。
- **任务中心与加速组件管理**：前往「**任务中心**」实时查看 GUI Agent 与 Game Automation 任务的步骤执行时间线、核验依据与审计事件，并对不可逆操作一键「确认并继续」或「中止」；前往「**设置 → 游戏感知加速组件**」可按需一键安装或开关 DXGI、OpenCV 与 ONNX Runtime 加速后端。
- **改动审查、一键回滚与回收站管理**：在「**实时审计**」页切换至「**文件改动**」可查看每次 `fs_write_file` / `fs_edit_file` / `fs_move_file` / `fs_delete_file` 的红删绿增 Diff 并一键回滚至修改前快照（快照存于 `.cache/snapshots/`）；切换至「**回收站**」可扫描 `.mcp_trash/` 与 `.cache/trash/` 并查看占用空间，支持一键还原、单项彻底删除或一键清空全部；切换至「**Git 改动**」可直接查看项目或任意本地仓库的实时未提交改动 (`git status` / `git diff`)、工作区干净态提交速览与本地提交记录（选中提交后按文件清单 + Diff 行分片双层懒加载，支持路径搜索与图片对比）。
- **版本更新日志**：点击左侧栏底部的 **`NekoPilot 0.9.6`** 版本号即可弹出版本更新日志窗口，浏览各版本特性迭代。
- **排障定位**：
  - 权限被拦截或 401 鉴权失败：查看「**实时审计**」中的 `DENY` 记录与 `auth_reason`。
  - 服务启动异常或请求耗时定位：查看「**引擎日志**」（实时区分 `[stdout]` / `[stderr]`），历史日志自动落盘在 `logs/server.log`（5MB 轮转）。

### 已知限制与实用建议
- **Web 网页端 Agent 无法直接查看 `ImageContent` 截图**：部分网页 MCP 宿主会过滤工具返回的二进制 `ImageContent` 图像块；在此类环境下可采用三种方式：
  1. 在桌面端「**设置 → 视觉桥接模型 (Vision Bridge)**」中选择快捷预设（Google Gemini / OpenAI 官方 / OpenRouter / 硅基流动 / 本地 Ollama VLM）或填写协议、端点与密钥（亦可在 `.env` 中配置 `GEMINI_API_KEY` 或 `NEKOPILOT_VISION_*`），点击「**获取支持模型**」自动拉取可用模型并「**测试连通性**」与「**保存并热生效**」，随后即可调用 **`gui_analyze_image`** 以纯文本获取完整图像识别结果；
  2. 调用 `fs_read_image(..., copy_to_clipboard=True)` 或 `gui_screenshot(..., copy_to_clipboard=True)` 将图片写入系统剪贴板后，在网页对话框按 `Ctrl+V` 直接粘贴；
  3. 仅识别软件界面文字与按钮坐标时，优先调用 `gui_ocr_window` 或 `gui_inspect_ui_tree`。
- **临时终端启动的应用随命令退出而关闭**：`term_exec` 与 `term_run_shell` 为防止僵尸进程均绑定了 Windows Job Object，命令结束时会自动回收其子进程树。如需启动常驻 GUI 或后台程序，请直接调用 **`sys_launch_app`**（独立进程组且自动纳入受管 PID 列表）。
- **需要 UAC 管理员确认的应用（双层权限开关）**：
  - **沙箱策略开关**：默认拦截远程 `elevate=True` 调用（`ELEVATION_NOT_ALLOWED`）。可在「沙箱策略 → System」按需开启全局 `allow_elevated_launch` 或针对单个白名单应用开启 `allow_elevate`。
  - **免 UAC 静默启动（管理员模式）**：在「设置 → 启动与托盘窗口行为」中开启「默认以管理员权限运行（管理员模式）」并保存（或点击「立即以管理员重启」）。开启后，下次手动启动应用会自动默认以管理员身份启动；若同时开启开机自启，则通过 Windows 任务计划程序 `HighestAvailable` 实现开机免 UAC 静默提权。以管理员运行时，`sys_launch_app(..., elevate=True)` 会免弹窗直接启动目标程序、追踪真实 PID，并解除 Windows UIPI 隔离以便正常操控高权限窗口。
  - **普通权限回退**：当 NekoPilot 以普通用户权限运行且开启提权开关时，`elevate=True` 会触发本机 Windows UAC 弹窗由用户手动放行（此时受安全桌面与 UIPI 限制，无法自动点击 UAC 框或向提权窗口注入键鼠事件）。
- **开机自启路径自动校准**：移动或重命名安装目录后，再次启动 `NekoPilot.exe` 会自动修正 `HKCU\...\Run\NekoPilot`（或管理员模式下的计划任务）指向当前可执行文件，避免开机自启因旧路径失效。

---

## 项目结构

```text
NekoPilot/
├── config.example.yaml          # 严格沙箱默认配置模板
├── server/                      # Python MCP 核心引擎
│   ├── pyproject.toml           # 依赖与 CLI 入口定义 (v0.9.6)
│   ├── src/nekopilot/
│   │   ├── _win_vc_runtime.py   # Windows System32 VC++ 运行时预加载（修复 ONNX/C++ 冲突）
│   │   ├── cli.py               # init / check-config / serve CLI
│   │   ├── config.py            # Pydantic 配置模型与 .env 密钥加载
│   │   ├── runtime.py           # 运行态、急停锁、受管进程防复用追踪与自动化护栏
│   │   ├── server.py            # 双端口装配、无状态 HTTP、日志分流与优雅退出清理
│   │   ├── admin_api.py         # 127.0.0.1:8766 隔离管理面、任务/加速组件与审计 SSE
│   │   ├── modules/             # filesystem / terminal / gui / agent / game / system / browser / image_utils
│   │   └── security/            # auth / oauth / device_trust / audit / change_tracker / automation & guards
│   └── tests/                   # 214+ 项安全、沙箱、OAuth、Agent、Game、浏览器与视觉单元测试
└── desktop/                     # Wails v2 原生 Windows 桌面控制端
    ├── app.go / main.go         # Wails 绑定、并发安全桥接、热键急停与系统托盘
    ├── build.ps1                # 一键构建与 -Portable 便携完整包打包脚本
    ├── cmd/nekosign/            # Ed25519 发布签名与验签 CLI 工具
    ├── internal/
    │   ├── bootstrap/           # 本地 Python 引擎一键初始化与依赖自检
    │   ├── configstore/         # 配置读写、.env 密钥隔离与自动迁移
    │   ├── supervisor/          # Python 子进程守护、1MB 日志流与 server.log 5MB 轮转
    │   ├── tunnelmgr/           # Cloudflare / FRP 隧道托管、本机探测与日志管理
    │   ├── updater/             # GitHub Releases 自动更新、SHA256 与 Ed25519 强制验签
    │   ├── webquota/            # Claude / ChatGPT Codex / Gemini 网页端额度监控与凭据捕获
    │   ├── adminclient/         # 本地管理面 API 客户端
    │   ├── gitinfo/             # 本地 Git 状态、Diff 与版本更新日志解析
    │   └── winnative/           # Windows 全局热键、提权自启与窗口原语
    └── frontend/                # React 18 + TypeScript + TailwindCSS + Vite UI（7 个主页面）
```

---

## 测试与验证

```powershell
# 运行 Python 后端单元测试（214 passed, 2 skipped）
.\server\.venv\Scripts\python.exe -m pytest server\tests -v

# 运行 Go 桌面端单元测试与静态检查（9 个包全量通过）
cd desktop
go test -count=1 ./...
go vet ./...

# 前端单元测试与 TypeScript 类型检查
cd frontend
npm test
.\node_modules\.bin\tsc.cmd --noEmit
```

---

## 版本记录

### v0.9.6
- **GUI Agent 1.0 闭环自动化与任务中心**：新增 SQLite 持久化任务管理器与桌面端「任务中心」页面，支持计划生成/校验、多源目标解析（UIA/OCR/Vision）、执行后验证、异常弹窗恢复与不可逆操作一次性人工确认防重放。
- **Game Automation 1.0 与零拷贝 DXGI 加速**：上线独立隔离捕获子进程零拷贝 SharedMemory DXGI 高速捕获（~25ms）、跨请求连续帧序列与去抖状态机、结构化 HUD/场景语义感知、Win32 ScanCode 硬件按键注入与前台焦点安全校验，并完成《原神》大世界与邮箱领取实测。
- **游戏感知加速组件一键管理与 VC++ 运行时自愈**：设置页新增 DXGI / OpenCV / ONNX Runtime 可选组件的一键安装、独立开关、超时与取消回收机制；内置 Windows System32 VC++ 运行时预加载修复 Anaconda 环境下 ONNX Runtime 崩溃问题。
- **全系统两轮安全纵深加固**：强制 OAuth 2.1 PKCE `S256`、静态限权 Token 确认码防提权、待审批状态设备 Proof 校验、Legacy SSE 会话归属绑定、跨模块文件权限与 SSRF 环回/3xx 重定向防护、子进程环境变量密钥脱敏、Admin Plane Host/Origin 校验、主事件循环同步阻塞卸载以及 `CmdGuard`/`PathGuard` 边界收口。
- **桌面端稳定性与布局优化**：全量修复 Go 桌面桥接并发锁与配置保存防覆盖、`ClearCache` 保护 `trusted_devices.json`、`Supervisor` 1MB 日志缓冲与隐藏 `taskkill` 窗口，并优化任务中心、实时审计、文件/Git 改动与图片 Diff 在满高和窄屏下的滚动布局。

### v0.9.5
- **一键本地 Python 引擎初始化与便携完整包**：新增 `internal/bootstrap` 运行时检测与前端 `EnvBootstrapModal` 一键初始化向导，支持便携内置运行时、`server/.venv`（`uv`/`pip`）与独立 `uv` 自动拉取 Python 3.11 三种策略（支持国内 PyPI 镜像加速与 `.cache` 统一目录）；`desktop/build.ps1` 与 GitHub Actions 新增 `-Portable` 便携完整包构建与导入冒烟校验，仓库补充 MIT `LICENSE`。
- **双配色四主题与文档预览焕新**：新增「**海盐天青**」（浅色海盐青 / 深色星海夜）全新配色方案与专属图标立绘资源，与「**樱花暮玫**」（浅色樱花粉 / 深色暮玫夜）组成双配色四主题体系，支持顶栏与设置页一键切换；README 新增脱敏双主题控制端高清预览图。
- **时间受限签名设备凭据与强制 Ed25519 发布签名**：升级为 v2 时间受限 HMAC-SHA256 签名设备凭据（`device_proof_ttl_sec` 默认 30 天，支持 `X-Device-Proof` 与 `HttpOnly` Cookie 滑动续期及明文 `X-Device-Id` 防伪造隔离）；新增 `desktop/cmd/nekosign` 与自动更新器 `SHA256SUMS.txt` Ed25519 强制验签及 UI 验签徽标，CI 标签发布强制校验签名。
- **安全加固与前端分包提速**：自动更新器强制校验 SHA256 并加入 ZIP 解压防爆护栏（文件数/总体积/单文件上限、Zip Bomb 压缩比检测与符号链接拦截）；`filesystem` 模块新增句柄真实路径校验（`GetFinalPathNameByHandleW`）、有界读写、路径级锁、`O_EXCL` 排他创建与 `fs_edit_file` 外部修改检测以防御 TOCTOU；前端页面与弹窗全面 `React.lazy` + `Suspense` 懒加载并配置 Vite `manualChunks` 分包（主入口包体积由 504 kB 降至 95 kB）。
- **网页端额度监控智能加速与持久化缓存**：Gemini 额度监控升级逐跳重定向 Cookie 合并与浏览器指纹头，消除 `/sorry` 重定向循环；新增 `SNlM0e/bl` 缓存直连 `batchexecute` RPC 快路径、异常指数退避与 8 分钟后台 `RotateCookies` 保活，并将上次成功快照持久化至 `.cache/webquota_cache.json`（`0600`）以支持离线/降级动态倒计时展示。

### v0.9.4
- **原生 CDP 浏览器自动化模块 (`browser`)**：零重依赖直连本机 Edge/Chrome DevTools Protocol，新增 12 个 `browser_*` 工具（标签页管理、导航、`@eN` 语义快照、静默截图与视觉分析、点击/输入/选择/滚屏/等待、无弹窗上传、`eval_js` 与控制台/网络日志诊断），内置 `BrowserGuard` 域名策略并永久封禁 `127.0.0.1:8766` 本地管理面。
- **GUI 深色自适应 OCR、锁屏拦截与批量微动作**：`gui_ocr_window` 自动识别低亮度深色界面并执行 2× 放大反色与对比度增强双通道合并；全链路接入 Windows 锁屏/安全桌面检测（`[DESKTOP_LOCKED]`）；新增 `gui_action_batch` 单次微动作批处理（含前后像素变化检测 `visual_changed` 与可选末尾 OCR）、`gui_manage_window`、`gui_wait_for` 及 `gui_focus_window` 真实前台校验；Vision Bridge 默认 Gemini 模型升级为 `gemini-3.5-flash-lite`。
- **本地 Git 大提交双层懒加载与 OAuth 缺模块提醒**：Go 侧新增 `GetCommitFiles` / `GetCommitFileDiff`，前端提交记录视图重构为按文件折叠按需加载 + 路径搜索，`DiffViewer` 支持 250 行首屏 + `IntersectionObserver` 滚动分片渲染，彻底消除数十文件大提交卡顿；总览页对齐 5 模块计数，旧 OAuth 会话缺少新模块时自动高亮重授权提示。
- **全仓统一 `NekoPilot` 命名体系**：Python 包路径（`nekopilot`）、Go 模块（`nekopilot-desktop`）、前端包（`nekopilot-frontend`）、环境变量（`NEKOPILOT_*`）、OAuth 静态客户端（`nekopilot-client`）与令牌前缀（`nekomcp_` / `nekooauth_` / `nekosec_` 等）全量统一，桌面端首次启动自动无损迁移旧配置与 `.env` 键名，审计脱敏正则同步兼容新旧前缀。

### v0.9.3
- **MCP 能力自省与调用规范**：新增只读工具 `sys_get_capabilities` 与预置 Prompt `nekopilot_usage_guide`，向云端及本地 Agent 统一返回当前能力快照、服务端本地日期及 5 条核心调用规范（按日期建立工作区子目录、临时终端 Job Object 生命周期与 `sys_launch_app` 区分、Web 宿主纯文本视觉回退、局部编辑与软删除保护、安全透明回显）。
- **回收站清空与审计空态重构**：新增管理面接口 `POST /admin/trash/empty` 与 `POST /admin/trash/delete`（含递归目录体积统计、防越权路径校验与审计入账）；回收站界面支持搜索、来源筛选、空间占用展示、单项彻底删除与一键清空；回收站与 Git 改动工作区干净态升级为满高布局，Git 视图支持最近提交速览直达 Commit Diff。
- **交互引导、异常提醒与流光操控反馈**：新增只读交互式功能引导（`InteractiveTour`）；新增全局未读异常提醒徽标（修复顶栏异常胶囊样式溢出）、升级流光毛玻璃屏幕操控边框提醒；OAuth 授权页支持免确认码一键拒绝。
- **监控与稳定性优化**：网页端额度监控前端自动轮询调整为 30 秒（后端维持 5 分钟缓存 TTL）；修复 `Supervisor.Stop()` 主动停止/重启引擎时的进程清理竞态误报，并将 Turbo 模式启动提醒移出异常计数。

### v0.9.2
- **网页端额度监控**：总览页新增 Claude / ChatGPT Codex / Gemini 动态多窗口额度监控卡片，支持默认浏览器一键网页获取 + 剪贴板智能解析凭据并自动切回应用聚焦，内置 Gemini Cookie 自动续期保活。
- **本地图片与视觉桥接**：新增 `fs_read_image`（标准 MCP `ImageContent` + 可选 OCR / 图像剪贴板写入）与 `gui_analyze_image`（支持 Gemini / OpenAI 兼容 / 本地 Ollama VLM 纯文本视觉理解，未配置时回退 WinRT OCR），`gui_screenshot` 新增 `copy_to_clipboard` 图像位图复制；取消 `gui_clipboard` 纯文本长度限制。
- **结构化日志控制台与隧道扫描去重**：隧道进程日志与引擎运行日志统一升级为结构化控制台（时间列、等级徽标、工具/HTTP 标签、异常筛选、单行复制与 QUIC+TUN 诊断）；扫描本机隧道自动排除 NekoPilot 内置托管进程避免重复展示。
- **交互体验与视觉焕新**：新增全局毛玻璃悬停提示（`NekoTooltipLayer`）与统一确认弹窗（`ConfirmModal`），更新应用图标与视觉素材，精简各模块功能说明。

### v0.9.1
- **无状态会话与视觉能力**：启用 `stateless_http=True` 彻底消除长会话 404 断连；新增遮挡窗口 `PrintWindow` 优先截屏与零依赖 WinRT 本地 OCR（`gui_ocr_window`）。
- **日志分流与持久化**：过滤无状态模式 `Terminating session: None` 刷屏日志，拆分 `[stdout]` / `[stderr]` 流并抑制双 Uvicorn 重复横幅；Go 侧支持 `logs/server.log` 5MB 自动轮转，前端按精确日志级别着色。
- **文件操作一致性**：统一 `fs_write_file` 与 `fs_edit_file` 原子写入；Turbo 模式外部路径删除统一走 `.cache/trash` 软删除并附带原路径元数据。
- **敏感信息保护**：审计日志升级递归与正则深度脱敏；关闭 Turbo 自动暴露进程命令行并对 opt-in 命令行打码；Python 与 Go 双端全面实现 Token / OAuth 密钥 `.env` 隔离与自动迁移。
- **测试覆盖完善**：补齐 `system`、`gui`、文件一致性、敏感信息保护及 Go `configstore` / `supervisor` / `tunnelmgr` 单元测试（Python 41 项 + Go 11 项全量通过）。
