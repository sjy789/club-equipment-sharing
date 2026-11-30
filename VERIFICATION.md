# 社团共享物品系统 · 实际验证记录

验证日期：2026-11-30，Asia/Shanghai。当前运行于 Windows、Python 3.13.7、Django 5.2.19、PostgreSQL 17.12，Web 为 Waitress，后台为独立 worker。

## 自动化与配置检查

| 实际执行 | 结果 |
| --- | --- |
| `manage.py test accounts club --noinput` | **63 项通过**，在真实 PostgreSQL 测试库上执行 |
| `manage.py check` | 无问题 |
| `manage.py makemigrations --check --dry-run` | 无遗漏迁移 |
| `pip check` | 无依赖冲突 |
| `tools/check_production.py` | 真实生产配置 `check --deploy --fail-level WARNING` 无问题 |
| `docker compose config --quiet` | 配置解析与插值通过；Docker 用户配置文件读权限警告不影响此项结果 |

自动化覆盖认证、限流、停用、会话、临时密码、越权、CSRF、转义、跨日、相邻与重叠、等价需求去重、连续窗口、硬条件替代、不同实物匹配、分类公平、特殊顺序审计、批次快照、版本、调整成功和失败、故障整组释放、失效不恢复、领还重试、部分归还、历史清单、缺件、逾期不自动归还、照片真实性和体积、隐私、统计、通知回滚与旧提醒失效。

真实并发使用 ThreadPoolExecutor、Barrier 和独立 PostgreSQL 连接：同设备同时间并行批准最多一个成功；数据库自身拒绝重叠但接受相邻；两个 worker 不重复创建同一通知。线程连接在结束时关闭，测试库正常销毁。

## 真实浏览器

本机 Microsoft Edge 无头模式，未使用假接口或浏览器存储代替业务。

- `tools/browser_check.py`：**22 项通过**。实际检查失败登录、WELCOME 部分填蓝、0—100% 单调计数、真实网格退场、工作台恢复交互、刷新不重播、退出、手机导航、减少动态效果及无 JavaScript 表单登录。
- `tools/club_browser_check.py`：**34 项通过**。真实成员和管理员登录；26 小时跨日双物品申请；整组批准与领用；multipart 照片上传与私有访问；逐件归还、缺件异常及维修恢复；多需求、多窗口推荐；调整前保留旧占用、批准后整体替换；确认故障释放整组；成员确认替代物品后复核；系统恢复保留排队时间；取消后由独立后台 worker 向候补成员发送真实通知。
- 遍历全部主要管理页面，检查 1440×1000 桌面及 390×844 手机布局；工作台、物品、弹性申请和统计无页面水平溢出。表格在容器内横向滚动。
- 两套浏览器最终结果均无 JavaScript 异常、无意外 HTTP 500。登录套件无意外失败响应和控制台错误。

截图及机器可读结果在忽略提交的 `artifacts/browser-results.json`、`artifacts/club-browser-results.json` 和相关 PNG。验收使用有前缀的独立随机账号与临时记录，结束清理，不修改原演示密码。全流程为适应执行时刻暂设全天办理，结束恢复原规则。

## 持久化和恢复

- `tools/verify_durability.py --snapshot` 在重启前记录核心数量及所有已引用照片 SHA-256；实际重启 Web、worker 后再执行验证，**全部不变**。完整浏览器验收清理后再验证仍一致。
- `tools/verify_backup.py` 实际执行 pg_dump、打包媒体、恢复至随机独立 `clubshare_restorecheck_*` 库，**用户、物品、借还、照片数量一致，全部引用照片哈希一致**。只删除隔离验证库，未覆盖业务数据库。
- `seed_club` 重复执行后仍为 **20 件物品、8 张演示申请**，保留现有账号和记录。

## 尚未验证的部署边界

Docker 引擎当前无法连接，因此**未执行镜像构建、容器启动或容器重启验收**；配置校验不能代替实际运行。固定域名、自建 TLS 证书和反向代理未部署验证。本机入口为 <http://127.0.0.1:8000/>；经用户明确授权建立的 Cloudflare 临时 HTTPS 分享另见下节。

本系统按单社团设计，关键写入采用社团级行锁，未做大规模压力测试。有限推荐不声称全局最优。短信、微信、付费邮件不属于站内通知实现范围。

## 临时 HTTPS 分享（2026-11-30）

用户明确同意共享现有系统后，实际启动官方 cloudflared 2026.11.2（下载与官方 SHA-256 摘要一致），独立入口启用生产设置、精确主机和 CSRF 来源、安全 Cookie。业务数据库及私有照片仍位于原本机目录。

`tools/check_share.py` 已通过真实 HTTPS 链接完成 **9 项浏览器检查**：登录页 200、密码与 CSRF 登录成功、Session/CSRF Cookie Secure+HttpOnly、物品读取、匿名预约与照片保护、退出、无 JavaScript 异常。指标显示 `cloudflared_tunnel_ha_connections 1`、`cloudflared_tunnel_request_errors 0`。

截图与结果保存在 `artifacts/share-*.png`、`artifacts/share-results.json`。Web 搜索工具无法读取此临时域名，因此外网验证采用实际本机 Edge 经 HTTPS Cloudflare 地址完成；尚未代替组员在其各自网络上的连通性确认。

## 组员独立运行源码包（2026-11-30）

提供 `deliverables/clubshare-source.zip`，采用源码白名单打包，并校验压缩包 CRC、逐文件 SHA-256 和运行数据排除规则。包内不含原电脑 `.env`、`.local`、虚拟环境、数据库、照片和日志。新增 `start.cmd` 与 `docs/TEAM_START.md`。

`tools/verify_team_package.py` 已在干净解压目录完成 **6 项检查**：源码及无秘密检查、新私有配置、独立 PostgreSQL 集群与避让既有端口、迁移和演示初始化、随机新账号真实登录与工作台/物品库渲染、重复初始化保留账号及数据。复用当前电脑已安装的 Python 依赖与已校验的 PostgreSQL 程序缓存，不声称已在组员的不同电脑上完成联网安装。

临时测试数据库及目录已清理；原业务数据、运行中的本机网站及先前授权的公网分享不受影响。结果见 `artifacts/team-package-results.json`。多项目目录使用独立 ASCII 路径别名，数据库端口在默认被占用时自动选择并保存。
