# 方育素材中心 API

所有路径相对于 `/fy/api`。网页以同站会话访问。管理员可以在「我的 → Codex 接入」创建令牌，连接器使用 `Authorization: Bearer <token>`。令牌可以检索、下载和回传内容，不能管理账号、创建其他令牌或修改已有授权。

除文件分片外，写请求使用 JSON 对象。错误响应示例为 `{"error":"请先登录"}`。常见状态码包括 400（请求有误）、401（需要登录）、403（没有权限）、404（找不到内容）、409（状态冲突）、413（超出大小限制）和 429（请求过于频繁）。

## 1. 素材检索

| 请求 | 说明 |
| --- | --- |
| `GET /me` | 当前会话或令牌对应的用户，返回 `{user}` |
| `GET /users?q=…` | 管理员查询员工、门店、账号和各类投稿数 |
| `GET /users/{id}` | 管理员查询成员基本信息 |
| `GET /items?kind=media&user_id=2&q=冰箱` | 按类型、人员和关键词组合查找，参数均可省略 |
| `GET /items/{id}` | 详情，包括来源 `sources` 和引用该素材的成片 `works` |
| `GET /items/{id}/poster` | 图片或视频封面，在 `poster=true` 时读取 |
| `GET /items/{id}/file` | 浏览器预览，支持 Range 请求 |
| `GET /items/{id}/download` | 获取原件。成片下载限管理员，受限作品暂停下载 |
| `GET /stats` | 管理员汇总，包括各类投稿、启用员工和播放情况 |

列表使用 `page`（从 1 开始）和 `limit`（默认 30，最大 100），返回 `items`、`total`、`page`、`limit`。普通员工只能查询自己的内容和相关成片。成片筛选中的 `user_id` 包括创建人和被引用资料的上传者。员工查看成片详情时仅展示自己的来源。

`kind` 可使用具体类别，也可用 `all`（默认）、`media`（四种媒体）、`inspiration`（创意及推荐）或 `submissions`（素材及灵感，排除成片）。`q` 支持编号、标题、原文件名、姓名、门店、正文、链接、标签和机器识别结果。以空格分隔时取前 8 个关键词，要求每个词都匹配。

| 字段 | 含义 |
| --- | --- |
| `id`、`code`、`kind` | API 关联使用数字 id，展示和搜索使用编号，例如 M000001 |
| `user_id`、`owner_name`、`department` | 上传者和所属门店或部门 |
| `title`、`body`、`url`、`tags`、`created_at` | 标题、说明、分享或发布链接、标签字符串、创建时间 |
| `filename`、`mime`、`size`、`width`、`height`、`duration` | 文件属性，大小为字节，时长为秒 |
| `preview_status`、`ai_status`、`ai_text` | 预览和识别状态可为 pending、ready、failed，识别另有 none。文本含摘要或时间标记 |
| `consent`、`restricted` | 授权等级及当前是否暂停使用 |
| `source_count`、`work_count` | 来源关联条数、涉及的不同成片数 |
| `views`、`external_views`、`external_at` | 站内播放、外部累计值和上次回填时间。未回填用 null |

## 2. 授权和成片关系

| 类别 | kind | 可关联的用途 usage |
| --- | --- | --- |
| 图片 | image | 画面、形象合成 |
| 视频 | video | 画面、原声、形象合成、声音复刻 |
| 人声 | voice | 原声、声音复刻 |
| 音频 | audio | 配乐、原声、声音复刻 |
| 创意 | idea | 灵感 |
| 抖音推荐 | douyin | 灵感 |

普通素材必须传 `consent`。仅供参考用 `reference`，允许原片剪辑用 `production`，允许额外合成用 `synthesis`。形象合成和声音复刻必须具备合成授权。参考素材、停用成员的资料和成片自身不可以用作成片来源。

成片类型为 `work`，必须有 1 至 200 条来源，单个来源可有不同用途，同一来源和用途的组合不可重复。详情中的关联记录包含对应项目的字段和 `usage`，不继续展开关联。写入示例如下。

```json
{
  "kind": "work",
  "filename": "门店介绍.mp4",
  "size": 5200000,
  "title": "门店介绍",
  "sources": [
    {"id": 8, "usage": "画面"},
    {"id": 11, "usage": "原声"},
    {"id": 14, "usage": "灵感"}
  ]
}
```

## 3. 分片上传

1. `POST /uploads` 提交上传信息。普通素材提供 `kind`、`filename`、`size`、`consent`，标题可选。成片提供上一节的字段，可选 `body`、`tags`、`url`、`external_views`。单文件最大 2 GiB。返回上传会话的字符串 `id`、`offset`、`chunk_size` 和 `storage`。
2. 按服务端指定的存储方式上传。旧服务未返回 `storage` 时按 `local` 处理，其他未知值应停止上传。
   - `local` 使用 `PATCH /uploads/{id}`，设置 `Content-Type: application/octet-stream`，在 `Upload-Offset` 中指定已接收字节数，发送不超过 `chunk_size` 的二进制分片。以响应的 `offset` 为准继续上传。
   - `oss` 使用下方直传流程。禁止回退到 PATCH。
3. 中断或无法确认进度时，`GET /uploads/{id}` 查询已保存的 `offset`。完成后还会返回数字 `item_id`。客户端应在 7 天内恢复上传。
4. `POST /uploads/{id}/finish` 传 `{}`。服务端校验文件、检查来源、分配编号并入库。重复完成同一会话会返回同一项目。预览、识别和可选的 OSS 归档均异步处理。成功响应表示站内已保存并分配编号，归档进度由服务器另行记录。

原件下载、封面和播放继续使用站内接口，支持 HTTP Range 分段读取（206）。使用内网挂载归档时，服务器从挂载目录读取已归档原件。直传模式下，服务器从 OSS 读取已入库的文件。存储暂不可用时返回 503。两种模式均不提供 OSS 下载链接，也不重定向到外部下载地址。发布链接字段仅用于记录对外发布的页面。

### OSS 直传

1. 按字节计算本片的 `size = min(chunk_size, 文件总长度 - offset)`。向站点 `POST /uploads/{id}/part` 传 `{"offset":0,"size":4194304}`，用实际数值替换示例。只允许上传者请求当前分片。
2. 对返回的 `url` 直接执行 HTTPS PUT，按 `headers` 设置 `Content-Type: application/octet-stream`，请求体为该片原始字节。浏览器自动设置长度。签名只对本片及指定长度有效，10 分钟后过期。禁止带上网站 Cookie、令牌或其他鉴权头。不要记录、转发或持久化签名链接。
3. PUT 成功后，向站点 `POST /uploads/{id}/confirm` 提交与第一步相同的 JSON。站点在 OSS 核对实际分片并返回 `offset`。中断、超时或进度冲突时，先 GET 会话同步进度，再为缺失分片申请新链接。会话过期或从本地切换到直传时，未完成的本地会话返回 404，请重新创建。
4. 全部确认后调用上述 `finish`。服务端合并分片并校验媒体。失败时不要把合并成功当作素材入库成功。原件、播放和封面仍使用站内鉴权地址，可通过 Range 拖动播放。

## 4. 投稿、编辑和统计

- `POST /notes` 创建创意或抖音推荐。创意必填 `body`。推荐将包含抖音链接的完整分享文字放入 `url`，可用 `body` 附推荐理由。
- `PATCH /items/{id}` 仅传需要变更的字段。通用字段为 `title`、`body`、`tags`。媒体可校正 `ai_text`，仅上传者本人可在网站修改 `consent`。抖音推荐可修改 `url`。管理员可修改成片的 `url`、`external_views`、`sources`。来源数组整体替换，回填播放量时只传 `{"external_views":2300}` 即可。
- `POST /items/{id}/recognize` 传 `{}`，为识别失败的素材重新排队。
- `POST /items/{id}/play` 仅限网页播放事件，对同一账号同一成片 30 分钟去重，返回 `views`。
- `GET /stats` 中 `media`、`idea`、`douyin`、`work`、`employees` 分别统计素材、创意、推荐、成片和启用员工。`views` 是站内合计，`external_views` 是外部回填值之和，`external_count` 是已回填的作品数。

## 5. 网页账号管理

注册账号为 3 至 32 位字母、数字或 `._-`，密码为 8 至 128 位。注册仅产生员工账号。首次管理员通过[初始化命令](deploy/README.md)生成。客户端应提示用户妥善保存响应中的一次性显示信息。

| 请求 | 传入参数或用途 |
| --- | --- |
| `POST /auth/register` | username、password、name、department（可选）、invite。成功后返回 user 和 recovery_code |
| `POST /auth/login` | username、password。登录后按 user.role 显示页面 |
| `POST /auth/logout` | 注销当前会话 |
| `POST /auth/recover` | username、code、password。重置后返回新恢复码并登录 |
| `POST /auth/password` | current_password、password。修改后旧会话和令牌失效 |
| `POST /auth/recovery-code` | password。更换个人恢复码 |
| `GET /manage` | 管理员查看邀请码和本人令牌列表 |
| `POST /manage/invite` | 更换邀请码 |
| `POST /manage/tokens` | name。返回 id 和仅本次显示的 token |
| `DELETE /manage/tokens/{id}` | 撤销令牌 |
| `GET /manage/connector` | 下载不含凭据的 Codex 接入包 |
| `GET /manage/studio` | 管理员网页会话下载 FangyuStudio.zip，包含本地制作技能、安装脚本及虚构演示素材。员工及 API 令牌无法下载 |
| `POST /users/{id}/reset` | 为员工生成 30 分钟有效的临时恢复码 |
| `PATCH /users/{id}` | active 布尔值，停用时注销该员工的全部会话 |

## 6. 管理员数据看板

以下操作只允许管理员通过网页会话执行。员工和工作室令牌均无权调用。日期、时段按北京时间处理，时间段包含开始、不含结束。部署步骤见[分析服务说明](deploy/insights.md)。

| 请求 | 用途 |
| --- | --- |
| `GET /insights/overview` | 工作台上的报告标题、统计截止时刻和销售同步状态 |
| `GET /insights/media` | 最近完整一小时。可传 `date=YYYY-MM-DD` 和 `hour=day` 或 0 至 23，`span=2` 用于两小时简报溯源 |
| `GET /insights/erp` | 可指定 `date` 和 `days=7`、`30` 或 `90`。传 `report=报告编号` 读取冻结的销售快照。如按原截止时点重算有差异，`revision` 另附同步时间和更新值，原快照保持不变 |
| `POST /insights/erp/notes` | 按 JSON 中的 `date` 和 `days` 生成或复用四项指标的总结与建议 |
| `GET /insights/report` | 选择最新或 `id` 指定的报告，返回最近 180 期索引和本人该期最近 60 条消息。若账本与时段结束报告的新增单量不同，选中报告以 `period_revision`（本期）和 `actual_revision`（下一期）提供原数、更新值与同步时间 |
| `POST /insights/chat` | 提交整数 `report_id` 和 1 至 1000 字的 `question`。按管理员和报告隔离，结合原快照、同一截止时点的补录、下一时段已同步的实际单量及最近 10 条对话回答。回答成功后一起保存 |

销售状态为 `live`、`stale`、`unavailable`、`quiet` 或 `snapshot`，分别指已同步、有延迟、未取得数据、近期无有效销售记录和本期固定快照。空值表示没有可用数据。报告的 `ai` 标明是否实际取得模型结果，`retrospective` 表示事后复盘，`actual` 在对应时段完整同步后计算。历史回算与事前预测分开标注。

经营报告的 `forecast` 估计从 `end` 到 `next_at` 的新增销售单数。`low` 和 `high` 包含端点，`actual` 随账本更新。新版另有 `version=2`、中心估计 `point` 和用于估计区间的历史误差数量 `calibration_count`。新版 `series` 只显示截止时点已入账的历史单数，可能低于补录后的单量。旧报告仅有区间，不补写中心。未生成预测时 `forecast` 为 null，可选的 `forecast_note` 解释服务异常。预测和实际单量的[回测口径](deploy/insights.md#销售单量回测)分别定义。
