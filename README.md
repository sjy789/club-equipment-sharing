# CLUBSHARE · 社团共享物品预约与借还管理系统

面向单个高校社团，支持社团物品和成员自愿出借的个人物品。覆盖物品档案、普通与弹性预约、跨日组合、公平审批、逐件归还、异常恢复、候补通知、清单照片、审计和统计。

## 首次注册与审核

1. 管理员登录「成员管理 → 邀请码管理」，选择招新码或个人专属码。生成时请及时复制，列表中只保留用途、有效期和名额等信息。
2. 新成员在登录页点「立即注册」，填写姓名、学号、账号、邀请码和至少 12 位密码，阅读并同意借用规则。校园邮箱选填，仅作联系使用，当前没有接入学校统一认证或邮箱验证。
3. 注册后用学号或登录账号加密码登录。招新码默认 7 天内可供 100 人注册，可修改有效期和名额。管理员在「注册审核」核对名册，通过后成员刷新进度页即可进入工作台。驳回时需说明原因，申请人修改后可以重新提交，无需再用邀请码。
4. 给已经核实身份的成员可单独签发个人专属码，绑定姓名和学号。信息匹配且邀请码仍有效时自动通过，仅限一次。请私下发送，勿在群里公开。换发会使旧码失效，保留剩余名额并重新计时 7 天。
5. 老账号继续用原账号和密码登录。管理员可在成员列表为旧账号补录学号，也能手动创建成员、重置密码或停用账号。停用和恢复均不改变注册审核结论。

## 个人物品共享

1. 登录后从「我的共享 → 发布个人物品」录入名称、类别、交接地点和 1 至 10 组共享时段。每组可按周重复 1 至 26 次。例如周末可分别填周六和周日两组。可设置成色、参考价值、注意事项、最长借用小时数、最低信用分、封面和最多 5 张细节图。每次发布一件实物，系统自动编号。
2. 其他成员在「共享物品库」按归属选择「个人共享」，查看物主和共享时段，点击「按此时段预约」后可缩短借用时间。也可通过弹性推荐或候补寻找机会。
3. 物主在「我的共享 → 待我审批」里决定是否同意，在「待我验收」逐件核实归还。暂停共享会停止新预约，已有订单仍可交接。全部时段结束后可沿用原星期和时间，预览首段并重新发布。
4. 点「收藏物品」后，从「共享物品库 → 物品归属 → 已收藏」找回。暂停后不在其他成员的收藏列表中展示，恢复后重新可见。

每单限一个出借方。社团物品、不同物主的物品请分别下单。成员无法预约自己的物品。个人物品只由物主审批，借还办理时间和预约时长仍遵循社团规则。现有社团物品归属保持不变。更新后运行 `start.cmd` 会自动迁移数据库并收集静态资源。

## 社团物品预约与线下借还

1. 在「共享物品库」按日期查找物品。绿色表示没有预约，橙色表示部分时段已占用，红色表示当天已约满或逾期未还。卡片列出具体时段，点击「详情与时间表」可看七天的安排。
2. 点击「预约」，按 15 分钟一档选择开始和归还时间，填写用途并提交。选多件时只显示共同可用的时段。申请提交后立即保留时段，驳回或取消后释放。候补不占用时段。
3. 管理员从「审批与预约」审核。学生按约定时间线下领取后，管理员打开「待借出」中的预约，点「确认借出」。借用人收到物品名称和归还期限。管理员自己借用时，由另一位管理员审核并办理交接。
4. 学生线下归还后，管理员在「借还管理」或预约详情逐件点「确认归还」。系统释放对应物品，通知学生是否按时和当前信用分。还未归还的逾期物品会收到催还提醒。
5. 个人共享物品仍由物主办理交付，借用人确认收货并逐件申请归还，由物主验收。升级前已提交的归还申请仍以申请时间计分。

## 交接异常

- 联系不上物主时，借用人可在「预约详情 → 联系不上物主？申请管理员协助」填写情况。管理员从「借还管理 → 交接协助」核实后接手。请逐件申请归还，管理员实际拿到物品后才能验收。管理员的临时查看权限在订单结束时收回。
- 约定归还时间已过但借用人尚未确认收货时，双方收到「交接超时」提醒。先核实物品去向，系统保留实物占用，不自动扣分。整组未交付时，借用人反馈未收货后，由出借方或接手人核实并撤销交接。
- 「成员管理」列出账号未结订单数。停用将取消未交付的预约，已交付的个人出借订单交给管理员代收。借入物品尚未交接或归还时，需先完成处理。恢复账号后不会自动重建已取消的预约。
- 管理员在「信用分 → 管理员登记」核实丢失。多件订单按借出时的编号填写丢失物品，多个编号用逗号分隔。确认后，所选物品结束借用并停止催还，其他物品仍需归还。找回后由物主或社团物品管理员在「异常与维修」检查并恢复。

升级时数据库迁移会修正候补确认后仍未进入待审的订单、领用后残留的改期申请及不一致的生效方案摘要，处理结果写入时间线。历史个人订单若物主已停用且无人代收，可在「交接协助」接手。历史扣分记录无法指明丢失的是哪件实物，需核实后再登记结案，同单不重复扣异常分。

## 信用分

初始 100 分，取值 0 至 100。最后一件归还后整单计分。社团物品以管理员确认归还的时间为准，请在交接时及时登记。个人共享物品按验收通过的申请时间计算。按时归还默认加 1 分，存在已确认异常时暂不奖励。逾期不超过 24 小时扣 5 分，超过 24 小时扣 10 分。旧订单和演示订单不计分。

管理员核实后可在「信用分」输入成员、预约编号和依据，登记无故爽约、损坏或丢失，默认分别扣 3、15、30 分。损坏和丢失同单只扣一次异常分，含丢失的订单不再另计按时奖励或逾期扣分。仅报告异常不会自动扣分。计分值可在「业务规则」调整。成员可对每笔扣分申诉一次，管理员可恢复实际扣分或说明维持理由，也可填写依据人工调整其他成员的分数。

90 分及以上按社团规则借用，75 至 89 分每单最多 3 件，60 至 74 分每单最多 1 件且须人工审批，低于 60 分暂停新预约。个人物品还需满足物主门槛。申请和审批均核对规则，已获批的订单保留原约定。信用分与按周、按类别累计的公平分配指标分别计算。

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

成员可查询物品与匿名时间表、提交普通或弹性组合、确认候补及恢复方案、查看清单照片和本人统计。管理员维护社团物品、类别、规格、替代关系和附件，对社团物品按公平规则审批、整组领用和逐件归还，并管理异常、成员、审计及规则。

以 15 分钟为一档，默认跨日借用最长 14 天，提前 60 天，每单最多 5 件，允许提前 30 分钟领用。社团物品线下借还由管理员直接登记。个人共享物品默认 08:00—22:00 办理，选择完整检查时借出、归还各需至少一张照片。

```powershell
.\.venv\Scripts\python.exe manage.py run_worker
.\.venv\Scripts\python.exe manage.py process_jobs
```

持续任务默认每 15 秒执行，一次性命令便于演示。Compose 独立运行 worker；`run_local.py` 自带本地调度线程。任务持久化、去重、失败记录及重试，通知在事务提交后投递，不依赖刷新。

## 验证

先安装包含 Playwright 的开发依赖。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe manage.py test accounts club --noinput
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe manage.py test tools.sharing_browser_check --noinput
.\.venv\Scripts\python.exe manage.py test tools.registration_browser_check --noinput
.\.venv\Scripts\python.exe tools\browser_check.py
.\.venv\Scripts\python.exe tools\club_browser_check.py
```

浏览器脚本使用本机 Microsoft Edge，独立随机账号，临时业务结束后清理。截图和 JSON 结果在忽略提交的 `artifacts/`。

演示包含 4 名成员、1 名管理员、5 类与 20 件独立物品，以及相邻时段、跨日组合、使用中、已完成、候补、逾期、异常待调整、清单与标注的演示照片。日期相对首次运行生成；重复执行保留历史，不每日强行改成未来。

## 文档

- [架构、状态、实体与分工](docs/ARCHITECTURE.md)
- [算法和统计口径](docs/ALGORITHMS.md)
- [权限矩阵与安全](docs/SECURITY.md)
- [部署、备份与恢复](docs/DEPLOYMENT.md)
- [功能与验证入口](docs/FEATURES.md)
- [实际验证结果](VERIFICATION.md)

`.env`、`.local`、数据库、照片和备份均不进入源码仓库。仅界面试验可显式用 `CLUB_ALLOW_SQLITE_DEV=1`，最终业务及并发验收要求 PostgreSQL。
