# fangyu · 方育素材中心

员工在手机上提交图片、视频、人声、音频、创意和抖音分享链接。管理员按人或关键词选材，在自己的 Codex 工作环境或剪辑工具中完成视频，再把成片连同来源和用途保存到网站。

[从零部署服务](deploy/README.md) · [接口说明](API.md) · [工作室上手](codex/先读我.txt) · [轻量 MCP 接入](codex/README.md) · [数据库结构](server/schema.sql) · [识别与全文索引](server/index_media.sql)

默认保存到本机。可按站点启用[私有 OSS 直传和历史素材迁移](deploy/OSS.md)，图片、视频、录音、音频与成片直接传入 OSS，预览和下载继续通过网站授权。

## 使用流程

1. **开通账号**　管理员与员工共用 `/fy/` 登录入口。管理员从「团队 → 邀请员工」复制邀请码，员工注册后将个人恢复码妥善保存。忘记密码时可使用恢复码，或请管理员核实身份后生成 30 分钟有效的临时码。
2. **提交素材**　首页分别提供拍照、选图、视频、人声录制及音频入口。单个文件最大 2 GiB，按 4 MiB 分片上传。网络中断后，在同一浏览器选回相同文件并保持标题和授权范围一致，可在 7 天内续传。成功后在「我的提交」核对记录。
3. **查找与授权**　可按员工、门店、编号、标题、标签和识别内容查询。仅供参考的素材不可关联成片。形象合成和声音复刻须由上传者明确授权，授权收紧后站内会暂停受影响成片的预览与下载。已导出的文件和已发布的内容需另外处理。
4. **回传成片**　从「上传成片」或 Codex 回传视频，并为每份来源选择用途。同一条视频可以分别记录画面和原声。点击成片可查看参与员工及素材，点击素材可反查成片。员工只能看到自己的投稿和与自己关联的成片。
5. **查看数据**　站内播放按同一账号、同一成片 30 分钟去重。站外播放量由管理员或 Codex 回填累计值，与站内数据分开展示。

## 管理员数据看板

在工作台打开「视频与素材」，选择日期、单个小时或今天累计，点员工色条查看投稿和入库成片。打开「数据库概况」可切换 7、30、90 天走势，点开销售单汇总核对门店与上周数据。每小时生成一次素材总结，每两小时生成经营简报。在「AI 经营分析」可追问当期报告，查看历史预测与实际新增单数。

销售同步、正式模型、计时器、历史复盘和只读范围见[部署与验收](deploy/insights.md)。销售未同步、历史不足或模型不可用时，页面区分基础统计和 AI 结果。

## 管理员视频工作室

用电脑登录管理员账号，打开「我的 → Codex 接入 → 下载方育工作室」。解压后双击对应系统的首次安装脚本，按提示绑定。用 Codex 打开整个 FangyuStudio 目录，说「检查方育工作室，做一条演示片」。演示自带虚构导购、合成参考音和两张商品图，未绑定时也可运行。[管理员说明](codex/先读我.txt)包含[手机远程连接](https://learn.chatgpt.com/docs/remote-connections)和换机步骤。

制作端按[项目技能](codex/.agents/skills/fangyu-studio/SKILL.md)选材并分镜。用 [Qwen3-TTS 0.6B Base](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-Base) 按参考音与逐字稿生成新配音。Apple 芯片 Mac 使用 MLX 四位量化版，Windows x64 使用 PyTorch。可选的 MuseTalk 1.5 开场仅合成单人嘴部，其余镜头按配音时长配商品实拍和字幕。根据 [MuseTalk 商用说明](https://github.com/TMElyralab/MuseTalk#commercial-use-faq)，权重商用须另向 HDTF 确认。确认前，数字人路线仅用于内部审片。商品混剪可跳过口型模型。

完整安装包只包含[明确列出的文件](server/studio_package.py)，不含令牌、环境或权重。首次安装从上游下载[指定版本的模型](codex/studio_models.json)，按 SHA-256 校验，默认缓存于 `~/.cache/fangyu-studio/models`。真实制作必须核对出镜人与授权。成片回存前复核素材权限、脚本和文件，按实际用途关联来源。员工录音、下载缓存和作品不得加入仓库。

## 系统组成

| 目录 | 内容 |
| --- | --- |
| [web](web) | React、TypeScript、Vite 前端，含移动布局、录音、上传进度、素材列表与成片关系图 |
| [server](server) | Flask API、账号与权限、分片上传、媒体校验、预览、数据库迁移及检索 |
| [server/archive.py](server/archive.py) | 可选的 OSS 后台归档，按任务校验每份原件和成片，失败保留本地文件并重试 |
| [server/recognition.py](server/recognition.py) | Qwen3-VL 图像理解、视频抽帧、中文 Whisper 转写及时间标记 |
| [codex](codex) | 本地视频工作室、Codex 技能、配音、口型、剪辑及轻量 MCP 连接器 |
| [deploy](deploy) | Linux 安装流程、Nginx 和 systemd 模板、模型下载与运行脚本 |
| [tests](tests) | 在隔离数据库上验证账号、权限、媒体格式、素材追溯和播放计数 |

**数据与算法。** 统一内容表使用 M、I、D、W 前缀分别标识素材、创意、抖音推荐和成片。序号按入库顺序分配，允许间隔。SQLite 使用 WAL，FTS5 trigram 索引覆盖正文、标签、文件名和识别结果，短于三个字符的关键词使用子串匹配。来源表按成片、来源、用途联合去重，并通过反向索引查询使用记录。

图片和视频在后台生成预览。视频按时长取 1 至 3 帧，语音最多转写前 3 分钟。识别结果用于辅助检索，选材前请核对原件。当前服务负责收集、识别、检索与回存，声音复刻、数字人合成、剪辑和对外发布在制作端完成。

**私有文件下载。** 手机、网页和 Codex 使用同一套站内鉴权接口。启用[内网 OSS 归档](deploy/README.md#9-可选的-oss-内网归档)后，新增原件与成片由服务器转存，下载和播放仍由服务器返回文件或指定字节区间。客户端不会获得 OSS 外链。原有本地文件仍可直接使用。

## 从干净副本验证

在仓库根目录执行。示例使用 Python 3.12、带 FTS5 的 SQLite 3.37+、Node.js 22.12+ 或 24。后端与 MCP 使用单独的 Python 环境。

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
python3.12 -m venv codex/.venv
codex/.venv/bin/python -m pip install -r codex/requirements-studio.txt
(cd web && npm ci && npm run build)
.venv/bin/python -m pytest -q tests
codex/.venv/bin/python codex/check_stdio.py
.venv/bin/python codex/check_api.py
codex/.venv/bin/python codex/check_render.py
.venv/bin/python codex/check_studio.py
```

这些命令使用临时数据和本机测试服务，不需要真实员工、生产令牌或模型权重。前端生成到 `web/dist`。在新机器运行完整网站，请接着阅读[部署指南](deploy/README.md)。仓库中的域名、目录和端口均为可替换示例，实际配置、私有素材、密码、数据库和模型权重应保存在仓库之外。

剪辑测试需要中文字体，Linux 可安装 Noto Sans CJK 或指定 `FY_FONT`。默认工作室集成测试以样片替代两次神经网络推理。完整安装后运行 `.venv/bin/python codex/check_studio.py --models`，即可用本机真实模型和临时站点验收两名模拟员工、五份来源、一次回传、重复保存和撤销授权。
