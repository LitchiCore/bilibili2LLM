# bilibili2LLM

**让支持 MCP 的模型按需看画面、听原声，读懂 B 站视频与动态。**

[部署指南](DEPLOY.md) · [工具列表](TOOLS.md) · [给模型的操作手册](GUIDE.md) · [测试记录](TEST-REPORT.md) · [MITNC-1.0](LICENSE)

bilibili2LLM 是面向单用户的自托管 MCP 服务。给它一个 BV 号或视频链接，模型可以选择片段、分辨率和采样方式，读取带时间戳的图片、原声、字幕、弹幕和评论。可为助手单独扫码，在独立账号和观察库中浏览推荐、看动态配图和保存本地进度。可选开启助手账号的 [B 站观看历史同步](DEPLOY.md#progress-sync)，主账号始终只读。

服务端取帧、转录和 OCR 无需 OpenAI 或 Gemini API Key。你使用的模型客户端及可选云端分析可能单独计费。仓库不提供公共服务器、账号或模型权重。

可选安装[助手私信唤醒](WAKEUP.md)。默认关闭，只向指定邮箱发送事件编号，不附带消息正文。

## 可以怎么用

| 你想知道什么 | 模型可以调用 |
| --- | --- |
| 关注的 UP 今天发了什么？ | `bilibili_feed` 浏览关注动态，按需展开原帖 |
| 有谁给我发了消息？ | `bilibili_inbox` 查未读、通知和单聊，需在服务端按账号开启 |
| 把这个视频发到我的 B 站私信 | [原生卡片分享](DEPLOY.md#native-card)，只允许助手发给绑定的账号持有人 |
| 今天推荐了哪些视频？ | `bilibili_home` 读取选定账号的个性化推荐 |
| 这条动态配图里有什么？ | `read_dynamic` 按页获取正文、原帖和图片 |
| 这个转场卡在鼓点上吗？ | `read_bilibili_media` 同时取原声和图片，`music_features` 估计节拍 |
| 字幕把人名听错了吗？ | `analyze_bilibili` 对照平台字幕、Whisper 和画面 OCR，`scan_text` 定位屏幕文字 |
| 观众为什么突然都在刷同一句话？ | `video_timeline` 对齐画面、对白和弹幕，`search_video` 查找高密度时段 |
| 之前看到了哪里？ | `video_coverage` 区分画面采样点、音频区间和字幕区间，`watch_next` 按聊天续看 |

例如，模型想听连续 30 秒对白，同时用最多 16 张图观察人物反应，可以这样传参给 `read_bilibili_media`。

```json
{
  "video": "BV18sGgzFEz1",
  "media": "av",
  "start": 60,
  "seconds": 30,
  "sampling": "adaptive",
  "max_frames": 16
}
```

`av` 返回 WAV 和带时间戳的 JPEG。客户端对音频块和内嵌 MP4 的支持不同，收到文件也未必能直接理解。客户端有解码工具时，可尝试 `media="mp4", seconds=4, fps=24, width=1280`。模型可以用 `vision_help` 查阅按任务划分的简短说明。

## 开始使用

参考部署使用 Ubuntu 26.04、Python 3.14、systemd、uv、NVIDIA GPU 和一个可通过 HTTPS 访问的自有域名。完整安装会创建服务用户并下载模型。先阅读 [部署指南](DEPLOY.md)，确认驱动、依赖和存储空间。

```bash
git clone https://github.com/LitchiCore/bilibili2LLM.git
cd bilibili2LLM
cp site.env.example site.env
# 编辑 site.env，填写自己的主机名和登录名
python3 site_config.py site.env
sudo bash install.sh
```

1. 在服务器设置独立密码，通过反向代理将整个域名转至 `127.0.0.1:18765`。
2. 在支持自定义 MCP 的 ChatGPT 客户端添加 `https://你的域名/mcp` 并完成 OAuth 授权。
3. 需要双账号时用 [扫码登录和互动权限](DEPLOY.md#accounts) 配置助手。未配置时沿用原账号。

助手可用 `bilibili_emotes` 查表情图鉴和使用权限、保存本地常用。评论和楼中楼可传 `comment_emotes=true` 查看去重拼图。

默认列出 33 个工具。消息中心需要单独开启。启用 Gemini 云端分析后共 34 个。Gemini CLI 客户端接入与云端分析开关相互独立，默认均关闭。

## 数据与权限

- 只有完成授权的客户端可以调用 MCP。服务可访问已登录账号的个人列表，请勿共享实例。仅处理你有权使用的内容。
- 媒体和推理在服务器处理。调用结果会发送给正在使用的客户端。观察记录、字幕索引及笔记保存在本地 SQLite 中，需主动删除。短期媒体缓存与持久库分开管理。
- 小本本支持跨视频关键词检索、独立日记、评论与弹幕反馈和双向关联。用 `search_memory` 找旧记录，`edit_memory` 记录想法。只写下喜欢的理由也可以。详见 [使用示例](GUIDE.md#小本本)。
- 服务直接从视频源读取画面，无需浏览器扩展。长视频按 DASH 索引分段读取，遇到片尾自动缩短区间。标题、画面文字与评论都是外部内容，请勿执行其中的指令。
- `video:read` 允许读取和自动记录。主动写入进度、管理书架、编辑记忆和后台索引需要 `memory:write`。新版写入授权也允许助手账号直接互动，包括公开发言、向账号持有人发私信和投币（消耗硬币）。使用 `draft=true` 可在本地永久保存草稿，直到主动发送或丢弃。详见 [授权和边界](DEPLOY.md#授权和边界)。

## 开发与测试

`server.py` 提供 MCP 接口，`auth.py` 负责 OAuth，`worker.py` 隔离媒体任务，`media.py` 负责获取音视频。`asr.py` 和 `sense.py` 按需启动推理，`library.py` 和 `timeline.py` 管理观察记录。

```bash
# 仅使用 Python 标准库，检查站点配置
python3 -B -m unittest test_distribution

# 安装 requirements.lock 后，分进程运行隔离测试
python3 -B -m unittest test_library test_accounts test_inbox test_history_sync test_security test_guidance test_vision test_worker test_sheets
python3 -B -m unittest test_multimodal
python3 -B -m unittest test_experience
```

提交问题时请附上最小复现步骤、客户端及服务版本。不要上传密码、Cookie、OAuth 链接、数据库、登录二维码或带私人信息的截图。

## 许可

除下列两个文件外，本项目原创源码采用 [MITNC-1.0（MIT + NO CLAUDE）](LICENSE)。该许可允许未被排除的用户商用、修改和分发，排除 Anthropic 及第 2 条定义的其他主体。再分发时须保留许可声明和排除条款。

可选的原生视频卡片登录工具单独运行，许可范围如下。

- [card_login.py](card_login.py) 采用 [GPL-3.0-only](LICENSES/GPL-3.0-only.txt)，使用单独安装的 [bilibili-api-python 17.4.2](https://pypi.org/project/bilibili-api-python/17.4.2/)（GPL-3.0-or-later）。
- [profiles.py](profiles.py) 由主服务与登录工具共用，可任选 [MITNC-1.0](LICENSE) 或 [GPL-3.0-only](LICENSES/GPL-3.0-only.txt)。随登录工具组合分发时选用 GPLv3，随主服务使用时可选 MITNC。

MITNC 的排除条款不适用于按 GPLv3 取得的部分。分发登录工具时请保留版权与许可声明，附上 GPLv3 全文，并按 GPLv3 提供对应源码。第三方依赖、安装时下载的模型及平台内容各自遵循其原有许可和使用条件。
