# 从空白 Linux 主机部署方育素材中心

以下步骤使用一台带 systemd 的 Linux 主机、独立域名和本机磁盘。示例适用于 Python 3.12、SQLite 3.37+（需 FTS5 和 trigram）、Node.js 22.12+ 或 24、Nginx、Certbot 和 Docker Engine。构建示例使用常规用户和 sudo。所有路径、监听端口、服务名和 `media.example.org` 都是新安装示例，请按自己的环境替换。路由前缀统一使用 `/fy/`。

如需使用对象存储，请同时阅读[私有 OSS 直传与历史素材迁移](OSS.md)。已有站点升级应保留原来的账号、数据目录、服务配置和证书。

## 1. 运行结构

| 请求或任务 | 去向 | 需要持久保留 |
| --- | --- | --- |
| 浏览器访问 `/fy/` | Nginx 提供 Vite 构建文件 | 可由源码重新生成 |
| 登录、文件传输、MCP 请求 | `/fy/api/` 转给本机 Gunicorn 和 Flask | SQLite、授权历史、原件 |
| 媒体处理 | 预览进程轮询待处理队列，生成封面或可播放版本 | 与原件一起保存 |
| 检索索引 | 识别进程调用本机视觉模型与语音模型，写入 SQLite | 识别文本和全文索引 |
| [管理员看板和经营分析](insights.md) | 每分钟同步销售汇总，每小时汇总素材，每两小时生成经营报告 | 统计快照、报告、建议和分账号对话 |

域名解析到新主机，开放 Web 所需的 80 和 443 端口。示例 API 与模型仅监听回环地址。只将构建好的静态资源复制到站点目录。数据库、上传目录、凭据和权重均放在站点目录之外。请预留原件、转码副本、分片和备份所需的磁盘空间。

## 2. 准备代码和服务用户

在新机器上准备 Git、curl、Python venv、Node.js/npm、Nginx、Certbot、Docker 及系统 CA 证书。以下命令在同一 shell 中执行。若已存在同名目录或服务账号，先核对归属。使用独立域名时，确认 Nginx 在 `http` 上下文中加载 `/etc/nginx/conf.d/*.conf`，并加载 `mime.types`。

```sh
# 从实际仓库的克隆菜单复制地址，将 REPO_URL 设为该地址。
git clone "${REPO_URL:?请先设置仓库地址 REPO_URL}" fangyu
cd fangyu
python3.12 -c 'import sqlite3; db=sqlite3.connect(":memory:"); db.execute("create virtual table x using fts5(body,tokenize=trigram)"); db.execute("create table y(id integer) strict")'
node --version
(cd web && npm ci && npm run build)

sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin fangyu
sudo install -d -m 0755 /srv/fangyu/app /srv/fangyu/site/fy /srv/fangyu/acme /srv/fangyu/models /etc/fangyu
sudo install -d -o fangyu -g fangyu -m 0700 /srv/fangyu/private
git archive HEAD server codex requirements.txt requirements-ai.txt deploy | sudo tar --no-same-owner -x -C /srv/fangyu/app
sudo cp -R web/dist/. /srv/fangyu/site/fy/
sudo install -m 0640 -o root -g fangyu deploy/runtime.env.example /etc/fangyu/runtime.env
```

使用其他目录时，同步调整 [运行配置样例](runtime.env.example)、[systemd 单元](systemd)、[Nginx 模板](nginx) 中的对应位置。服务账号需能读取程序和模型，并能写入私有数据目录。Nginx 只需读取静态目录和证书。

## 3. 首次初始化

后端读写 `FY_DATA`，首次运行顺序应用 [schema.sql](../server/schema.sql)、[index_media.sql](../server/index_media.sql)、[archive.sql](../server/archive.sql) 和 [oss_schema.sql](../server/oss_schema.sql)。先创建管理员，再开启对外访问，避免并行初始化。

```sh
sudo python3.12 -m venv /srv/fangyu/venv
sudo /srv/fangyu/venv/bin/python -m pip install -r /srv/fangyu/app/requirements.txt
sudo sh -ec '
  umask 077
  set -C
  cd /srv/fangyu/app
  set -a
  . /etc/fangyu/runtime.env
  set +a
  sudo -u fangyu env FY_DATA="$FY_DATA" PYTHONDONTWRITEBYTECODE=1 \
    /srv/fangyu/venv/bin/python -m server.initialize > /root/fangyu-first-login.txt
'
```

在受信任的本机终端查看首次登录文件，将管理账号、密码和恢复码转入密码管理器。仅向员工分发网址及邀请码。该文件使用禁止覆盖模式。已有用户时初始化程序会拒绝重建，正常升级无需再次运行。管理员修改密码后需保存新恢复码，旧设备会话和旧 Codex 令牌会失效。

## 4. 下载权重并启动识别服务

`deploy/models.py` 从公开仓库下载指定版本的 Qwen3-VL-2B-Instruct GGUF、视觉投影及 faster-whisper-small，并校验大文件摘要。权重单独存储。首次下载需要出网，请确认本地磁盘、模型许可和运行资源。模型文件应允许容器中的只读用户读取。

```sh
sudo python3.12 -m venv /srv/fangyu/ai
sudo /srv/fangyu/ai/bin/python -m pip install -r /srv/fangyu/app/requirements-ai.txt
sudo systemctl enable --now docker
sudo sh -ec '
  set -a
  . /etc/fangyu/runtime.env
  set +a
  cd /srv/fangyu/app
  /srv/fangyu/ai/bin/python deploy/models.py
  chmod -R a+rX "$FY_MODEL_DIR/qwen" "$FY_MODEL_DIR/whisper"
  sh deploy/run-vision.sh
'
curl -fsS --retry 20 --retry-connrefused --retry-delay 3 http://127.0.0.1:8080/health
```

首次加载完成后健康接口应返回正常状态。容器由 Docker 的重启策略管理，已存在容器时无需重复创建。CPU 线程数和内存限制见 [run-vision.sh](run-vision.sh)。若修改视觉端口，请同步修改运行配置中的 `FY_VISION_URL`。语音模型从 `FY_MODEL_DIR/whisper` 离线加载。

## 5. 后台进程

```sh
sudo install -m 0644 deploy/systemd/*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now fangyu-api.service fangyu-preview.service fangyu-recognize.service
systemctl is-active fangyu-api.service fangyu-preview.service fangyu-recognize.service
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/fy/api/me
```

三个服务应为 `active`。未登录访问 `/fy/api/me` 预期为 401。API、预览和识别使用同一数据目录，预览和识别各启动一个进程。新的识别任务排在预览之后。若遇到失败，可检查对应进程的日志，在素材详情中重试识别。

## 6. HTTPS 和反向代理

以下模板用于一个新域名。已有网站时，将 `/fy` 相关 location 合并进现有 HTTPS 虚拟主机，将限流区放在 `http` 层。不要用示例文件覆盖其他站点。保留原始 Host、转发协议和完整路径，以便登录来源校验与 Cookie 正常工作。

先将 `DOMAIN` 改为实际域名。先启用 HTTP 验证路径，签出证书后再启用 HTTPS，避免 Nginx 启动时找不到证书。

```sh
DOMAIN=media.example.org
sed "s/media[.]example[.]org/$DOMAIN/g" deploy/nginx/http.conf | sudo tee /etc/nginx/conf.d/fangyu-http.conf >/dev/null
sudo nginx -t && sudo systemctl reload nginx
sudo certbot certonly --webroot -w /srv/fangyu/acme --cert-name "$DOMAIN" -d "$DOMAIN"
sed "s/media[.]example[.]org/$DOMAIN/g" deploy/nginx/https.conf | sudo tee /etc/nginx/conf.d/fangyu-https.conf >/dev/null
sudo nginx -t && sudo systemctl reload nginx
```

为使用系统 Certbot 定时器的安装配置续期后重载。其他发行版可使用其自带的续期机制，避免重复创建定时任务。

```sh
sudo install -d /etc/letsencrypt/renewal-hooks/deploy
printf '%s\n' '#!/bin/sh' 'nginx -t && systemctl reload nginx' | sudo tee /etc/letsencrypt/renewal-hooks/deploy/fangyu-nginx >/dev/null
sudo chmod 0755 /etc/letsencrypt/renewal-hooks/deploy/fangyu-nginx
sudo systemctl enable --now certbot.timer
sudo certbot renew --cert-name "$DOMAIN" --dry-run
```

示例每个 HTTP 请求最多 6 MiB，可容纳 4 MiB 分片。应用对完整文件另设 2 GiB 上限。手机录音应通过 HTTPS 访问并授予麦克风权限。

## 7. 上线验收

```sh
curl -fsSL -o /dev/null -w '%{http_code} %{url_effective}\n' "https://$DOMAIN/fy"
curl -sS -o /dev/null -w '%{http_code}\n' "https://$DOMAIN/fy/api/me"
curl -sS -o /dev/null -w '%{http_code}\n' "https://$DOMAIN/fy/api/manage/connector"
```

- 首页应进入 `/fy/` 并返回 200，未登录的两个 API 均应返回 401。
- 用初始管理账号登录，在「团队」查看邀请码。使用另一浏览器注册测试员工，确认直接进入上传页，刷新后仍保持登录。
- 使用有权测试的素材上传图片、录音和短视频，等后台生成缩略图与识别内容。按编号或识别关键词搜索，在管理员界面下载原件。
- 记录一条创意，粘贴一条抖音分享文字。上传测试成片、关联素材和灵感，逐条点击连线确认归属。验证同账号 30 分钟内重复播放只计一次，回填站外数字后来源仍保留。
- 在「我的 → Codex 接入」下载工作室，按[首次使用说明](../codex/先读我.txt)在制作电脑安装，打开项目试做虚构演示。服务端需保留整个 Git 版本中的 `codex` 目录，含隐藏的 `.agents`、演示素材和 `server/studio_package.py`。网站只负责分发安装包，配音与口型模型均在制作电脑安装。
- 只需检索、下载和回传时，下载轻量连接器，按[配置指南](../codex/README.md)绑定当前站点，调用 `get_stats`。可撤销测试令牌，再确认旧令牌无法读取数据。

## 8. 备份、恢复与升级

**备份。** 数据库包含账号、令牌摘要、授权与关联记录。运行中使用 SQLite 在线备份接口，不要单独复制正在写入的主库文件。随后复制同一数据目录中的 media，保留原有文件名。以下例子在本机生成独立快照，未完成的分片需重新上传。另行将快照加密保存到受控的异地存储。

```sh
sudo sh -ec '
  umask 077
  . /etc/fangyu/runtime.env
  SNAP=$(mktemp -d /var/backups/fangyu-XXXXXXXX)
  /srv/fangyu/venv/bin/python - "$FY_DATA/fy.sqlite3" "$SNAP/fy.sqlite3" <<PY
import sqlite3, sys
source = sqlite3.connect("file:" + sys.argv[1] + "?mode=ro", uri=True)
target = sqlite3.connect(sys.argv[2])
source.backup(target)
assert target.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
assert not target.execute("PRAGMA foreign_key_check").fetchall()
target.close()
source.close()
PY
  cp -a "$FY_DATA/media" "$SNAP/"
  printf "%s\\n" "$SNAP"
'
```

**恢复。** 先在隔离目录验收副本。停掉三个应用进程，保留原数据目录，将同一快照的数据库和 media 恢复到空目录，创建空 uploads 目录并让服务用户独占读写。不要沿用其他快照的 WAL 或 SHM 文件。检查表完整性、媒体原件、成片关联和登录。恢复旧库后核对是否有已撤销的登录或令牌需要失效处理。

**升级。** 先记录当前提交并备份，再在新目录构建、测试。依赖变更时更新对应虚拟环境。先单独运行一次 `create_app()` 完成数据库迁移，再重启三个服务。静态资源先替换带哈希的文件，最后替换入口 HTML。回退涉及数据库迁移的版本时，使用与旧版本相容的数据库副本，核对后续新增记录。

## 9. 可选的 OSS 内网归档

本节使用 `FY_STORAGE=local` 和 `FY_OSS_DIR`，由站点接收文件后异步归档。若使用[浏览器直传](OSS.md)，新文件由 OSS 接收，不重复进入挂载归档队列。升级已有站点时请保留原有的挂载前缀和绝对路径。

适用于已经配置私有 OSSFS 2.0 挂载的 Linux 主机。对照[阿里云内网接入文档](https://help.aliyun.com/zh/simple-application-server/use-cases/implement-service-interconnection-over-the-internal-endpoint-of-an-oss-resource)核对地域、内网 Endpoint 和实际挂载。仅使用同地域的内网端点。应用不接触 OSS 密钥。内网读取可免 OSS 外网流出流量费，存储、请求和服务器公网流量仍按相应套餐计费。

默认不设置 `FY_OSS_DIR`，文件保留在本机。启用后，每份新增素材和成片都先按原流程上传到网站，入库时写入归档任务。独立进程把原件写到 `originals/`，成片写到 `works/`。关闭文件后重新读取，比较长度和 SHA-256。验证通过才用本地符号链接原子替换原文件。历史文件、SQLite、分片、缩略图和转码预览保留在本机。归档延迟或失败时先用本地文件。归档后若挂载不可用，读取原件返回 503。服务器不会返回公网 OSS 下载链接。

### 只开放项目子目录

示例假设原挂载是 `/mnt/object-store`，仅管理员可访问。保留其权限和凭据配置，给应用单独映射 `fangyu` 子目录。使用发行版签名软件包安装 bindfs，核对 `findmnt`、`bindfs` 和 `fusermount` 的位置并调整 [storage 单元](systemd/fangyu-storage.service)。先确保上游私有挂载能随主机启动，配置方式见 [OSSFS 开机挂载](https://help.aliyun.com/zh/oss/developer-reference/configure-auto-mount-on-for-ossfs-2-0)。以下目录均为新装示例，映射目录须为空，勿覆盖其他业务目录。

```sh
set -eu
sudo findmnt -rn -M /mnt/object-store -t fuse.ossfs2 -o FSTYPE
sudo mkdir -p /mnt/object-store/fangyu/originals /mnt/object-store/fangyu/works
sudo install -d -m 0710 -o root -g fangyu /srv/fangyu/storage
sudo install -d -m 000 -o root -g root /srv/fangyu/storage/objects
sudo install -m 0644 deploy/systemd/fangyu-storage.service deploy/systemd/fangyu-archive.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now fangyu-storage.service
sudo -u fangyu test -w /srv/fangyu/storage/objects/originals
sudo -u fangyu test -w /srv/fangyu/storage/objects/works
```

在 `/etc/fangyu/runtime.env` 中加入一行 `FY_OSS_DIR=/srv/fangyu/storage/objects`，使用绝对路径并与 [archive 单元](systemd/fangyu-archive.service)的可写目录一致。先按第 8 节备份，完成应用升级和迁移，再启动单个归档进程。

```sh
sudo systemctl enable --now fangyu-archive.service
sudo systemctl restart fangyu-api.service
sudo systemctl is-active fangyu-storage.service fangyu-archive.service
```

### 验收与恢复

- 用授权测试件验证上传、下载、预览、视频拖动和撤权。浏览器和 Codex 应只收到站内文件响应或授权错误。验证站内下载的哈希值与原件、挂载文件一致。
- 在业务库执行 `SELECT item_id,attempts,retry_at,verified_at,sha256 FROM media_archive ORDER BY item_id DESC LIMIT 20;`，核验每项。失败任务自动延迟重试，最长间隔 15 分钟。持续失败时检查挂载、权限和磁盘空间，核对同名异常对象，原件在校验通过前保留。
- 断挂时先恢复原 OSSFS 内网挂载，再重启 storage 和 archive 单元，检查各服务的挂载视图。禁止将空的本地占位目录用作归档目的地。
- 第 8 节的 `cp -a` 会保留符号链接。独立备份还要包含 OSS 对象。恢复时先核对对象和绝对路径。如需完全迁回本机，先暂停归档、保留对象，逐件复制和校验后再把本地链接换回原件。单纯关闭归档不会改变已有链接的目标。
