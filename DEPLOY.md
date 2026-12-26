# 部署 bilibili2LLM

一个实例对应一位使用者。MCP 客户端可以读取授权范围内的结果，包括个人列表和观察记录。请只向自己信任的客户端授权。请勿把实例当作公共解析接口。

## 1. 准备环境

完整安装以 Ubuntu 26.04、systemd、Python 3.14、uv、curl、tar、bzip2、NVIDIA 驱动及 CUDA 12 运行时和 cuBLAS 为目标。服务器需要访问 B 站、GitHub 和 Hugging Face。参考环境使用 RTX 3070。安装脚本会下载多个模型，请预留磁盘空间和网络流量。未验证纯 CPU 安装。

从可信源码目录执行，避免直接在 `/opt/bilibili2LLM` 内运行。先阅读 [install.sh](install.sh)、[deploy.sh](deploy.sh) 和三个模型安装脚本。确保 root 的 PATH 中可以找到 uv。

```bash
cp site.env.example site.env
# 用编辑器填写自有域名和单用户登录名，再校验配置
python3 site_config.py site.env
sudo bash install.sh
```

`site.env` 只接受下面两个键。域名为小写 DNS 主机名，不带协议、端口或路径。示例中的保留域名会被校验器拒绝。

```dotenv
B2L_HOST=mcp.example.invalid
B2L_OWNER=owner
```

首次安装会把配置复制到 `/etc/vision/site.env`，后续安装保留该文件。修改时直接编辑服务器上的副本，运行 `sudo python3 site_config.py /etc/vision/site.env` 后重启 API。更改身份或域名前先用 admin.py revoke 撤销旧凭据，修改后重新连接。

安装脚本创建无登录的服务用户，按三个依赖锁安装，注册 systemd 单元并启用开机自启。FFmpeg 由 imageio-ffmpeg 提供。内部用户、路径和变量保留 vision 前缀以兼容已有数据。

## 2. 设置密码并连接客户端

首次安装生成独立密码及 Argon2 哈希。使用 `sudo cat /etc/vision/owner` 在私密终端查看初始密码，保存到密码管理器后移除引导副本。也可在安装目录运行 `sudo .venv/bin/python admin.py password` 更改密码并移除引导副本。不要复用 SSH、B 站或客户端账号的密码。

将自有域名通过 HTTPS 反向代理或 Cloudflare Tunnel 转发至 `http://127.0.0.1:18765`。代理整个域名，保留原 Host，并由可信代理设置 X-Forwarded-Proto。不要缓存 OAuth 或 MCP 响应，也不要记录请求体、查询参数和身份头。API 仅监听回环地址，媒体服务通过 Unix 套接字通信。限流及排队按单进程设计。

```bash
# 将下方占位符换成自己的域名
BASE=https://mcp.example.invalid
curl -fsS "$BASE/.well-known/oauth-authorization-server"
curl -i "$BASE/mcp"  # 未携带令牌应返回 401
```

在支持自定义 MCP 的 ChatGPT 客户端填写 `https://你的域名/mcp`，选择 OAuth 和 CIMD。在自己的域名核对授权范围并使用 B2L_OWNER 和独立密码登录。只读用 video:read，主动编辑记忆和建立索引另需 memory:write。更新工具参数后在客户端刷新工具。客户端必须匹配 [auth.py](auth.py) 中配置的身份和回调。

<a id="accounts"></a>

## 3. 扫码登录和互动权限

公开内容可先尝试匿名读取。个人列表和部分媒体需要本人有权使用的账号。在 Windows 安装 Python、Tk、Pillow 和 OpenSSH，事先通过正常 SSH 登录核实服务器主机密钥、配置 SSH 别名和密钥登录。

```powershell
pythonw login.pyw my-ssh-alias owner
pythonw login.pyw my-ssh-alias assistant
```

登录窗口临时请求远程 sudo 密码。确认目标主机后用 B 站 App 扫码，登录完成后会话写入服务器 `/var/lib/vision-media/session`。凭据过期时重新登录。先完成 owner 登录，再用另一个账号扫码 assistant。后者单独保存于 `/var/lib/vision-media/session-assistant.json`。服务器核对两个账号的 UID，拒绝相同账号。助手未登录时不会改用主账号。

单账号安装默认 owner。双账号可在 `/etc/vision/features.env` 中设置 `B2L_DEFAULT_ACCOUNT=assistant`，重启 bilibili2LLM-api 后刷新客户端工具。相关工具可用 account 显式选定账号。两套登录、推荐、缓存、观察库和续看位置分别保存。同一 OAuth 用户可以选择两者，请勿授权给其他人。

### 助手表情图鉴

中文拼图标签优先使用 Ubuntu 的 `fonts-noto-cjk`。助手扫码后首次调用 `bilibili_emotes` 初始化资料库。媒体进程每 12 小时检查目录变化，按包版本和权限更新。空闲时每 120 秒补充至多 48 个未索引包的文字和图片地址，失败后等 30 分钟。不会预下载全库图片。使用的是 B 站评论表情接口，字段可能随平台变化，可参考[社区接口说明](https://lxb007981.github.io/bilibili-API-collect/emoji/list.html)。

目录和本地常用列表随助手 UID 隔离，保存在 `/var/lib/vision-media/emotes-assistant-<UID>.sqlite3`，备份时一并保护。预览图按需缓存在 `/var/cache/vision-media/emotes/`，上限 64 MiB，保留 30 天。使用 `sudo .venv/bin/python check.py --public --emotes` 验收搜索、图鉴、评论与楼中楼，测试不改助手偏好。

### 消息和关注动态

`bilibili_feed` 通过现有个人列表权限读取关注动态。`bilibili_inbox` 默认关闭，在 `/etc/vision/features.env` 增加 `B2L_INBOX_ACCOUNTS=assistant,owner` 开放两个账号，或只填其中一个。重启 API 服务并在客户端刷新工具。删除该配置并重启即可关闭。两个新工具都默认 assistant，主账号显式传 owner。未登录不会切换到另一账号。

该开关对本站已持有完整互动授权的 ChatGPT 连接立即生效，包含读取指定账号收发的单聊正文。不要在共享服务启用。旧只读授权、旧版笔记授权和 Gemini CLI 不能读消息。查询不调用发信或已读回执接口，服务端不缓存查询结果，模型客户端可能保留对话。系统通知只列标题和时间，关注者按最近关注排序。B 站可能调整未读标识、分页和可见范围。

如需定期检测持有人发给助手的新单聊，参见[私信唤醒安装与停用](WAKEUP.md)。新安装默认不启用定时器，SMTP 与 Gmail 触发任务独立配置。限额默认每滚动小时 12 次、每滚动 24 小时 60 次，失败重试占用额度。

接口参考包括社区整理的[通知查询](https://github.com/xrr2016/bilibili-API-collect-backup/blob/master/docs/message/msg.md)与[私信会话和历史](https://github.com/xrr2016/bilibili-API-collect-backup/blob/master/docs/message/private_msg.md)。

<a id="progress-sync"></a>
### 助手观看历史同步

默认关闭。本人接受助手账号写入 B 站历史后，在 `/etc/vision/features.env` 增加 `B2L_SYNC_HISTORY=1` 并重启 `bilibili2LLM-api`，随后在客户端刷新工具。删除该行并重启即可停用。此设置对已有完整互动授权的 ChatGPT 连接生效。主账号、普通只读凭据、旧版笔记授权、Gemini CLI 和可选云端分析均不参与。

- 前台音频或音画的成功响应发出后，按 WAV 实际长度保存片段终点。使用 [B 站历史进度接口](https://github.com/felix-huzongkai/bilibili-API-collect-fork/blob/master/docs/video/report.md) 传 aid、对应分 P 的 cid、整数秒 progress 和 CSRF，片尾为 -1。无逐秒播放遥测，不发送心跳、累计时长或播放量请求。片段交付不能证明客户端解码、逐秒播放或模型理解。预览和测试传 `sync_bili=false`，自带 check.py 默认这样做。
- 仅抽帧、元数据、封面、后台任务和本地手动书签不上报。原始 MP4 交付后返回一次性 receipt，有效期 30 分钟。播放端实际观看后可用 `report_progress` 确认该分 P、该片段内的停止位置。没有确认就不写入。不会批量补传已有书签。
- API 进程在助手观察库保留每个 BV 和分 P 的最新同步目标，单个后台任务按顺序交给媒体进程，由后者验证账号并访问 B 站。默认相同或更早的秒数不重复发送。回看细节用 playback="review"，保留观察证据，不移动本地书签和聊天游标，不上报、不预取。默认 auto 的自动书签只前进。明确二刷时用 playback="rewatch" 并指定 start，允许助手从已完成状态再次同步新位置。普通回看不能重置已完成记录。服务重启会继续未发送项，发送结果不明时只回读。停用期间队列保留。外部客户端更改历史或清空记录不会重置本地去重状态。
- 用 `viewing_progress` 查询本地 position 与独立的 sync。前台返回 after_delivery 只代表交付后检查。queued/rewatch_queued/sending 为待处理，verified 为平台近期历史中的 BV、分 P、cid 和位置一致，ahead 表示平台进度更靠前。failed/unverified 检查 sync.recent_failures、登录状态和 `my_bilibili(kind="history")`。历史回读只检查最新 30 项，平台延迟可导致未确认。保留最近 200 条失败摘要，每条视频展示最近 3 条，服务日志不写凭据或私信。

<a id="native-card"></a>

### 原生视频卡片

登录工具作为独立进程运行。打包分发时，请将 `card_login.py`、`profiles.py` 的 GPLv3 版本和 [GPLv3 全文](LICENSES/GPL-3.0-only.txt) 一起保留。主服务不需要导入扫码辅助库。详见[文件许可范围](README.md#许可)。

这是可选的助手客户端会话。先完成助手和主账号的网页登录。若从老版本升级，请把 requirements.lock 新增的 grpcio 和 protobuf 安装到服务端 .venv，并部署 card_im.py、card_login.py、video_card_pb2.py 等本版源码。在服务端单独安装扫码辅助库，避免改动服务的其他依赖。

```bash
cd /opt/bilibili2LLM
sudo uv pip install --python .venv/bin/python --target .card-login-libs bilibili-api-python==17.4.2
```

Windows 上运行 `pythonw login.pyw my-ssh-alias assistant-card`，用助手账号扫码确认 TV 端登录。扫码脚本只接受与现有助手 UID 相符的会话，单独存入 `/var/lib/vision-media/assistant-im.json`，文件权限 0600。避免复制该文件或公开二维码。凭据到期或被撤销后重新扫码，不影响已有网页会话。若停用私信，配置 `B2L_AUTO_DM_OWNER=0` 并重启媒体服务。可在 B 站设备管理中注销该 TV 登录。

普通文字仍走网页接口，原生卡片用客户端 gRPC 接口，出站需要可以通过 TLS 连接 grpc.biliapi.net 的 443 端口。仅使用绑定的持有人作收件人。登录库仅在扫码时加载。接口可能随平台更新而变化，协议参考[私信消息类型](https://github.com/Yamada-Ryo4/bilibili-api-collect/blob/master/docs/message/private_msg_content.md)和[客户端分享调用](https://github.com/bggRGjQaUbCoE/PiliPlus/blob/72422c23d816e7d0b227f43f8917b04a1e2c2dd2/lib/utils/request_utils.dart)。修改 video_card.proto 后可在开发环境运行 `python -m grpc_tools.protoc -I. --python_out=. video_card.proto` 重新生成模块，本版使用 grpcio-tools 1.86.1。

### 助手互动

新版 `memory:write` 授权页会明确列出对外互动能力。只有在该页完成授权的连接才能直接发送。旧授权刷新后仍然保留原权限。若 ChatGPT 提示连接过期，请在设置中的插件详情页找到原账号，选择「重新连接」，在本人域名核对权限后登录。更新工具后点「刷新工具」。B 站扫码仅用于恢复 B 站登录。

- `bilibili_interact` 限助手账号，默认直接执行。支持评论、回复、弹幕、动态、点赞、投币、收藏、关注、收藏夹和稍后再看。`dm_owner` 只发给绑定的账号持有人。请遵守平台规则，仅在你授权的范围内使用。
- 直接互动沿用原账号和权限。传 `draft=true` 时只存本地，待发草稿无期限，按 `interaction_drafts` 返回的 `next_offset` 翻页。发送或丢弃须指定 ID。旧审核工具和本地审核脚本已移除，旧调用不会转为直接发送。
- 草稿库沿用 `/var/lib/vision-media/review.sqlite`。原 `pending` 保留为草稿，已过期或已处理记录不恢复。访问时清理超过 30 天的非待发记录。发送结果不明时先核实，勿重复发送。
- 小本本复用 API 账号各自的 SQLite 库，首次启动自动为已有主观笔记建立 FTS5 trigram 索引。短词或 SQLite 缺少该分词器时用子串匹配。日记与反馈也在本地持久保存。升级时一起更新 `memories.py` 和 `library.py`。工具列表变化后刷新客户端。
- `video_shelf` 默认只保存本地记录。助手使用 `save` 并显式指定 `sync_bili=true` 时才同步到平台稍后再看。观看历史由独立配置决定。
- `unknown` 表示结果未知，核对平台记录后再决定是否继续。私信视频卡片已发送、附言失败时，只补文字。

可在 `/etc/vision/interactions.env` 中调整以下默认值，修改后重启 bilibili2LLM-media。各开关可设为 0，投币预算为 0 时拒绝投币。

```ini
B2L_DAILY_COIN_LIMIT=2
B2L_DIRECT_PUBLIC_POSTS=1
B2L_AUTO_DM_OWNER=1
B2L_DIRECT_LIGHT_ACTIONS=1
```

每次投币 1 枚，按最近 24 小时统计，发送中及结果未知也占预算。预取默认关闭，可在 `/etc/vision/features.env` 设置 `B2L_PREFETCH=local` 仅复用本地缓存，或 `B2L_PREFETCH=1` 同时启用长视频网络预取，重启 API 后生效。20 分钟内的短视频按相同参数在本地准备下一段 av/audio，仅复用现有源文件，忙时跳过，4 秒超时。长视频使用 DASH 分段预取。两者均不更新书签、覆盖记录、聊天游标或远端历史。首页拼图建议安装 Noto Sans CJK，保留最近 20 批快照。

## 授权和边界

- OAuthLib 授权码流程，固定 ChatGPT CIMD 和精确回调 https://chatgpt.com/connector_platform_oauth_redirect ，S256 PKCE、state、iss、单次防伪表单、同源检查及 Secure/HttpOnly Cookie。无注册、动态注册或任意回调。只接受本服务资源，必须含 video:read，可选 memory:write。发现地址为 /.well-known/oauth-authorization-server、/.well-known/oauth-protected-resource 和 /.well-known/oauth-protected-resource/mcp。无有效令牌的 /mcp 返回 401 与 WWW-Authenticate。
- 授权码 90 秒、访问令牌 15 分钟、刷新令牌每次更新后有效 30 天。SQLite 记录令牌摘要与发行者、受众、用户、客户端和范围。旧刷新令牌不能再次使用。所有授权由本机管理员集中撤销。服务不提供公开用户管理。连接了本人账号的客户端可以读取本人 B 站会话可访问的视频，请勿共享登录或将插件授权给他人。
- 每分钟全局 8 次登录提交、各 40 次授权和令牌请求、180 次已认证 MCP 请求。工具调用另按每分钟轻量 90 次、媒体 60 次分别计数。轻量池并行 3 个，重媒体串行且最多 8 个排队，最多 20 个不同任务，等待上限 20 秒。相同媒体工作请求合并，跟随者返回 stats.coalesced。遇到限流可按 retry_after_ms 等待。工作进程上限 75 秒，请求时间坐标最多 864000 秒。超过 20 分钟或整轨超预算时优先读取 DASH 分段，需要可用的 sidx 和 HTTP 206。每次视频下载上限 180 MB，音频 48 MB。网络、版权、地区、账号和 B 站风控可能影响结果。
- 限制输入域名、重构 URL、限制 DNS 实际连接结果为公网、限定 443/8082、下载禁止自动重定向、FFmpeg 仅使用本地 MOV/MP4 输入。systemd 进一步限制私网、文件系统、能力、CPU 和内存。/var/cache/vision-media 按 BV、分 P 和会话版本隔离，包含选择的原始视频流（优先约 720p）、音频流、JPEG、平台数据、转写和请求结果。文件复用期 30 分钟，清理目标 2 GB，任务前后及空闲每两分钟检查；活跃写入会短时超过目标。观察历史与笔记独立保存在持久库。

## Gemini CLI 作为 MCP 客户端

预留配置默认关闭。需要时在 /etc/vision/features.env 增加独立一行 `BILIBILI2LLM_GEMINI_CLI=1` 并重启 bilibili2LLM-api。先将样例中的三处 `mcp.example.invalid` 替换为自己的域名，再将 [配置样例](gemini-mcp.example.json) 中的 mcpServers 条目合并到个人 ~/.gemini/settings.json。启动 Gemini CLI 后用 `/mcp auth bilibili2LLM` 在本机浏览器登录，回调固定为 http://localhost:18766/oauth/callback 。客户端需支持 S256 PKCE、resource 和固定回调。关闭开关并重启可立即拒绝该客户端的凭据。

该客户端仅可用 video:read，服务端限定为站内搜索、指定视频的媒体与分析、评论回复和帮助共 10 个工具。个人列表、动态、互动、记忆管理和云端代分析均不开放。用户向 Gemini 提交的工具结果受客户端数据与计费设置约束。另有独立的可选 Gemini 云端分析后端，见下文。[Gemini CLI MCP 文档](https://geminicli.com/docs/tools/mcp-server/)

## 本地语音识别

使用 Systran/faster-whisper-large-v3 的完整 FP16 权重，固定模型版本及 SHA-256 见 install-gpu.sh。推理依赖在 .gpu，cuDNN 9 随 gpu.lock 安装。bilibili2LLM-asr.socket 只接受本地 Unix 连接，按需启动 bilibili2LLM-asr@.service，单实例上限 52 秒，接收 16 kHz 单声道 PCM。推理进程断网，不读取 B 站会话和 OAuth 数据。模型加载和解码均在本机，推理使用 CUDA，结束自动释放显存。显卡故障返回 failed，可缩短片段重试，不会转发给 Gemini。平台轨道与本地推理均可能出错。更新工具定义后在 ChatGPT 设置的插件管理页刷新工具。

## 可选 Gemini 云端分析后端

仅在管理员配置启用后注册 `gemini_bilibili(video, start, seconds=30, focus="", include_video=True)`。该工具按需将 3–60 秒低码率小体积 MP4（或 MP3 音频 + 静帧）发送给 Google Gemini，专攻静态截图与文字转写无法传达的语气、唱腔、BGM 氛围、音效与音画卡点。不要为不应外传的视频启用。使用前核对 Google 项目的地区、模型可用性、数据政策和费用。

1. 将 gemini.env.example 复制为 /etc/vision/gemini.env，root:root，0600。设置 `GEMINI_API_KEY`、可用的 `GEMINI_MODEL`、`GEMINI_DAILY_CALLS` 及可选 `GEMINI_PROXY`（仅允许 `http://127.0.0.1:<port>` 本地代理）。另建 /etc/vision/features.env，内容为 `VISION_GEMINI=1`。密钥不放在 features.env。
2. 重启两项服务并刷新 ChatGPT 工具列表。仅显式使用 `gemini_bilibili` 会请求云端。UTC 每日默认 0 次，最高 50 次，失败请求也占次数，每次输出最多 4096 tokens。次数限制无法保证具体货币额度，请同时配置供应商预算提醒。关闭时将开关和次数设为 0，重启两项服务。
3. 未配置 `GEMINI_PROXY` 时直连指定 Google API 域名；配置 `GEMINI_PROXY` 时仅在 `gemini.describe()` 调用期间允许连接该本机回环代理端口，B 站流量始终保持直连与公网 DNS 校验。

## 运维与回滚

以下命令在安装完成后于服务器上执行。

```sh
cd /opt/bilibili2LLM
systemctl status bilibili2LLM-api bilibili2LLM-media bilibili2LLM-asr.socket
sudo journalctl -u bilibili2LLM-api -u bilibili2LLM-media -n 60 --no-pager
.venv/bin/python -m unittest -v test_security test_vision
sudo -u vision-media env VISION_GPU_TEST=1 .venv/bin/python -B -m unittest -v test_vision
sudo .venv/bin/python check.py --public --media --adaptive
```

双账号环境用 `--public --notebook` 检查记忆检索、帮助和工具目录。额外加 `--write` 可检查草稿分页，仅查询，不发送。用 `--experience` 检查推荐拼图、按编号打开视频、书架、音画预设及续看上下文。`--media` 也验证 4 秒两帧的完整音轨和显式分页。测试不发送平台互动。

双账号配置完成后可加 `--accounts` 验证两侧登录、默认推荐、公开动态配图、长视频分段和本地进度。测试会在助手观察库留下样本位置，不会发送互动请求。

check.py 交互输入独立密码，真实调用 B 站并执行两次授权。不要频繁运行以免触发全局限流。日志不应记录请求体、Cookie、原始授权 URL 或令牌。故障时按顺序检查 DNS、发现端点、MCP 401、systemd、工作进程权限及 B 站会话。502 优先查隧道和本地端口。403 检查同源、登录表单是否过期。429 等待一个限流窗口。

运行 `sudo .venv/bin/python admin.py` 后接单个动作。password 交互修改密码并撤销全部授权，请同步更新私密笔记。revoke 撤销所有会话，需重新连接。clear 清除结果缓存。logout --account assistant 或 logout --account owner 清除指定的本地 B 站会话和共享短期缓存，如需在平台撤销请同时管理 B 站登录设备。这些操作会短暂重启对应服务。

回滚版本时还原旧源码和 requirements.lock 再安装。完整下线仅移除本应用对应的反向代理路由及子域名 DNS，随后执行 `sudo systemctl disable --now bilibili2LLM-api bilibili2LLM-media bilibili2LLM-asr.socket bilibili2LLM-sense.socket`。切勿停用共用 cloudflared。密钥、会话、令牌数据库和缓存均不得提交仓库。


## 时间轴与续看

参见 [ChatGPT 手册](GUIDE.md) 的 timeline 章节。video_timeline、video_coverage 和 watch_next 沿用 video:read。服务启动时自动创建 library.sqlite 的 chat_resume 表，按会话、BV 和分 P 保存最近 2048 个位置。优先读取请求元数据 openai/conversationId 或 openai/session 的摘要，缺失时由客户端回传 continuation.cursor。旧账号级游标不再使用。忘记视频时级联删除。旧记录不反推续看位置。采集使用原有媒体工作进程，默认不触发，不使用 Gemini。
