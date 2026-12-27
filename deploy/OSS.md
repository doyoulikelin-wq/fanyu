# 私有 OSS 直传与历史素材迁移

每个站点单独配置，默认 `FY_STORAGE=local`。以下使用新加坡的示例 Bucket `your-private-bucket` 和站点 `https://media.example.org`，需换成实际值。先核对站点、服务、`FY_DATA` 和 Nginx 配置文件，多个站点不得共享存储前缀或凭据。

升级已有站点时，保留现用的 Bucket、前缀和权限策略。示例前缀仅用于新部署。若站点已通过挂载目录和后台服务归档，继续使用原来的挂载路径和归档服务，切勿直接覆盖为本指南的直传配置。

## 1. 配置权限与跨域

保留 Bucket 私有读写和阻止公共访问。选择独立前缀 `fangyu/`，确保没有使正式素材过期的生命周期规则。应用以不覆盖同名对象的方式写入，适用于未开启版本控制的桶。若使用自管 KMS 密钥，请另行核对加密授权。

为应用专用的 RAM 身份绑定以下自定义策略，并核查其他策略没有扩大权限。不要给员工或浏览器分发应用凭据。分片从使用者的设备发往 OSS，如果设置了来源 IP 限制，需要考虑实际上传设备的出口地址。

```json
{
  "Version": "1",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "oss:PutObject",
        "oss:GetObject",
        "oss:ListParts",
        "oss:AbortMultipartUpload"
      ],
      "Resource": [
        "acs:oss:*:*:your-private-bucket/fangyu/*"
      ]
    }
  ]
}
```

在 Bucket 中**新增**单条跨域规则，保留已有规则。来源只含协议、主机和非默认端口。暴露响应头留空，服务端通过 ListParts 核实每片的 ETag。Nginx 另需配置下一节的 CSP。

```xml
<CORSRule>
  <AllowedOrigin>https://media.example.org</AllowedOrigin>
  <AllowedMethod>PUT</AllowedMethod>
  <AllowedHeader>content-type</AllowedHeader>
  <MaxAgeSeconds>600</MaxAgeSeconds>
</CORSRule>
```

参考阿里云的[分片上传权限](https://help.aliyun.com/zh/oss/user-guide/multipart-upload)和[跨域设置](https://help.aliyun.com/zh/oss/user-guide/configure-cross-origin-resource-sharing/)。

## 2. 服务配置

API、预览和识别进程都需要更新依赖，分别核对 `requirements.txt` 和 `requirements-ai.txt`。保留现有其他环境变量，增加以下站点专用配置，先保持本地模式。

```ini
FY_STORAGE=local
FY_OSS_BUCKET=your-private-bucket
FY_OSS_REGION=ap-southeast-1
FY_OSS_PREFIX=fangyu/
FY_OSS_INTERNAL=0
```

- 在支持 ECS 实例 RAM 角色的环境中，可以设置 `FY_OSS_RAM_ROLE` 为绑定的角色名，通过实例元数据刷新凭据。轻量应用服务器不要假设已绑定 ECS 角色。
- 使用专用服务凭据时，由管理员在站点外的受保护文件 `/etc/fy-oss/credentials.env` 写入 `OSS_ACCESS_KEY_ID` 与 `OSS_ACCESS_KEY_SECRET`，每行一个 `NAME=value`。目录由 root 持有、权限 0700，文件由 root 持有、权限 0600。仅在使用临时凭据时另设 `OSS_SESSION_TOKEN`。环境文件变更需要重启相关服务，手工填写的临时令牌不会自行刷新。避免将密钥放入脚本、仓库、静态目录、命令行参数或日志。
- 仅为目标站点的三个 systemd 服务各增加一个独立的 drop-in，保留原配置。在 `[Service]` 下添加 `EnvironmentFile=/etc/fy-oss/credentials.env`。使用外部注入凭据或实例角色时无需此文件。运维检查和迁移命令也要使用相同环境，可通过 systemd 临时服务加载环境文件。
- 用本站服务身份验证同地域内网可用后可设 `FY_OSS_INTERNAL=1`，服务器从内网取文件，浏览器使用公网签名。若内网不可达，可用 0 并核算下载流量。浏览器、服务端和 OSS 都需要时间同步。

在本站实际生效的 Content-Security-Policy 中设置下列指令，保留其余指令和已有必要来源。若有多处 CSP，逐一核对。不要添加相互冲突的第二个 CSP 响应头。

```text
connect-src 'self' https://your-private-bucket.oss-ap-southeast-1.aliyuncs.com;
```

修改后执行本站 Nginx 的配置测试，通过后平滑加载，检查 `/fy/` 实际响应。无需开放公共读写、额外入站端口或整桶列举。

## 3. 检查后切换

在应用目录使用安装好依赖的 Python。以下命令需要上面的站点配置，迁移还需要原 `FY_DATA`。预检只访问 OSS 的 OPTIONS 接口。显式 `--probe` 会创建随机名称的测试任务，签名上传 128 KiB 合成分片、核对结果并中止本次任务，不合并对象。只有获准测试写入后才运行该选项。

```sh
python -m server.check_oss --origin https://media.example.org
python -m server.check_oss --origin https://media.example.org --probe
python -m server.migrate_oss
```

1. 先对原站程序、配置和数据库做一致性备份。SQLite 运行中须用在线备份接口或 `.backup`。检查剩余磁盘、内网和媒体处理队列。等现有本地上传完成，未完成的本地会话切换后需要重新选择文件。
2. 部署新 API、预览、识别、工作室连接器和构建后的网页。启动 API 时自动升级数据库至第 4 版，保留第 3 版的归档记录。已有账号的站点无需再次初始化。在本地模式核对旧账号和旧素材可访问。
3. 确认预检、签名测试和 CSP 配置均通过后，设 `FY_STORAGE=oss`，让三个进程加载相同配置并重启。用户刷新网页，已安装工作室或 MCP 的管理员更新 `fy_mcp.py`，保留自己的令牌和工作文件。
4. 用已获准的素材验证浏览器直传、断点续传、图片、视频、录音、音频、成片、封面、转码、识别、播放器拖动、下载和越权拒绝。检查浏览器 PUT 仅发往 Bucket，站内只传元数据。链接含短时签名，避免转发网络日志或截图。

## 4. 历史迁移、备份与回退

```sh
python -m server.migrate_oss
python -m server.migrate_oss --apply
python -m server.migrate_oss
```

- 默认只读统计，`--apply` 按条上传原件和已有的封面、播放文件，逐个回读并校验 SHA-256 和长度，成功后才写入 `oss_media`。保留本地文件。已映射条目自动跳过，待预览任务完成后重跑。检查最后一次统计的待迁移、待处理和失败均为 0，抽样验证站内访问。
- 已进入挂载归档队列的条目（包括待处理和已验证的原件）由原归档服务负责，直传迁移工具不会再复制这些条目。保留挂载及其绝对路径，确保历史原件可读。
- 正式文件位于 `fangyu/media/<随机标识>`，封面后缀为 `.jpg`，需要转码时另存 `.play`。文字、网址、账号、权限和对象映射留在 SQLite。预览或识别会在 `FY_DATA/uploads` 内临时处理文件，正常结束即释放。按并发任务预留磁盘。异常断电或强制终止后检查遗留的 `process-*` 临时目录。
- 预览服务会中止超过 7 天未更新的未合并上传。对已合并但校验失败、未入库的对象保留关联记录，交由管理员另行核查，应用没有删除正式对象的权限。
- 备份需要同时覆盖 SQLite、OSS 原件及衍生文件、尚未迁移的本地文件。改回 `FY_STORAGE=local` 只改变新会话的去向。保留支持 OSS 的代码、站点配置与凭据，已有映射和未完结的 OSS 会话仍依赖它们。切勿在出现新数据后直接恢复旧数据库或换回只支持本地文件的旧程序。
