<div align="center">

<img src="desktop/frontend/public/mark.png" alt="NekoPilot Logo" width="96" />

# NekoPilot

**安全可控的本地电脑操控 MCP 服务器与 Windows 原生桌面控制端**

[![Version](https://img.shields.io/badge/VERSION-v0.9.3-C4B5FD?style=for-the-badge&labelColor=555555)](server/pyproject.toml)
[![Platform](https://img.shields.io/badge/PLATFORM-WINDOWS-8EC5FC?style=for-the-badge&labelColor=555555)](#环境要求)
[![Python](https://img.shields.io/badge/PYTHON-3.11%2B-A7F3D0?style=for-the-badge&logo=python&logoColor=white&labelColor=555555)](server/pyproject.toml)
[![Go](https://img.shields.io/badge/GO-1.23%2B-FF85B3?style=for-the-badge&logo=go&logoColor=white&labelColor=555555)](desktop/go.mod)
[![WebUI](https://img.shields.io/badge/WEBUI-REACT%20%2B%20VITE-FFE082?style=for-the-badge&logo=react&logoColor=white&labelColor=555555)](desktop/frontend/package.json)

让云端 Web 智能体（Gemini / ChatGPT / Claude / Dify / Coze）与本地客户端，以**严格沙箱、可审计、可一键急停**的方式安全调用本机文件系统、终端命令、窗口 GUI/OCR 与系统进程能力。

</div>

---

## 核心特性

- **双端口物理隔离架构**：
  - **数据面 (`127.0.0.1:8765`)**：提供标准 **MCP 无状态 Streamable HTTP (`/mcp`)** 与兼容 **SSE (`/sse`)**，内置 **OAuth 2.1**（PKCE S256 + RFC 8414 / 9728 / 7591 自动发现与动态注册）、高熵 Bearer Token、**新设备 2FA 本地信任审批**、Host 防重绑定（支持 cpolar / Cloudflare 等公网隧道域名）以及 CORS + PNA 预检。
  - **管理面 (`127.0.0.1:8766`)**：仅监听本地回环并校验每次启动随机生成的 `LOCAL_PC_MCP_ADMIN_SECRET`，用于桌面端实时同步健康指标、审计流与急停开关，永不经公网隧道暴露。
- **严格沙箱 + 可选 Turbo 无限制模式**：
  - 默认严格沙箱按模块粒度管控 `filesystem`、`terminal`、`gui`、`system` 四大能力，支持单工具禁用与调用并发/速率限制。
  - 按需开启 **Turbo 无限制模式**（需高风险确认）可解除路径、命令、窗口与应用白名单，并解锁 `term_run_shell` 与全屏截屏/OCR，同时依旧保留急停锁定、统一软删除与敏感信息脱敏防线。
- **零依赖 Windows 原生视觉、OCR 与视觉桥接**：
  - `gui_screenshot` 与 `gui_ocr_window` 自动感知窗口遮挡状态，后台或被遮挡窗口优先通过 Win32 `PrintWindow` 后台采集，前台窗口走高速 `mss` 抓取；支持 `copy_to_clipboard=true` 直接写入系统图像剪贴板。
  - 内置零外部依赖的 **WinRT 本地 OCR 引擎**，直接返回文字内容与窗口相对点击坐标 `(rel_x, rel_y)`。
  - 新增 `fs_read_image`（本地图片读取）与 `gui_analyze_image`（支持 `.env` 配置 Gemini API / OpenAI 兼容接口 / 本地 Ollama VLM 的纯文本视觉桥接，未配置时自动回退本地 OCR），兼容过滤 `ImageContent` 的 Web 端 MCP 宿主。
- **全链路安全与密钥隔离**：
  - **`.env` 密钥隔离**：Python 端与 Go 桌面端统一将 MCP Token、OAuth 审批码、静态 Client Secret、网页额度凭据与视觉桥接密钥写入 `.env`（支持进程环境变量优先覆盖），`config.yaml` 仅保存 `*_env` 变量名引用，旧版明文配置在加载时自动迁移。
  - **原子写入与统一软删除**：`fs_write_file` 与 `fs_edit_file` 均采用同目录临时文件 + `fsync` + `os.replace` 原子替换；无论严格模式还是 Turbo 模式，开启 `soft_delete` 后删除均移入 `.mcp_trash` 或 `.cache/trash`（附原路径 `.meta.json` 元数据）。
  - **深度脱敏与进程隐私保护**：审计日志递归脱敏嵌套参数及文本内嵌凭据；`sys_list_processes` 即使在 Turbo 模式下也不自动暴露进程命令行，显式开启 `expose_process_cmdline` 后仍会对敏感参数自动打码。
- **Wails v2 原生桌面控制端**：
  - 无边框毛玻璃双主题 UI（浅色樱花粉 / 深色暮玫夜），支持最小化系统托盘、全局毛玻璃悬停提示、系统级屏幕流光操控提醒与 **`Ctrl + Alt + Shift + K`** 全局急停锁定。
  - 内置总览仪表盘（含 Claude / ChatGPT Codex / Gemini 网页端多窗口额度监控与默认浏览器一键剪贴板捕获）、沙箱策略编辑器、实时审计（SSE 推送 / 文件 Diff 回滚 / 回收站 / Git 改动）、结构化引擎运行日志台与公网隧道管理（Cloudflare Tunnel / FRP / 外部隧道自动探测）。

---

## 系统架构

```text
                      ┌─────────────────────────────────────────┐
                      │  Web Agents / MCP Clients (Cloud/Local) │
                      │   OAuth 2.1 (PKCE) / Bearer + 2FA Trust │
                      └────────────────────┬────────────────────┘
                                           │ HTTPS (Tunnel / Localhost)
                                           ▼
┌────────────────────────────────────────────────────────────────────────────┐
│                   Python MCP Core Engine (local_pc_mcp)                    │
│  ┌───────────────────────────────────┐  ┌───────────────────────────────┐  │
│  │  Data Plane  127.0.0.1:8765       │  │  Admin Plane  127.0.0.1:8766  │  │
│  │  • /mcp (Stateless Streamable)    │  │  • Loopback + Ephemeral Secret│  │
│  │  • /sse + /messages/              │  │  • Health / OAuth / 2FA Trust │  │
│  │  • /.well-known/oauth-* + /oauth  │  │  • Live Audit SSE / Panic API │  │
│  └─────────────────┬─────────────────┘  └───────────────▲───────────────┘  │
│                    ▼                                    │                  │
│   Security Middleware → Guarded Tools (fs / term / gui / sys) → Audit Log  │
└─────────────────────────────────────────────────────────┼──────────────────┘
                                                          │ Local IPC / HTTP
                      ┌───────────────────────────────────┴───┐
                      │   NekoPilot Desktop (Wails v2 + Go)   │
                      │   React + TypeScript + Vite + Systray │
                      │   Supervisor • TunnelMgr • ConfigStore│
                      └───────────────────────────────────────┘
```

---

## 内置 MCP 工具一览（共 26 个）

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
| `gui_list_windows` | 列出可见桌面窗口（含 `window_id`、标题、进程与坐标） | 严格模式下按 `allowed_windows` 过滤 |
| `gui_focus_window` | 还原并聚焦指定窗口 | 校验窗口白名单 |
| `gui_screenshot` | 截取窗口（Turbo 下支持 `window_id=0` 全屏），可选附带 OCR 或写入图像剪贴板 | 遮挡窗口自动切换 `PrintWindow` 后台截屏 |
| `gui_analyze_image` | 分析本地图片或实时窗口/全屏截图，以纯文本返回视觉理解结果与可选 OCR | 走 `.env` 视觉桥接器（Gemini / OpenAI 兼容 / 本地 Ollama VLM），未配置时自动回退 WinRT OCR |
| `gui_ocr_window` | 调用本地 WinRT OCR 提取窗口文本及点击中心坐标 | 零外部依赖，返回窗口相对坐标 `(rel_x, rel_y)` |
| `gui_inspect_ui_tree` | 读取 Windows UI Automation 控件树及相对坐标 | 校验窗口白名单与最大深度 |
| `gui_mouse_action` | 执行点击、双击、右键、移动、滚轮操作（支持 `background=true` 后台 UIA / Win32 静默操控，不占光标） | 窗口相对坐标安全裁剪，禁止越界 |
| `gui_keyboard_input` | 输入文本或发送组合键（支持 `background=true` 静默输入） | 严格模式下拦截 `alt+f4`、`win+r`、`ctrl+alt+del` 等高危热键 |
| `gui_clipboard` | 读写本机纯文本剪贴板（无字符长度限制） | 需显式开启 `allow_clipboard` 或 Turbo 模式 |

### 系统与应用管理 (`system`)

| 工具名 | 说明 | 安全策略 |
| --- | --- | --- |
| `sys_get_capabilities` | 获取当前生效的能力快照、沙箱/Turbo 模式、服务端本地日期及推荐当日工作目录与调用规范（兼容不透传 `resources` 的 Web 宿主） | 只读自省 |
| `sys_get_status` | 获取本机 CPU、内存、OS 版本与工作区磁盘状态 | 脱敏只读遥测 |
| `sys_list_processes` | 列出运行中进程（支持名称过滤与仅看受管进程） | 默认隐藏命令行（Turbo 亦不自动暴露）；显式开启后仍自动脱敏敏感参数 |
| `sys_launch_app` | 按别名启动桌面应用并追踪受管 PID（支持按需 `elevate=true` 提权） | 严格校验 `allowed_apps`、提权开关、参数开关与控制字符 |
| `sys_close_app` | 优雅关闭受管或白名单应用进程（超时回退强杀） | 保护系统关键 PID 与引擎自身进程树，校验 `create_time` 防 PID 复用误杀 |
| `sys_restart_engine` | 优雅重启 Python MCP 引擎并由桌面端自动拉起 | 需显式开启 `allow_engine_restart` |

---

## 安全模型与密钥管理

### 严格沙箱 vs Turbo 无限制模式

| 维度 | 严格沙箱模式（默认） | Turbo 无限制模式（需二次确认） |
| --- | --- | --- |
| 文件路径访问 | 仅限 `allowed_roots` 且受 `deny_globs` 拦截 | 允许访问本机任意路径 |
| 文件删除策略 | 软删除至工作区 `.mcp_trash` | `soft_delete: true` 时统一软删除至 `.cache/trash` 并记录原路径 |
| 终端命令 | 仅允许 `term_exec` 白名单命令（`shell=False`） | 解锁 `term_run_shell`（PowerShell / CMD） |
| 窗口与截屏 | 仅限 `allowed_windows`，禁止全屏与高危热键 | 允许全窗口操作与 `window_id=0` 全屏截屏/OCR |
| 进程命令行 | 默认隐藏 | 依旧默认隐藏；仅在显式设置 `expose_process_cmdline: true` 时返回脱敏后的命令行 |
| 急停与审计 | 全局急停热键 + 全量脱敏审计日志 | 同等强制生效 |

### 密钥隔离机制

NekoPilot 将所有敏感凭据与配置文件分离，优先级为：**进程环境变量 > 同目录 `.env` 文件 > 旧版明文回退**。

```yaml
auth:
  tokens:
    - id: "default-web-agent"
      token_env: "LOCAL_PC_MCP_TOKEN"
      allowed_modules: ["filesystem", "terminal", "gui", "system"]
  oauth:
    enabled: true
    approval_passcode_env: "LOCAL_PC_MCP_OAUTH_PASSCODE"
    static_client_id: "local-pc-mcp-client"
    static_client_secret_env: "LOCAL_PC_MCP_OAUTH_CLIENT_SECRET"
```

- 通过 `local-pc-mcp init` 或桌面端保存配置时，密钥自动写入 `.env`（权限 `0600`），`config.yaml` 不再保留明文。
- 桌面端首次加载含明文密钥的旧版 `config.yaml` 时，会自动迁移密钥到 `.env` 并原子重写去敏后的 `config.yaml`。

---

## 快速开始

### 环境要求

- **操作系统**：Windows 10 / 11（64 位，OCR 功能依赖系统内置 Windows.Media.Ocr 语言包）
- **Python**：`>= 3.11`
- **Go**：`>= 1.23`（编译桌面端时需要）
- **Node.js**：`>= 18`（构建 React + TypeScript 前端时需要）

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
.\server\.venv\Scripts\local-pc-mcp.exe init --dir .

# 校验配置与沙箱边界
.\server\.venv\Scripts\local-pc-mcp.exe check-config --config .\config.yaml

# 启动双端口 HTTP + SSE + Admin 服务
.\server\.venv\Scripts\local-pc-mcp.exe serve --config .\config.yaml

# 或以 stdio 模式直连本地 MCP 客户端
.\server\.venv\Scripts\local-pc-mcp.exe serve --config .\config.yaml --transport stdio
```

---

## 使用引导

首次启动桌面端时会自动弹出 **4 步交互式使用引导**（后续可随时点击右上角书本图标重新打开）。完整接入流程如下：

### 第 1 步：确认引擎运行与沙箱策略
1. 启动 `NekoPilot.exe` 后，左侧状态栏显示「沙箱运行中 :8765」即表示 Python 核心引擎已就绪。
2. 前往「**沙箱策略**」按需启用能力模块：
   - 日常文件协作：保持默认的 `filesystem`（限定在 `sandbox_workspace` 目录）与 `system`。
   - 需要执行命令行或操控桌面窗口：按需开启 `terminal` / `gui`，并添加允许的命令模板或目标窗口白名单。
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
  1. 在「**总览**」页复制主 Bearer Token，以请求头 `Authorization: Bearer <LOCAL_PC_MCP_TOKEN>` 传入。
  2. 首次来自新设备的请求会触发桌面端 2FA 审批弹窗，批准后自动加入本机信任名单，后续免重复确认。

### 第 4 步：日常监控、急停与故障排查
- **一键急停**：任意时刻按下全局热键 **`Ctrl + Alt + Shift + K`**（或点击左下角「一键急停」），立即拒绝所有远端请求并终止正在执行的子进程。
- **改动审查、一键回滚与回收站管理**：在「**实时审计**」页切换至「**文件改动**」可查看每次 `fs_write_file` / `fs_edit_file` / `fs_move_file` / `fs_delete_file` 的红删绿增 Diff 并一键回滚至修改前快照（快照存于 `.cache/snapshots/`）；切换至「**回收站**」可扫描 `.mcp_trash/` 与 `.cache/trash/` 并查看占用空间，支持一键还原、单项彻底删除或一键清空全部；切换至「**Git 改动**」可直接查看项目或任意本地仓库的实时未提交改动 (`git status` / `git diff`)、工作区干净态提交速览与本地提交记录（选中提交可查看完整 Commit Diff）。
- **版本更新日志**：点击左侧栏底部的 **`NekoPilot 0.9.3`** 版本号即可弹出版本更新日志窗口，浏览各版本特性迭代。
- **排障定位**：
  - 权限被拦截或 401 鉴权失败：查看「**实时审计**」中的 `DENY` 记录与 `auth_reason`。
  - 服务启动异常或请求耗时定位：查看「**引擎日志**」（实时区分 `[stdout]` / `[stderr]`），历史日志自动落盘在 `logs/server.log`（5MB 轮转）。

### 已知限制与实用建议
- **Web 网页端 Agent 无法直接查看 `ImageContent` 截图**：部分网页 MCP 宿主会过滤工具返回的二进制 `ImageContent` 图像块；在此类环境下可采用三种方式：
  1. 在 `.env` 中配置 `GEMINI_API_KEY`（或 `NEKOPILOT_VISION_BASE_URL` + `NEKOPILOT_VISION_MODEL`，兼容 OpenAI / 本地 Ollama VLM），直接调用 **`gui_analyze_image`** 以纯文本获取完整图像识别结果；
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
│   ├── pyproject.toml           # 依赖与 CLI 入口定义 (v0.9.3)
│   ├── src/local_pc_mcp/
│   │   ├── cli.py               # init / check-config / serve CLI
│   │   ├── config.py            # Pydantic 配置模型与 .env 密钥加载
│   │   ├── runtime.py           # 运行态、急停锁、受管进程防复用追踪
│   │   ├── server.py            # 双端口装配、无状态 HTTP 与日志分流
│   │   ├── admin_api.py         # 127.0.0.1:8766 隔离管理面与审计 SSE
│   │   ├── modules/             # filesystem / terminal / gui / system / image_utils 工具实现
│   │   └── security/            # auth / oauth / device_trust / audit / change_tracker / guards
│   └── tests/                   # 69+ 项安全、沙箱、OAuth、视觉桥接与模块单元测试
└── desktop/                     # Wails v2 原生 Windows 桌面控制端
    ├── app.go / main.go         # Wails 绑定、热键急停与系统托盘
    ├── build.ps1                # 一键构建脚本
    ├── internal/
    │   ├── configstore/         # 配置读写、.env 密钥隔离与自动迁移
    │   ├── supervisor/          # Python 子进程守护与 server.log 5MB 轮转
    │   ├── tunnelmgr/           # Cloudflare / FRP 隧道托管、本机探测与日志管理
    │   ├── webquota/            # Claude / ChatGPT Codex / Gemini 网页端额度监控与凭据捕获
    │   ├── adminclient/         # 本地管理面 API 客户端
    │   ├── gitinfo/             # 本地 Git 状态、Diff 与版本更新日志解析
    │   └── winnative/           # Windows 全局热键、提权自启与窗口原语
    └── frontend/                # React 18 + TypeScript + TailwindCSS + Vite UI
```

---

## 测试与验证

```powershell
# 运行 Python 后端单元测试（69 passed, 2 skipped）
.\server\.venv\Scripts\python.exe -m pytest server\tests -v

# 运行 Go 桌面端单元测试（37 项）与静态检查
cd desktop
go test -count=1 -v ./internal/...
go vet ./...

# 前端 TypeScript 类型检查
cd frontend
.\node_modules\.bin\tsc.cmd --noEmit
```

---

## 版本记录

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
