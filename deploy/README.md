# 律所私有部署、安装与恢复

本文交付安装、升级、回退和备份恢复步骤。开发服务器、演示账号和本地调试配置不得直接用于正式部署。未签名安装包只用于开发测试。

## 1. 所内服务器

试点基线是 Ubuntu Server 24.04 LTS x64。先确认存储、备份位置、所内域名、受信任证书、网络接入和推理节点。开发机配置不作为容量承诺。

正式环境要求：

- `APP_ENV=production`
- `DJANGO_DEBUG=0`
- `MODEL_BACKEND` 只能是 `off` 或 `ollama`
- 关闭 `seed_demo` 和演示口令
- 客户端只连接受信任的 HTTPS/WSS 地址

复制 `deploy/env.prod.example` 为 `deploy/.env.prod`，在服务器本机填写密钥和数据库口令。不要把真实值写入仓库、日志或验收报告。

将证书放到 `deploy/certs/tls.crt` 和 `deploy/certs/tls.key`。证书不入库。

默认仅监听回环地址 127.0.0.1 的 8443 端口。需要跨机联调时显式指定受控网卡地址、域名、证书和对应的受信任来源。默认关闭模型，启用前单独核对推理地址。数据库与模型无需发布端口。

### 联网构建与离线交付

在联网的 Linux x64 容器构建环境核对 `deploy/images.txt`。先按清单获取数据库、网关、Python 基础镜像。应用构建阶段需下载依赖，交付机使用成品镜像。以下命令从仓库根目录运行，打包工具需要 Python 3.11 及以上版本。

```sh
docker build -f deploy/Dockerfile -t law-firm-agent-app:0.1.0-m7a.1 .
python3 deploy/offline.py pack backups/m7a-release
```

保存输出的清单 SHA256，独立交给接收方核对。仅传递新生成的交付目录，里面含三个运行镜像、校验清单及部署文件。签名、证书和配置密钥通过受控渠道单独交付。接收方使用可信的校验脚本，从交付目录执行以下命令。将摘要占位符换成本次实际值。

```sh
python3 deploy/offline.py load . --sha256 '<清单 SHA256>'
```

脚本先校验交付文件，再导入镜像并逐个核对镜像 ID。离线版 Compose 使用与镜像 ID 对应的本地标签，禁止现场构建或拉取。交付包不包含密钥。完成导入后按第 1 节配置环境和证书。

### 首次启动

从交付根目录执行。以下示例使用 Bash，Windows PowerShell 可用 `./deploy/migrate.ps1` 代替前两条 Docker 命令，脚本只启动数据库并运行一次性迁移。请先保证 Docker 服务健康并准备好镜像。

```sh
firm() { docker compose --env-file deploy/.env.prod -f deploy/compose.prod.yaml -p law-firm "$@"; }
firm up --pull never --no-build -d --wait db
firm run --pull never --rm --no-deps app python manage.py migrate --noinput
firm run --pull never --rm --no-deps app python manage.py init_firm --name '示例律所' --slug example --admin first-admin
firm up --pull never --no-build -d --wait
```

将示例名称和账号换成实际值，交互输入两次管理员密码。初始化仅允许空库，不重置既有账号。首个管理员具备律所管理角色，不授予超级用户权限。登录 `https://<所内域名>:8443/manage/`，先创建团队，再登记成员、分配角色、加入团队、登记设备，核对模型和留存策略。检查 `/health/` 返回数据库正常，管理端和静态资源可用。应用就绪后才启动网关及任务进程。

首版小规模试点使用单个 ASGI 进程承载实时会话。内存通信不能跨进程广播。

## 2. 桌面安装包

在 Windows 构建机执行：

```powershell
$env:CI='false'
Push-Location desktop
npm.cmd ci
npm.cmd run tauri:release -- --bundles nsis
Pop-Location
```

正式包只接受 HTTPS 服务地址。办公电脑需要 Windows、WebView2 和受信任的所内连接配置，不需要 Python、Node.js、Rust、Docker 或 Ollama。标准包在缺少运行时的电脑上可能需要联网。隔离网络可另行准备微软签名的 WebView2 独立安装程序，或在能访问微软分发服务的构建机上从 `desktop` 执行 `npm.cmd run tauri:offline -- --bundles nsis`，同时加载发布配置和 `tauri.offline.json`。下载运行时失败时，不得将标准包当作离线包交付。须在断公网的干净系统实测所选方案，并验证 HTTPS 和 WSS 在无证书例外时均可用。

签署应用与安装程序，记录版本、哈希和兼容的服务端范围，经律所内部渠道分发。管理员分批推送签名安装包，不从公网自动更新。

卸载客户端不删除服务器案件。

## 3. 升级与回退

1. 先备份数据库和私有文件。
2. 再升级仍兼容旧客户端的服务端。
3. 确认试点设备正常后扩大范围。
4. 客户端低于最低版本时提示升级并阻止写入。
5. 保留上一版安装包、服务镜像、交付目录和配置。暂停写入，使用新版本的交付目录和相同项目名执行迁移与启动。结构兼容时切回上一版交付目录，重新执行启动命令，核对服务状态、版本、管理员和任务进程。
6. 迁移不可逆时，通过已验证的备份恢复流程回退。

当前服务版本、最低客户端版本和 API 版本见 `deploy/compatibility.md`。本轮仅桌面应用升至 `0.1.1`。在同一测试用户下按 `0.1.0 → 0.1.1 → 0.1.0 → 0.1.1` 顺序安装，逐次核对实际运行版本、设备标识、登录、案件可见范围和锁屏。遇到提交后回执丢失时先刷新核对记录，确认未提交后再重试。

## 4. 备份与恢复

使用上面的 firm 命令。数据库导出和业务清单使用同一 PostgreSQL 快照，只复制清单引用的不可变材料，逐份校验摘要。备份完成才更新管理端状态。保留独立存储的备份副本，并记录备份目录名。

```sh
firm exec -T app python manage.py backup_firm
```

恢复使用新的 Compose 项目、空数据库和空材料卷。复制配置为 `deploy/.env.restore`，选择唯一的库名（以 `_restore` 结尾），调整数据库账号、口令和监听端口，不共享原数据库及材料卷。以下示例使用单独项目只读挂载原备份卷，须按实际项目名核对卷名。不要提前运行迁移或启动应用。仅恢复来自可信环境的已核对备份。

```sh
restore() { LAW_ENV_FILE=.env.restore docker compose --env-file deploy/.env.restore -f deploy/compose.prod.yaml -p law-recovery "$@"; }
restore up --pull never --no-build -d --wait db
restore run --pull never --rm --no-deps -v law-firm_law_prod_backups:/source:ro app python manage.py restore_firm "/source/<备份目录名>"
restore up --pull never --no-build -d --wait
```

将最后的路径替换为实际目录。恢复工具需要建库及重命名数据库的权限。先核对清单、数据库文件和材料摘要，再在临时库中恢复并比较业务记录。切换失败时回滚数据库名称并复原材料目录。进程被强制中止或设备掉电时保留原项目，重新在另一套空卷演练。成功后人工核对并安排受控切换，保留旧项目直至交接完成。旧版不含角色、团队及审核清单的备份须先在匹配版本演练，不可直接用于本流程。

恢复后核对：

- 材料摘要和版本
- 案件授权是否仍有效或已撤销
- 审计条数
- 已撤回案例卡仍为撤回
- 已核销义务没有重复核销

模型停用后改用人工办理。解析任务中断后，超过租约的任务重新排队，不重复建档。

## 5. 本机可完成与须另行验收

本仓库可以在开发机完成部署样例、备份恢复演练、管理端状态页和安装包构建。下列项目须另行提供环境后验收，不能用同一台机器上的两个会话代替：

- 两台 Windows 办公电脑联调
- 无开发工具的干净 Windows 安装
- 正式代码签名
- Ubuntu 所内服务器实装
- 承办律师与权限审核人签字
