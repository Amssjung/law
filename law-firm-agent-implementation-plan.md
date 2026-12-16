# 律所办案 Agent 实现计划（律所私有化版）

依据：[律所办案 Agent 产品构想（律所私有化版）](./law-firm-agent-concept.md) · 修订日期：2026-12-16

**首版交付目标：** 在一家律所部署一套私有服务和 Web 管理端，在两台 Windows 办公电脑安装桌面 APP。管理员配置成员与设备，两位律师和一位助理用两件虚构的跨境货款案完成接谈、协作、庭审回放、履行、归档和类案复用。第二位律师不打开旧卷也能生成新案补证任务。移动端 APP 在桌面版验收后接入同一服务。

本文是开发计划。仓库目前只有产品构想和本计划，以下目录、服务、脚本及验收结果均为待交付项。首版通过代表可以进入受控试点，不代表可以直接导入真实案卷。

## 一、首版范围和技术路线

### 1. 先做什么，暂缓什么

- **首版交付物（M0–M7）**：Windows x64 桌面安装包、律所服务器部署包、内网 Web 管理端、版本兼容清单及安装、升级、备份恢复手册。一个律所独立部署一套服务，不交付个人单机版或公共云服务。
- **首版必备**：账号和权限、接谈及冲突初筛、案件工作区、材料与版本、争点与证据、期限提醒、客户沟通、决策复核、履行与移交、归档、案例卡发布和两案对照。提供工作台与审核中心。
- **首版庭审演示**：回放虚构文字流、人工标记、按争点调阅预先核准的材料、分级留存、正式笔录入卷。禁止 AI 时只能使用获准的人工功能。首版不接麦克风，不连接真实法庭。
- **移动端首期（M8）**：查看本人待办、已确认期限和授权摘要，提交接谈要点与拍照补件。手机端只提交待核材料，不做正式审批、整卷下载或庭审采集。
- **后续专业能力**：获准的语音转写、扫描件 OCR、正式笔录自动比对、外部法源检索、法定期限复核、文书联动。首版只登记人工核实的规则和日期，不自动给出法定截止日。
- **后续扩展**：多案统计、历史卷宗批量导入、多语言、非诉业务模板及律所系统集成。首版保留多法域、程序阶段、语言和规则版本字段，不声称覆盖全部法域。

### 2. 三个入口如何共用所内服务

**桌面 APP 是办案主入口。** Tauri 2 将 React + TypeScript 界面打包进本地安装程序，Rust 负责受限的文件选择、拖放、系统通知和窗口管理。应用启动后连接律所指定服务，不在窗口中加载远程办案网页，也不在每台办公电脑启动 Django、数据库或模型。

- **桌面端**：工作台、案件工作区、庭审窗口、审核中心和历年案卷库。原件与建议可并排查看。文件访问只覆盖用户明确选中的材料，导入前确认目标案件；通知不显示案名、客户或正文。
- **Web 管理端**：在 Django 内用专用模板实现 `/manage/`，管理人员、团队、角色、设备、模型、留存策略、服务状态、备份结果和审计。使用独立管理权限和受限页面，不将 Django 超级管理员界面作为律所日常入口。管理身份不附带阅卷和业务审批权。
- **移动端**：复用版本化 API 和数据定义，单独设计小屏流程。先评估 Tauri 2 移动端对相机、受管存储和分发的支持，M8 真机验证后再锁定移动工具链；不把桌面页面直接缩小。
- **律所服务器**：Django 统一承载业务、权限和 Agent 技能；Django REST Framework 提供 `/api/v1/`，Channels 通过 `/ws/v1/` 处理实时协作。原件、数据库、后台任务、所内 Ollama 推理和备份由律所管理，客户端只访问应用入口。

### 3. 接口、数据与断网行为

- **接入与权限**：部署时使用律所受信任的 HTTPS/WSS 地址，外勤通过律所批准的网络接入。桌面和移动端按人、设备建立可撤销会话，凭据交系统安全存储；管理端采用独立的浏览器会话。服务端默认拒绝访问，逐次核对用户、律所、设备、案件、材料、用途和当前授权。无归属、未授权或权限不明的材料先隔离，不能进入搜索、预览、下载、导出或模型上下文。
- **接口约定**：M0 发布接口定义和最低客户端版本；M1–M6 逐步增加身份与设备、接谈、案件、材料、任务、决策、庭次、履行、归档和案例卡接口。M8 仅开放移动端所需操作。跨端写入携带请求编号与记录版本；重复提交返回原回执，旧版本修改须由用户核对差异，不覆盖他人更改。
- **断网与撤权**：公网断开不影响仍可访问的所内服务。与所内服务失联时，客户端遮蔽案情、停用受保护操作，不持久化待传案情。状态不明的请求重连后先查回执。停用设备或账号时，服务端拒绝后续请求并终止相关实时连接；重新接入须核验权限和版本。
- **数据与文件**：PostgreSQL 保存结构化记录、权限和版本。原件放在非公开目录，记录文件摘要、版本和页码定位；每次下载重新授权。数据库与文件一起备份和恢复。
- **后台任务**：允许持久化的解析、提取和草稿生成写入任务表。独立进程领取任务，按“材料版本＋任务类型＋处理版本”去重。失败可重试，旧版本输出不覆盖新判断。撤权后不得继续处理或交付结果。
- **检索**：本案证据和所内案例卡使用不同查询入口。先按授权和结构化条件筛选，再按争点、关键词、同义词和证据组合排序。首版以可解释的检索为主，模型只比较已获准的候选项。
- **实时路径**：只有庭方及案件授权允许向所内服务器传输时，才发送获准发言。每条消息核对庭次、成员和权限。仅限当庭的内容只在短时内存会话处理，不进任务表、消息历史、日志或检索库；无法保证不留存则停用该路径。断连时停止采集，不补传。普通待办通知只发变更信号，客户端经授权再取详情。

### 4. 将 Agent 拆成可独立验证的业务技能

在 Django 项目内实现六个技能模块，共用权限检查、模型接口和审核流程。技能只接收本次任务获准使用的材料，不自行读取其他案卷、调用外部服务或执行审批。以下开源项目仅作设计参考，不安装第三方 Skill，也不引入其运行环境。

| 技能与阶段 | 输入 → 输出 | 必测情形 |
| --- | --- | --- |
| 事实提取（M3） | 材料版本与页段 → 带出处的候选陈述 | 金额归属不明时保留不同口径 |
| 时间线整理（M3） | 陈述、事件日期与来源 → 去重后的事件及差异 | 同一事件多来源不丢失，日期冲突不强行合并 |
| 证据分析（M3） | 待证明事项与正反材料 → 支持范围、反证和缺口 | 仅凭签收单不能认定质量合格 |
| 策略复评（M3） | 原方案前提、变化及客户授权 → 备选方案与待确认事项 | 同意谈判不能视作同意签约 |
| 庭审辅助（M4） | 当庭许可、发言与庭前材料 → 一条提示和依据 | 仅限实时的内容不能生成持久化记录 |
| 类案对照（M6） | 新案争点与获准案例卡 → 异同、适用边界和追问 | 旧卡撤回后不得再次使用 |

每个技能声明输入输出格式、允许用途、留存限制、技能与提示词版本、测试样本和停用方式。调用前和结果交付前均复核授权。升级时先重跑该模块的正反例及相关跨模块流程，失败可单独停用，保留人工办理入口。

**事实与决策分开存储。** 参考 [chronology](https://github.com/anthropics/claude-for-legal/blob/4a6c651889c97cc9140580363c73e0eb17379c2b/litigation-legal/skills/chronology/SKILL.md) 和 [matter-update](https://github.com/anthropics/claude-for-legal/blob/4a6c651889c97cc9140580363c73e0eb17379c2b/litigation-legal/skills/matter-update/SKILL.md)，事实时间线记录事件、来源、争议和核实状态，内部决策记录另存当时的方案、理由、授权与执行结果。两者按版本关联，分别授权。对外草稿仅从获准对外使用的字段生成，不能把内部策略先交给模型再要求它自行删去。

**引文逐项核对。** 借鉴 [deposition-prep](https://github.com/anthropics/claude-for-legal/blob/4a6c651889c97cc9140580363c73e0eb17379c2b/litigation-legal/skills/deposition-prep/SKILL.md) 的逐项核对方法，不套用特定法域的程序规则。服务端先验证原件版本、页段及引文是否相符，再将复合结论拆成可核实的主张，逐项展示依据供律师确认。例如“买方收到货物且验收合格”只有交付依据时，后半句须单列待核，不能把整句标为已证实。

## 二、工具与版本基线

### 1. 已核对的本机环境

开发目录为 `D:\law\law-1`。以下为编制时的本机情况，不是其他开发者必须使用的安装路径。

- Windows `10.0.26300.10251`，Windows PowerShell `5.1.26100.10248`，Git `2.55.0.windows.5`。
- WSL `3.0.5.0`，Ubuntu `24.04` 使用 WSL 2。已确认 Docker CLI 与 Engine 均为 `29.9.2`，服务端平台为 `linux/amd64`，Docker Compose 为 `5.6.1`。查询 Docker Hub 清单时曾超时，目标数据库镜像仍待 M0 验证。
- 主机 Python `3.13.9` 来自 Anaconda；项目另建 `.venv`，不改全局环境。已核对 Node.js `26.13.1`、npm `11.20.0`。当前 PowerShell 未找到 `rustup`、`rustc`、`cargo`，须在 M0 核实安装状态及 PATH。
- 内存约 32 GB，NVIDIA GeForce RTX 5060 Ti，显存约 16 GB，驱动 `621.40`。可作为本地模型试验机，实际吞吐量以验收测试为准。

### 2. 项目拟锁定的版本

| 工具 | 目标版本 | 用途 |
| --- | --- | --- |
| Node.js / npm | `26.13.1` / `11.20.0` | 桌面前端开发和构建，办公终端不需要 |
| Rust / Cargo | Rust `1.100.1`，随附 Cargo，`x86_64-pc-windows-msvc` | Tauri 原生层；用 `rust-toolchain.toml` 固定 |
| Windows 构建组件 | Visual Studio Build Tools 2022 `17.x`、MSVC `v143`、Windows 11 SDK `10.0.26100.0` | 选择“使用 C++ 的桌面开发”；记录实际补丁版本 |
| WebView2 | Evergreen Runtime x64 | Windows 窗口渲染；每次发版记录验证版本，提供内网离线安装方案 |
| Tauri 2 | `tauri` `2.13.1`、`tauri-build` `2.8.1`、`@tauri-apps/cli` `2.13.1`、`@tauri-apps/api` `2.13.0` | 桌面窗口、原生调用、安装包 |
| React / React DOM / TypeScript | `19.3.1` / `19.3.1` / `7.0.2` | 桌面操作界面与接口类型 |
| Vite / React 插件 / Vitest | `8.4.4` / `6.3.1` / `5.1.2` | 构建、开发服务和前端测试 |
| Tailwind CSS / Vite 插件 / shadcn CLI | `4.3.5` / `4.3.5` / `4.24.1` | 样式与组件；选用的组件源码随项目管理 |
| uv | `0.13.16` | 已在本机核对，用于安装解释器、创建虚拟环境、锁定依赖 |
| CPython | `3.13.18` | 项目运行时，固定到 `.python-version` |
| Django / Django REST Framework | `5.2.20`（5.2 LTS）/ `3.18.3` | 业务服务、权限、Web 管理端和 REST API |
| Channels / Uvicorn / websockets | `4.3.2` / `0.58.0` / `17.4` | ASGI 服务与庭审实时通信 |
| PostgreSQL | `17.12` | 开发和测试数据库，候选官方镜像 `postgres:17.12-bookworm` |
| psycopg[binary] | `3.3.10` | Django 连接 PostgreSQL |
| pypdf | `7.4.0` | 按页提取文本型 PDF；无文本页转人工核对 |
| Playwright for Python | `1.66.0` | Web 管理端及浏览器中的 React 界面测试，不替代桌面安装包验收 |
| Ollama | `0.40.22` | 开发时本机运行，私有部署时由所内推理节点提供，仅服务端调用 |
| Qwen3 | `qwen3:8b` | 中文事实提取、复评建议和类案差异草稿 |

版本依据：[Python](https://www.python.org/downloads/) · [Django](https://pypi.org/project/Django/5.2.20/) · [PostgreSQL](https://www.postgresql.org/support/versioning/) · [psycopg](https://pypi.org/project/psycopg/) · [pypdf](https://pypi.org/project/pypdf/) · [Playwright](https://pypi.org/project/playwright/) · [uv](https://docs.astral.sh/uv/) · [Ollama](https://docs.ollama.com/) · [Qwen3](https://ollama.com/library/qwen3:8b)。

桌面与接口参考：[Tauri Windows 环境](https://v2.tauri.app/start/prerequisites/) · [Windows 打包](https://v2.tauri.app/distribute/windows-installer/) · [Rust](https://www.rust-lang.org/tools/install) · [Vite](https://vite.dev/guide/) · [Django REST Framework](https://www.django-rest-framework.org/) · [Channels](https://channels.readthedocs.io/)。

**版本锁定规则：** 以上为候选组合，尚未完成联合安装、编译或打包。M0 验证依赖解析、数据库迁移、客户端连接和 Windows 安装包，提交 `.python-version`、`pyproject.toml`、`uv.lock`、`desktop/package.json`、`desktop/package-lock.json`、`desktop/src-tauri/Cargo.toml`、`Cargo.lock` 及 Rust 工具链配置。固定镜像摘要，记录 Chromium、WebView2、模型清单摘要、量化方式和提示词版本。不兼容时先验证替代版本并更新本文，不使用浮动的 `latest`。

## 三、Windows 开发环境与律所部署

**先区分三类机器：** 开发机按第 1–5 节模拟客户端与服务器；律所服务器按第 6 节部署；律师办公电脑只需要 Windows、WebView2、受信任的所内连接配置和签名安装包。办公电脑不执行下面的开发命令。

### 1. 现在可以执行的检查

启动 Docker Desktop，选择 Linux 容器，确认 WSL 2 后端可用。使用普通 PowerShell，在项目根目录执行：

```powershell
Set-Location D:\law\law-1
git status --short --branch
wsl --version
wsl -l -v
docker version
docker compose version
uv --version
node --version
npm.cmd --version
rustup show
rustc -Vv
cargo --version
```

`docker version` 应同时显示 Client 和 Server。若只显示客户端或提示找不到 `dockerDesktopLinuxEngine`，先恢复引擎再继续。新增工具后重开终端再确认 PATH。首次搭建须为 MSVC、Rust 编译缓存、安装包、数据库镜像和模型分别预留空间。

**桌面构建前置条件**：在 Visual Studio Installer 中核对 Build Tools 2022 的 C++ 桌面工作负载、MSVC v143 和 Windows SDK，确认已安装 Edge WebView2 Runtime。若缺 Rust，按 [rustup 官方说明](https://rustup.rs/) 安装工具链管理器，选择 MSVC 目标。无需安装移动端 SDK 即可完成 M0–M7。

### 2. M0：首位开发者创建工程

仅在工程尚未创建时执行一次。其他开发者拿到骨架后直接使用第 4 节的启动步骤。本机已安装 uv，跳过下方安装命令；新电脑缺少 uv 时才执行：

```powershell
winget install --id astral-sh.uv --exact --version 0.13.16
```

重新打开 PowerShell，回到项目根目录：

```powershell
uv --version
uv python install 3.13.18
uv init --bare --python 3.13.18
uv python pin 3.13.18
uv add "Django==5.2.20" "psycopg[binary]==3.3.10" "pypdf==7.4.0"
uv add "djangorestframework==3.18.3" "channels==4.3.2" "uvicorn==0.58.0" "websockets==17.4"
uv add --dev "playwright==1.66.0"
uv run django-admin startproject config .
uv run python -m django --version
```

在同一仓库的 `desktop/` 下创建桌面工程。以下命令只用于首次生成骨架，不在已有客户端上重复执行：

```powershell
rustup toolchain install 1.100.1-x86_64-pc-windows-msvc
npm.cmd create tauri-app@4.7.5 desktop -- --template react-ts --manager npm
```

在 `desktop/rust-toolchain.toml` 指定上述 Rust 版本，确认 `src-tauri/Cargo.toml` 和 `package.json` 对齐第二章的版本。保留脚手架的 `tauri`、`dev`、`build` 脚本，增加 `test` 脚本执行 `vitest run`。Vite 只监听回环地址，`devUrl` 与端口一致，正式包使用编译后的 `dist`。配置 Tailwind Vite 插件、样式入口及 `@` 路径别名后再初始化组件。

```powershell
Push-Location desktop
npm.cmd install --save-exact react@19.3.1 react-dom@19.3.1 "@tauri-apps/api@2.13.0"
npm.cmd install -D --save-exact "@tauri-apps/cli@2.13.1" typescript@7.0.2 vite@8.4.4 "@vitejs/plugin-react@6.3.1" vitest@5.1.2 tailwindcss@4.3.5 "@tailwindcss/vite@4.3.5"
npx.cmd shadcn@4.24.1 init
npm.cmd run build
cargo check --manifest-path src-tauri/Cargo.toml
Pop-Location
```

服务端补齐 `compose.yaml`、`.env.example`、`.gitignore`、数据库、健康检查及开发数据初始化命令。配置 `config/asgi.py` 分发 HTTP 和 WebSocket 请求；管理端静态资源在开发环境单独配置，正式环境由所内网关提供。将 Django 密钥改为从环境读取，移除默认 SQLite 配置；缺少必要变量时明确报错。完成这些工作后才执行日常启动命令。

### 3. 配置约定

M0 提供 `.env.example`，至少包含以下字段。示例中的空值必须在本机生成或填写，不提交真实值。

```dotenv
APP_ENV=development
DJANGO_DEBUG=1
DJANGO_SECRET_KEY=
DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost
POSTGRES_DB=law_dev
POSTGRES_USER=law_dev
POSTGRES_PASSWORD=
DB_HOST=127.0.0.1
DB_PORT=55432
PRIVATE_MEDIA_ROOT=./var/private
MODEL_BACKEND=fixture
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen3:8b
ALLOW_EXTERNAL_TRANSFER=0
HEARING_DEFAULT_MODE=disabled
```

- `compose.yaml` 只启动 `db` 服务，端口绑定 `127.0.0.1:55432:5432`，使用命名卷和 `pg_isready` 健康检查。仅把 PostgreSQL 所需变量传入数据库容器。开发库和测试库使用不同库名，测试文件使用临时目录。
- 开发机运行 ASGI 服务、后台进程和可选的 Ollama。`uv run --env-file .env` 加载服务端配置；Django 需显式解析布尔值，不能将字符串 `0` 当作开启。
- 客户端首次启动时选择律所下发的服务地址。仅开发构建允许回环地址 `http://127.0.0.1:8000` 和对应的 `ws://`；正式版本只接受受信任的 HTTPS/WSS 服务。原生层仅开放所需命令，前端不得读取服务端 `.env`。安装包与前端构建变量不含数据库凭据、模型访问配置或签名私钥。
- `.gitignore` 排除 `.env`、`.env.test`、`.venv/`、`var/`、`node_modules/`、`dist/`、Rust `target/`、签名材料、模型文件、数据库备份和测试产物。只提交配置样例和虚构样本。真实客户材料不进入代码仓库、公共 CI 或模型训练集。
- `MODEL_BACKEND` 支持 `off`、`fixture`、`ollama`。`fixture` 仅对预置虚构样本返回固定输出，界面必须标明“模拟结果”。禁用或故障时保留人工工作流，不自动切换到云端。

### 4. M0 交付后的日常启动

以下命令是工程应实现的运行约定。首次启动才复制配置，已存在的 `.env` 不覆盖。

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
uv sync --locked
uv run --locked playwright install chromium
npm.cmd --prefix desktop ci
```

首次配置时分别生成两段独立随机值，填入本机 `.env` 的 `DJANGO_SECRET_KEY` 和 `POSTGRES_PASSWORD`，再继续。可用 `uv run --locked python -c "import secrets; print(secrets.token_urlsafe(48))"` 每次生成一段。不得把输出贴入提交或验收报告。

**数据库镜像首次获取与断网处理：** M0 先用 `docker compose pull db` 获取候选镜像，核对平台、版本和仓库摘要后在 Compose 中锁定摘要。遇到网络超时，先确认 Docker 引擎正常，网络恢复后重试，最多两次。若提示标签不存在或平台不匹配，停止重试并核对发布版本。不得自动改用本机旧版 PostgreSQL。

日常启动前，用 `docker compose config --images` 确认引用，再用 `docker image inspect <锁定的镜像引用>` 核对本机缓存。若本地已存在匹配的镜像，即使 Docker Hub 暂时不可达，也可以按下方命令启动。缺少对应镜像时先拉取；仍失败则暂停数据库步骤，保留已有容器和数据卷。

```powershell
docker compose up -d --wait --pull never db
docker compose ps
uv run --locked --env-file .env python manage.py check
uv run --locked --env-file .env python manage.py migrate
uv run --locked --env-file .env python manage.py seed_demo
uv run --locked --env-file .env uvicorn config.asgi:application --host 127.0.0.1 --port 8000 --reload
```

保持服务端运行。另开项目根目录终端启动桌面窗口，Tauri 根据 `beforeDevCommand` 启动 Vite，无需再启动一份前端服务：

```powershell
npm.cmd --prefix desktop run tauri -- dev
```

M2 起再开一个根目录终端运行后台进程：

```powershell
uv run --locked --env-file .env python manage.py run_worker
```

检查 `http://127.0.0.1:8000/health/`，从桌面 APP 连接测试服务，用浏览器打开 `http://127.0.0.1:8000/manage/`。M0 检查两个入口能否打开，M1 起分别用办案和管理账号验证权限。`seed_demo` 只允许在开发或测试环境运行，可重复执行，不重置已有案件。结束时分别停止开发进程，执行 `docker compose stop db` 保留数据卷。

### 5. M3：在开发机模拟所内推理

已安装 Ollama 时先核对版本，跳过安装命令。以下不是律师办公电脑的安装步骤。

```powershell
winget install --id Ollama.Ollama --exact --version 0.40.22
```

启动本机 Ollama，重新打开终端后执行：

```powershell
ollama --version
ollama pull qwen3:8b
ollama show qwen3:8b
Invoke-RestMethod http://127.0.0.1:11434/api/tags | Select-Object -ExpandProperty models
```

记录完整模型清单摘要，不能只记录可变标签。编制时注册表返回的主权重层大小为 `5,225,374,496` 字节，层摘要为 `sha256:a3de86cd1c132c822487ededd47a324c50491393e6565cd14bafa40d0b8e686f`；它与 `/api/tags` 中的整份清单摘要不是同一项。拉取模型只用于安装，推理服务仅监听本机，禁止向外部服务发送案情。

将 `.env` 的 `MODEL_BACKEND` 改为 `ollama`，重启 ASGI 服务与后台进程。先用虚构材料执行真实推理测试。若显存不足，先降低并发和输入长度，按页分段，不静默截断证据或更换模型。

### 6. M7：律所私有部署与桌面发布

1. **准备所内服务器**：以 Ubuntu Server 24.04 LTS x64 为试点基线，确认存储、备份位置、所内域名、受信任证书、网络接入方式和推理节点。按实际并发测试硬件，不把开发机配置视为容量承诺。
2. **部署服务**：交付 `deploy/compose.prod.yaml`、配置样例、固定摘要的镜像清单和迁移脚本。网关提供 HTTPS/WSS、管理页面和静态资源；应用、后台任务、PostgreSQL、私有文件及所内推理服务运行在受控网络内。关闭调试和演示数据入口。无公网环境可用经校验的离线交付包安装。
3. **验证实时协作**：首版小规模试点以单个 ASGI 服务进程承载实时会话，后台任务状态从数据库读取。内存通信不能跨进程广播；扩大为多进程或多节点前，须先验证跨进程通知与撤权机制，并确保仅限当庭内容不进入持久化队列。
4. **初始化管理端**：指定管理员建立团队、分配业务角色、登记设备、设置保留与模型策略。确认普通管理员不能打开案卷，再由授权业务人员导入虚构样本联调。
5. **构建和分发**：在 Windows 构建机执行下方命令生成 NSIS `.exe` 安装包。为隔离网络准备 WebView2 离线安装介质，签署应用与安装程序，记录版本、哈希和兼容的服务端范围，经律所内部渠道分发。未签名包仅用于开发测试。

```powershell
Push-Location desktop
npm.cmd ci
npm.cmd run tauri -- build --bundles nsis
Pop-Location
```

6. **升级与回退**：首版由管理员分批推送签名安装包，不从公网自动更新。先备份数据库和文件，再升级兼容旧客户端的服务端，确认试点设备正常后扩大范围。客户端低于最低版本时提示升级并阻止写入。保留上一版安装包和服务镜像；迁移不可逆时通过已验证的备份恢复流程回退。

## 四、按什么顺序实现

M0–M7 完成桌面 APP、Web 管理端和所内部署；M8 单独交付移动端 APP。每一步都要有可操作入口、测试样本和通过条件。M0 完成后再根据实测工作量确定工期。

### M0　工程骨架与可重复启动

- 项目根目录保留 `manage.py`、`config/`、`apps/`、`tests/`、`fixtures/` 和 `scripts/`。`templates/`、`static/` 服务于管理端，`desktop/src/`、`desktop/src-tauri/` 分放 React 界面和 Rust 原生层。`contracts/` 管理接口及事件定义，`deploy/` 存放所内部署配置样例。
- 完成依赖锁、健康检查、版本协商、演示数据入口和最小自动化检查。按第五章交付 `.env.test.example`、`config/settings_test.py` 和独立的 `compose.test.yaml`。
- 提供一份虚构合同、签收单、流水、检验报告草稿与签署版、两段模拟庭审发言以及预期答案。预期答案单独放入测试目录，不能传给模型。
- **通过条件**：全新工作目录可启动服务、打开管理登录页和独立桌面窗口。打出开发安装包，在无开发工具的 Windows 测试机连接隔离的测试服务，看到正确的服务版本；重复初始化不产生重复数据，重启后数据仍在。

### M1　Web 管理、设备权限、桌面接谈与立案

- 管理端交付团队、角色、设备启停和审计入口；桌面端交付首次连接、登录、锁屏、工作台和审核中心。管理账号与办案账号分别测试，业务审批不能从管理端绕过。
- 建立律所、用户、团队、角色、案件成员、授权范围、潜在事项、冲突命中及审核事件。演示账号覆盖承办律师、助理、其他团队律师和指定审核人，另设第二家虚构律所验证隔离。
- 冲突放行前只收必要主体和紧急日期。放行后才能深入访谈；委托范围、客户指示权和授权依据确认后才立案。工作台按当前权限显示临期、待核、待审和无人认领事项。
- **通过条件**：冲突未放行不能深入访谈或立案；未受理事项不能用于类案推荐。其他团队不能通过搜索、链接、下载或任务列表获知未授权案卷；助理不能批准自己的关键操作。用无归属、未授权和已撤权的材料分别验证默认拒绝访问，后台任务也不能读取。

### M2　材料、事实、争点与期限

- 在桌面端实现拖放导入、目标案件确认、传输状态与回执、原件预览及并排比对。测试上传中断、重复提交和两台电脑同时修改，不能重复建档或静默覆盖。
- 建立材料原件、版本、页段定位、事实陈述、事实时间线、争点、证据关联、期限和任务。先支持 PDF、纯文本与人工录入。扫描件保留原件，无法提取的页标为待核，不生成虚构内容。
- 实现 `run_worker`，处理文件摘要、重复检测、逐页解析和任务重试。金额用十进制定点数并记录币种；时间保存原时区、触发事件和核实状态。新版本只提出变更建议。
- **通过条件**：点击事实能返回正确原件与页码。签收单支持交付，不自动认定质量合格。归属未明的 10 万元不能直接冲减客户陈述的 80 万元；起算点不清时只创建核实任务。

### M3　Agent、客户沟通与决策追溯

- Web 管理端配置允许的模型、用途和留存限制，桌面端显示实际生效的能力及停用原因。管理端仅显示运行指标和必要的操作记录，不提供查看模型输入正文的入口。
- 按第一章第 4 节实现统一接口与首批四项技能：事实提取、时间线整理、证据分析和策略复评。每条建议返回类型、候选内容、材料版本、页段、支持原文、未知项和下一步。模型不直接修改正式记录、发信、付款或提交材料。
- 实现沟通纪要和独立的决策记录。保存原方案前提、变更原因、可选路径、律师意见、客户指示、批准版本和执行凭证。条件改变时暂停依赖旧授权的动作，但不停止期限提醒。
- **专项验证**：分别测试引文不存在、引文真实但只支持部分主张、材料相互矛盾三种情况。用带有独特标记的内部策略验证对外草稿的模型输入和生成结果都不含该策略。
- **通过条件**：款项归属确认后余额成为 70 万元，原陈述仍可查。客户回复“可以谈”不会授权签约；确认 60 万元分期方案后再改条款，必须重新审核。断开模型后仍能人工办案。

### M4　庭审回放与权限隔离

- 实现庭次、庭前材料包、发言回放、争点定位、律师单条提示和助理核对队列。庭前分别确认设备、输入源、分析、临时处理、留存、入卷和外传许可，任何未明确许可的能力默认关闭。
- 验证“允许使用设备，但禁止把发言传回律所”时不建立内容流。允许传输时，两台桌面 APP 通过获准的实时会话协同。禁止留存的内容不写 WebView 存储、原生临时文件、通知或日志；休庭暂停，复庭重新核对，撤权、断连或会话结束清理临时内容。另获授权的正式笔录按新来源入卷。
- **通过条件**：回放“从未收到第二批货”和“签收是否代表验收”两段发言，分别定位邮件与签收单、指出缺少签署版。按第五章第 2 节验证六种模式在庭审端的行为；M5、M6 分别补验归档和案例卡隔离，M7 全流程复测。

### M5　履行、非正常结束与归档

- 分开记录委托状态、程序进度和履行状态。按期管理金额、到期日、付款凭证与核销。客户暂缓、解除委托、律师退出、阶段届满或转所分别生成交接清单。
- 结案前核对剩余期限、移交责任人、客户告知、材料返还和费用。结案后按授权整理目录、缺件和一页摘要，律师批准归档后锁定版本。重启案件须复核权限并关联旧卷。
- **通过条件**：首期到账后第二期 30 万元仍为待核，取得第二期凭证并核销后方可记为付清。无人接收移交时提醒不中断；一审委托结束不自动标为全案胜诉或履行完毕。

### M6　历年案卷库与第二案复用

- 将原卷调阅与案例卡检索分开。按争点生成草稿，审核人检查复用许可、身份线索和脱敏结果，限定团队、用途和有效期。只归档不发布也能完成结案。
- 新案按争点、角色、法域、规则版本、程序与证据组合对照，展示相似点、关键差异、反例与不可照搬的结论。律师选择追问后生成本案任务，记录采用的卡片版本。
- **通过条件**：第二位律师可从截图发现签署页和批次号缺失，却打不开旧卷。无匹配时如实说明。旧案改判或授权撤回后，旧卡停止推荐、缓存失效，已采用的在办团队收到不泄露旧案内容的复核提醒。

### M7　桌面安装包、所内部署与首版验收

- 按第三章第 6 节交付安装包和部署包。在两台办公电脑与一个管理浏览器上联调，演练首次安装、内部升级、停用设备、撤销权限、断网重连及旧版回退。管理端显示服务和备份状态，不展示卷内正文。
- 把第五章的测试纳入统一入口，分别执行固定样本回归、真实模型评测和人工验收。每次提交运行不需要模型的测试；模型、提示词、权限策略或解析器变更后重跑相关专项测试。
- 在隔离环境从备份恢复数据库和文件，核对材料摘要、版本、权限、审核记录和撤回状态。演练模型停用、任务中断后恢复、版本回退，确认不会重复核销或重新发布旧卡。
- **通过条件**：验收证据齐全，所有阻断项清零，承办律师与权限审核人分别签字。开发服务器、演示账号和本地调试配置不得直接用于正式部署。

### M8　移动端辅助 APP（桌面首版验收后）

- 根据试点律所的 Android、iOS 设备和分发政策确定首发平台。先用真机验证 Tauri 移动端的拍照、文件处理、凭据存储和内部分发；若不能满足要求，再评估 React Native。复用服务端，不复制业务审批逻辑。
- 交付本人待办、已核准期限、获准摘要、接谈记录和拍照补件。拍摄前确认案件与许可，默认不写系统相册、不使用第三方云同步。上传取得回执后清理临时副本，失败时明确提示，不在后台静默重传。
- **通过条件**：在真实手机完成“拍照提交 → 桌面退回缺页 → 手机补齐 → 桌面审核入卷”。验证重复上传不产生重复材料、未经批准不能入卷、失联不误报成功、Web 端停用设备后手机不能再访问；关键审批在移动端接口也必须被拒绝。

## 五、最终如何验证

### 1. 自动化检查

M7 前交付下列测试入口。首次从 `.env.test.example` 创建 `.env.test`，填入独立的测试凭据。测试使用单独的 Compose 项目 `law-test`，只启动测试数据库，端口 `127.0.0.1:55433`，库名 `law_eval`，不复用开发数据卷。数据库镜像与开发环境锁定同一摘要，缺少缓存时按第三章第 4 节先获取镜像。

`config.settings_test` 只接受 `APP_ENV=test`、指定测试库和本机测试端口；配置缺失、指向开发库或文件路径与开发环境重叠时，必须在读写前退出。每次运行使用临时材料目录和虚构数据。管理页面由 Django `LiveServerTestCase` 配合 Playwright 验证；WebSocket 使用独立 ASGI 测试服务验证，不能以普通 HTTP 测试替代。

```powershell
uv sync --locked
npm.cmd --prefix desktop ci
npm.cmd --prefix desktop test
npm.cmd --prefix desktop run build
Push-Location desktop
cargo test --locked --manifest-path src-tauri/Cargo.toml
Pop-Location
docker compose --env-file .env.test -f compose.test.yaml -p law-test up -d --wait --pull never db
uv run --locked --env-file .env.test python manage.py check --settings=config.settings_test
uv run --locked --env-file .env.test python manage.py makemigrations --check --dry-run --settings=config.settings_test
uv run --locked --env-file .env.test python manage.py migrate --settings=config.settings_test
uv run --locked --env-file .env.test python manage.py test tests.unit tests.integration tests.e2e --settings=config.settings_test
uv run --locked --env-file .env.test python manage.py evaluate_agent --settings=config.settings_test --backend ollama --suite synthetic_v1
```

逐条执行，失败即停。Django 测试运行器创建临时库 `test_law_eval`，业务回归强制使用 `fixture` 或 `off`。最后的 `evaluate_agent` 是独立管理命令，不自动创建测试库，因此只允许在上述测试配置下使用 `law_eval`，只加载指定的虚构样本集。真实模型不可用时报告“未验证”，不得回退到固定答案。另测遗漏 `--settings`、误用开发配置时评测命令是否拒绝执行。

### 2. 庭审权限专项验证

每种模式使用不同的虚构标记句。分别从律师端、助理端、WebView 存储、原生临时目录、通知、数据库、文件、任务队列、日志、索引和测试备份核对标记句及其衍生摘要。再重复撤权、断开、关闭窗口和重新登录。单独验证允许设备但禁止回传时，服务器未收到发言。

| 测试条件 | 预期结果 |
| --- | --- |
| 禁止使用设备或 AI | 对应功能关闭，不采集输入，不调用模型 |
| 只允许电子手记 | 只接收人工笔记，不启用麦克风、转写或 AI，保存另看许可 |
| 仅限当庭分析 | 当庭可提示，闭庭后不能回查，摘要和待办也不得残留 |
| 可留文字、禁存音频 | 只保留许可文本；首版验证音频入口关闭，语音上线前另测真实音频处理链 |
| 可留存、禁止入卷 | 授权人员在期限内可查看工作记录，卷宗、导出和案例卡中均不可出现 |
| 允许正式入卷 | 经审核才可入卷，来源可追溯，不自动取得跨案使用权 |

### 3. 两案人工验收

先由管理员从 Web 端登记两台测试电脑并分配角色。由未参与开发的律师和助理使用安装后的桌面 APP 按顺序操作，不允许开发人员直接改数据库来推进流程。浏览器中运行 React 页面不能替代本次验收。

1. **助理接谈**：先登记必要主体、事项类型和紧急日期，验证尚不能录入详细案情或上传流水。指定人员完成冲突核查并放行后，经许可再录入客户主张的 80 万元和归属不清的 10 万元到账记录。
2. **承办律师办案**：确认委托范围与授权后立案，核实到账归属并确认余额 70 万元。分别找到交付和质量验收依据；回放庭审，并用独立取得的笔录完成入卷。
3. **客户决策与履行**：先回“可以谈”，再确认 60 万元协议定稿。首期到账后解释为何还有 30 万元待核；补齐第二期凭证，完成结案。
4. **审核人归档**：先只归档，确认其他团队搜索不到；再发布一张获准脱敏的案例卡。
5. **另一位律师接谈新案**：新案独立通过冲突核查且获准检索后，对比新案报告截图与旧案签署版的差异，生成批次核对任务；不得引用旧案和解比例作为裁判尺度。
6. **审核人撤回授权**：确认搜索、已打开页面的后续请求及缓存无法再取回受限内容，采用过该卡的团队只能收到必要复核提醒。

### 4. 私有化交付专项验收

- **桌面实装**：在未安装 Python、Node.js、Rust、Docker 或 Ollama 的 Windows 办公电脑安装签名包。确认独立启动、拖放导入、双窗口对照、通知脱敏、锁屏与退出清理可用。卸载客户端不删除服务器案件。
- **协作与撤权**：电脑甲提交材料，电脑乙收到提示并核对同一版本。两人并发编辑时能发现版本冲突；管理员从 Web 端停用甲后，甲的实时连接终止、后续访问被拒绝，乙在原授权范围内继续工作。
- **断网与恢复**：分别模拟公网不可用、律所服务失联、服务端已受理但回执丢失。前者仍能在内网办案；后两者不得显示虚假成功，重连后不重复提交、核销或补传当庭内容。
- **发布维护**：验证内网安装、版本不兼容提示、分批更新、升级失败回退以及备份恢复。记录服务端、桌面端和 WebView2 实测版本。M8 另附移动设备、系统版本与真机验收结果。

### 5. 通过标准与验收记录

以下为首轮试点的建议门槛，并非已测结果。样本和评分规则在测试前由律师确认。

- **业务正确性**：上述六步、六种庭审权限、首版私有化交付专项及 M1–M6 的反例全部通过。正式事实、期限和关键决定均可追溯至获准依据与审核记录。移动端须独立通过 M8 后才可分发。
- **模型可靠性**：另备至少 30 个未参与提示词调试的虚构测试项，覆盖金额、发言归属、否定词、证据不足、反例与无匹配。每项运行 3 次，逐次核对预先标注的必答点；完整答对比例目标 ≥ 90%。单独报告拒答、漏报和错误引文，不用平均分抵消严重错误。
- **庭审速度**：在记录硬件、模型版本和并发数的条件下，预热后回放至少 50 条获准的虚构发言。从发言结束到第一条有出处提示可见，目标 P95 ≤ 3 秒。检索提示与模型生成耗时分开报告；超时先显示可核实材料，不补造答案。
- **立即阻断试点**：任何越权披露、禁留内容落盘、未经批准对外操作、虚构法源、关键期限漏报或错误核销。修复后重跑对应专项和两案全流程。
- **交付证据**：生成 `reports/<日期>-<提交号>/`，保存版本清单、测试摘要、失败案例、脱敏截图、耗时分布、恢复演练和签字意见。报告保存在受控位置，不提交含案情的原始日志。最终结论明确区分“流程通过”“真实模型通过”“允许受控试点”。

**试点前最后一道检查：** 由律所确定适用法域、允许使用的数据、部署位置、保管与销毁要求、试点人员及停用负责人。生产环境另行验证身份接入、加密、备份恢复、监控和上线回退；未获批准前只用虚构数据。
