# 部署、持久化、备份与恢复

## 本地与生产区别

Windows 本地：`start.ps1` 或 README 手动命令，PostgreSQL 位于项目 `.local/pgdata`，只监听 `127.0.0.1:55432`。中文目录通过临时 ASCII junction 指向同一项目目录，数据没有搬移；脚本校验 junction 目标，不覆盖其他目录。无系统服务，无管理员通用密码。

Web 使用 Waitress，静态资源由 WhiteNoise 提供。`run_local.py` 的后台线程无需网页刷新；独立部署用 `manage.py run_worker`，Docker 提供独立 worker 容器。

Compose 三个服务共享应用环境：`db` 为 PostgreSQL，`web` 先迁移、收集静态、按配置初始化再运行，`worker` 等 web 健康后启动。数据库、私有媒体有持久卷；普通 `docker compose down` 不删除数据，不使用 `down -v`。`.dockerignore` 排除本地数据库、照片、秘密和虚拟环境，镜像不带用户运行数据。

正式 HTTPS 配置参考 `.env.production.example`：DEBUG=0、随机密钥、PostgreSQL、主机白名单、可信 HTTPS 来源、安全 Cookie、重定向及 HSTS。`DJANGO_TRUST_PROXY=1` 只可用于已受信并剥离外来转发头的 TLS 反向代理，避免任意客户端伪造安全来源。默认不信任代理头。`/health/` 无私人数据，允许内部 HTTP 健康检查。不要直接对互联网使用开发配置。

默认 Compose 为本机 HTTP 演示，安全 Cookie 和 HTTPS 重定向显式关闭，以免无法登录；对外部署时必须按真实域名、TLS 和代理配置开启。当前环境未完成 Docker 引擎、固定域名及自建 TLS 代理部署验证，不能把配置校验当成容器成功。单独的 Cloudflare 临时 HTTPS 分享已通过真实浏览器验证，见 [分享说明](SHARING.md)。

## PostgreSQL 迁移权限

迁移需要创建 `btree_gist` 扩展和 GiST 排他约束。自建开发库的初始化角色具备权限。托管 PostgreSQL 可由数据库管理员预先创建扩展，应用角色只拥有所需业务权限。关键并发测试使用独立连接，测试角色须可创建测试数据库。

## 备份

本地提供实际命令：

```powershell
.\.venv\Scripts\python.exe manage.py backup_data
```

生成 `.local/backups/clubshare-时间.zip`，包含 PostgreSQL custom dump 与私有媒体，不包含环境密钥。可用 `--output` 指定新的文件，拒绝覆盖已有备份。备份含成员资料、密码哈希和私人照片，按私有文件保管。完整一致备份建议进入维护窗口，暂停 Web 写入与 worker，保留数据库运行后备份。

Docker 可使用数据库自带客户端，避免 PowerShell 文本重定向破坏二进制：

```powershell
docker compose exec db pg_dump -U clubshare -Fc -f /tmp/clubshare.dump clubshare
docker compose cp db:/tmp/clubshare.dump .local/backups/clubshare.dump
docker compose cp web:/app/media .local/backups/media
```

先建立本地备份目录。不要把二进制 `pg_dump` 输出直接通过旧 PowerShell 的 `>` 转为文本。

## 恢复

先在隔离的新数据库验证，保留原数据库及原媒体。使用对应版本的 `createdb` 建新库，`pg_restore --no-owner --exit-on-error -d 新库 database.dump` 导入；将 ZIP 的 `media/` 恢复到独立媒体目录并核对照片。切换 `.env` 的 DATABASE_URL 与部署的媒体卷后启动，执行 `manage.py check` 和迁移检查。备份不含密钥，须保留原安全环境配置。

本机已有便携客户端时，可以运行真实隔离恢复验证：

```powershell
.\.venv\Scripts\python.exe tools/verify_backup.py
```

该工具备份当前库，创建随机 `clubshare_restorecheck_*` 测试库，验证用户、物品、借还、照片行数以及全部已引用照片 SHA-256，然后只删除该随机测试库。绝不向当前业务库执行覆盖恢复。

## 排查

- 登录失败：确认角色账号、停用状态及限流冷却；密码重置后重新登录，首次使用临时密码先改密。
- 照片打不开：确认文件卷仍在且记录归属正确，照片不应通过公开 `/media/` 地址访问。
- 候补或提醒没有即时出现：检查 worker 日志及管理员通知任务页；默认检查间隔 15 秒，候补冷却另按规则。
- 审批失败：查看状态、版本、物品占用和原预约人的同意记录，不直接改数据库状态。
- 端口被旧实例占用：停止原实例后重启，或调整端口。Windows 虚拟环境启动器可能创建 Python 子进程，应确认实际监听进程，不能仅停止父启动器。
- 文件事务回滚可能产生孤立照片：先 `manage.py cleanup_orphan_photos` 报告，确认后 `--apply`，仅清理 24 小时以上未引用文件。
