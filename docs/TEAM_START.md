# 给组员的启动说明

仓库提供完整源码。可以像之前的课程项目一样，在自己的电脑安装依赖、运行指令，再打开本机网页。每个人都有独立数据库、账号与照片，操作不会同步到别人的电脑。

## 最简单的方式（Windows 64 位）

1. 安装 Python 3.13，并在安装时勾选加入 PATH；安装 Git。
2. 在 PowerShell 运行以下命令获取源码，进入项目目录：

   ```powershell
   git clone https://github.com/sjy789/club-equipment-sharing.git
   cd club-equipment-sharing
   ```

3. 双击 `start.cmd`。也可在该文件夹打开 PowerShell，执行 `./start.ps1`。
4. 等待终端显示网站启动，浏览器打开 <http://127.0.0.1:8000/>。

也可在 GitHub 仓库点击 **Code → Download ZIP**，完整解压后进入含 `start.cmd`、`start.ps1`、`manage.py` 的文件夹，再执行第 3 步；不要直接在压缩包预览里启动。已有 `clubshare-source.zip` 也可同样使用。

首次启动需要联网安装锁定的 Python 依赖、下载并校验 PostgreSQL，时间比后续启动长。脚本自动准备虚拟环境、项目私有配置、数据库、表结构、演示数据、静态资源和后台任务。无需 Node.js，也无需分别启动前端和后端。

`start.cmd` 中的 PowerShell 执行策略设置只对这一次启动进程生效，不修改电脑的长期策略。

## 登录账号

第一次初始化会在终端显示 `student`、`manager`、`member2`、`member3`、`member4` 的随机密码，请保存。`manager` 是管理员，其余账号是社团成员。仓库没有携带原作者电脑的账号数据库或密码。

忘记自己电脑上的密码时，在项目目录运行：

```powershell
.\.venv\Scripts\python.exe manage.py changepassword student
```

管理员可在成员管理里创建你们自己的账号。重复启动不清空数据，也不重置密码。

## 启动命令

```powershell
# 直接启动，自动安装和初始化
.\start.ps1

# 如果 PowerShell 不允许执行脚本，双击或执行此文件
.\start.cmd
```

按 Ctrl+C 停止本地网站。重新运行同一启动文件即可继续使用，数据和照片保留。不要随意删除 `.local`、`.env` 或 `media`。

若电脑已有另一个程序占用 8000，先关闭那个程序，或按 README 手动选择其他 Web 端口。PostgreSQL 的本地端口会在默认 55432 被占用时选择可用端口，并保存；不同项目目录使用不同数据路径别名。

## 获取后续更新

使用 Git 克隆的组员先按 Ctrl+C 停止网站，在项目目录运行：

```powershell
git pull --ff-only
.\start.cmd
```

启动脚本会按需要更新依赖和数据库表结构，保留现有数据。若你修改了源码，先提交自己的改动并与组员协调，再拉取更新；不要通过删除整个项目目录的方式更新。

## 一起开发与共享使用的区别

| 方式 | 地址 | 数据 |
| --- | --- | --- |
| 组员在各自电脑运行源码 | 各自打开 `127.0.0.1:8000` | 各自独立，适合开发和试用 |
| 组员访问作者提供的 HTTPS 分享链接 | 同一个分享网址 | 同一套，适合多人联调和演示 |

源代码可用 Git 同步；不要同步 `.env`、`.local`、`.venv`、数据库文件和私人照片。完整交付内容与手动安装、Docker、测试说明见根目录 README。
