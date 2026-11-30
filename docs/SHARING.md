# 让不同地点的组员访问

当前提供 Cloudflare 临时 HTTPS 分享。网站、PostgreSQL 和照片仍在你的电脑中，分享入口继续要求账号密码；组员看到的是同一套现有数据。开启前应确认你同意为这些数据提供公网登录入口。

## 开启

先启动本地网站，再在项目目录另开 PowerShell：

```powershell
.\start-share.ps1
```

若 PowerShell 执行策略限制脚本，可直接执行：

```powershell
.\.venv\Scripts\python.exe -u tools\share_site.py
```

首次需要联网下载 Cloudflare 官方客户端，按官方 release 提供的 SHA-256 验证，保存到忽略提交的 `.local/cloudflared.exe`；不安装系统服务。终端显示 `Sharing address: https://……trycloudflare.com` 后，把完整链接发给组员，并分别提供成员账号。

临时网址每次新建可能变化；已经有分享会话时重复运行只显示原地址。当前地址与状态位于 `.local/share/session.json`。电脑需要保持开机、联网且不休眠，网站、后台任务和分享进程需要持续运行。关闭浏览器标签页不等于关闭后台分享。

## 关闭

在运行分享的终端按 Ctrl+C，或在项目目录运行：

```powershell
.\stop-share.ps1
```

关闭脚本只停止经进程 ID 与当前项目路径核对的分享控制器、Cloudflare 连接；原本的本机网站及后台业务任务保留。分享控制器内的独立本地入口随控制器关闭，不留下另一个 Web 子进程。

## 保护与边界

- 独立分享入口只监听回环地址，不开放数据库、照片目录或入站路由器端口。
- 分享进程使用 DEBUG=0，允许主机仅包含本机及本次确切的临时域名；CSRF 信任源为该 HTTPS 地址。
- Cookie 启用 Secure、HttpOnly；只有来自回环连接的 HTTPS 转发头受信任，仍执行既有身份、权限、限流与照片归属校验。
- 官方客户端使用显式 HTTP/2 出站连接，指标只监听回环地址；不关闭 TLS 校验。日志在 `.local/share/`，不输出密码和完整会话值。
- 临时链接是测试用途，不保证持续可用。各组员所在网络对该域名的连通性仍需实际打开确认。固定域名和独立于你电脑的持续运行应另行部署。

## 实际检查

```powershell
.\.venv\Scripts\python.exe tools\check_share.py
```

脚本通过当前真实 HTTPS 链接创建并清理临时验收成员，验证页面、密码登录与 CSRF、Cookie 属性、物品读取、匿名预约和照片访问拒绝，以及退出。不会打印测试密码或 Cookie 值。结果保存 `artifacts/share-results.json`。

2026-11-30 已实际通过 9 项 HTTPS 浏览器检查，Cloudflare 指标显示有效连接，源站代理错误数为零。原有本机网站仍可从 `http://127.0.0.1:8000/` 访问。

参考：[Cloudflare Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)。
