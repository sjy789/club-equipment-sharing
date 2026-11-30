# CLUBSHARE · 社团共享物品预约与借还管理系统

面向单个高校社团，角色为社团成员和管理员。覆盖物品档案、普通与弹性预约、跨日组合、公平审批、逐件归还、异常恢复、候补通知、清单照片、审计和统计。保留 WELCOME 自下填蓝、0—100% 和网格展开登录效果。

## 获取代码并启动

Windows 64 位电脑先安装 Python 3.13（加入 PATH）和 Git，然后在 PowerShell 中执行：

```powershell
git clone https://github.com/sjy789/club-equipment-sharing.git
cd club-equipment-sharing
.\start.cmd
```

启动后访问 <http://127.0.0.1:8000/>。首次启动需要联网，脚本自动安装依赖并准备 PostgreSQL 17.12；不需要 Node.js。首次创建的 `student`、`manager`、`member2`、`member3`、`member4` 账号使用终端显示的随机密码，请保存。

每台电脑使用独立数据库和账号；从 GitHub 获取代码不会同步其他人的借还记录。数据保存在 `.local/pgdata`，私有照片在 `media/`，均不提交到仓库。已初始化的电脑重复启动会保留现有账号和数据。详细步骤、更新方式和问题处理见 [给组员的启动说明](docs/TEAM_START.md)。

## Windows 启动

需要 Python 3.13，首次安装联网：

```powershell
.\start.ps1
```

脚本按需要建立虚拟环境、安装锁定依赖、生成私有配置、准备项目内 PostgreSQL、迁移、非破坏性初始化、收集静态文件，启动网站和本地后台调度线程。Ctrl+C 停止网站；不会安装 Windows 数据库服务。

若脚本执行受限，可按手动步骤启动：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe tools\init_env.py
# 已自行准备 PostgreSQL 时填写 .env 的 DATABASE_URL，跳过下面两步。
.\.venv\Scripts\python.exe tools\prepare_postgres.py
.\.venv\Scripts\python.exe tools\start_postgres.py
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py seed_club
.\.venv\Scripts\python.exe manage.py collectstatic --noinput
.\.venv\Scripts\python.exe tools\run_local.py
```

新安装的随机演示密码仅在账号初次创建时输出；重复初始化不重置。忘记密码可运行 `manage.py changepassword student`。字体本地托管并附 OFL 许可证，运行时无需外部字体服务。

## Docker Compose

需要让不同地点的组员访问本机系统时，参阅 [临时 HTTPS 分享说明](docs/SHARING.md)。先运行本地网站，再运行 `start-share.ps1` 获取实际链接；`stop-share.ps1` 关闭分享。

```powershell
python tools\init_env.py
docker compose config --quiet
docker compose up --build -d
docker compose logs web
```

默认本机 8000 端口，可在 `.env` 设 `CLUB_PORT=8001` 避免冲突。`web`、`worker`、`db` 三个服务；数据库和照片各有持久卷。`SEED_DEMO=1` 才初始化演示数据，正式部署设为 0。

安全初始化业务管理员：

```powershell
docker compose exec web python manage.py create_manager admin --name 社团管理员
```

交互输入至少 12 位密码，自动化可通过 `CLUB_ADMIN_PASSWORD` 环境变量传入，避免命令行明文。普通界面只管理成员，不提升角色。

## 使用与后台任务

成员可查询物品与匿名时间表、提交普通或弹性组合、确认候补及恢复方案、查看清单照片和本人统计。管理员维护物品、类别、规格、替代关系和附件，按公平规则审批，整组领用、逐件归还，并管理异常、成员、审计及规则。

默认 30 分钟粒度，跨日借用最长 14 天，提前 60 天，每单最多 5 件。办理时间默认 08:00—22:00，允许提前 30 分钟领用。简化审批仍经过统一状态、冲突、完整组合和公平校验；完整检查物品借出、归还各需至少一张照片。规则可在管理员界面调整。

```powershell
.\.venv\Scripts\python.exe manage.py run_worker
.\.venv\Scripts\python.exe manage.py process_jobs
```

持续任务默认每 15 秒执行，一次性命令便于演示。Compose 独立运行 worker；`run_local.py` 自带本地调度线程。任务持久化、去重、失败记录及重试，通知在事务提交后投递，不依赖刷新。

## 验证

```powershell
.\.venv\Scripts\python.exe manage.py test accounts club --noinput
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe tools\browser_check.py
.\.venv\Scripts\python.exe tools\club_browser_check.py
```

浏览器脚本使用本机 Microsoft Edge，独立随机账号，临时业务结束后清理。完整流程验收会短暂设置全天办理并在结束时恢复。截图和 JSON 结果在忽略提交的 `artifacts/`。

演示包含 4 名成员、1 名管理员、5 类与 20 件独立物品，以及竞争、跨日组合、使用中、已完成、候补、逾期、异常待调整、清单与标注的演示照片。日期相对首次运行生成；重复执行保留历史，不每日强行改成未来。

## 文档

- [架构、状态、实体与分工](docs/ARCHITECTURE.md)
- [算法和统计口径](docs/ALGORITHMS.md)
- [权限矩阵与安全](docs/SECURITY.md)
- [部署、备份与恢复](docs/DEPLOYMENT.md)
- [17 项功能与验证入口](docs/FEATURES.md)
- [实际验证结果](VERIFICATION.md)

`.env`、`.local`、数据库、照片和备份均不进入源码仓库。仅界面试验可显式用 `CLUB_ALLOW_SQLITE_DEV=1`，最终业务及并发验收要求 PostgreSQL。
