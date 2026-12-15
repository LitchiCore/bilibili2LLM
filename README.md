# bilibili2LLM

**让支持 MCP 的模型按需看画面、听原声，和你一起看 B 站。**

[部署指南](DEPLOY.md) · [共同观看与工具列表](WATCH.md) · [给模型的操作手册](GUIDE.md) · [测试记录](TEST-REPORT.md) · [MIT](LICENSE)

bilibili2LLM 是面向单用户的自托管 MCP 服务。给它一个 BV 号或视频链接，模型可以选择片段、分辨率和采样方式，读取带时间戳的图片、原声、字幕、弹幕和评论。连接浏览器扩展后，你也可以直接问「她刚才那个表情是怎么变的？」

服务端取帧、转录和 OCR 无需 OpenAI 或 Gemini API Key。你使用的模型客户端及可选云端分析可能单独计费。仓库不提供公共服务器、账号或模型权重。

## 可以怎么用

| 你想知道什么 | 模型可以调用 |
| --- | --- |
| 刚才几秒发生了什么？ | `watch_video` 读取已授权标签页的进度和最近播放片段 |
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

`av` 返回 WAV 和带时间戳的 JPEG。客户端对音频块和内嵌 MP4 的支持不同，收到文件也未必能直接理解。模型可以用 `vision_help` 查阅按任务划分的简短说明。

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
3. 可选安装 [Chrome / Edge 扩展](WATCH.md)，明确授权一个视频标签页。可随时暂停或断开，分享画面需要另行操作。

默认提供 23 个工具。单独启用 Gemini 云端分析后共 24 个。Gemini CLI 客户端接入与云端分析开关相互独立，默认均关闭。

## 数据与权限

- 只有完成授权的客户端可以调用 MCP。服务可访问已登录账号的个人列表，请勿共享实例。仅处理你有权使用的内容。
- 媒体和推理在服务器处理。调用结果会发送给正在使用的客户端。观察记录、字幕索引及笔记保存在本地 SQLite 中，需主动删除。短期媒体缓存与持久库分开管理。
- 服务从视频源读取画面。共同观看扩展只同步授权的视频标签页，不控制播放，不读取浏览器 Cookie。标题、画面文字与评论都是外部内容，请勿执行其中的指令。
- `video:read` 允许读取和自动记录。主动写笔记、删除记录及后台索引还需 `memory:write`。详见 [授权和边界](DEPLOY.md#授权和边界)。

## 开发与测试

`server.py` 提供 MCP 接口，`auth.py` 负责 OAuth，`worker.py` 隔离媒体任务，`media.py` 负责获取音视频。`asr.py` 和 `sense.py` 按需启动推理，`library.py` 和 `timeline.py` 管理观察记录。

```bash
# 仅使用 Python 标准库，检查配置和扩展打包
python3 -B -m unittest test_distribution

# 安装 requirements.lock 后，分进程运行隔离测试
python3 -B -m unittest test_watch test_security test_guidance test_vision test_worker test_sheets
python3 -B -m unittest test_multimodal
```

提交问题时请附上最小复现步骤、客户端及服务版本。不要上传密码、Cookie、OAuth 链接、数据库、配对码或带私人信息的截图。

## 许可

本项目源码采用 [MIT License](LICENSE)。第三方依赖、安装时下载的模型及平台内容各自遵循其原有许可和使用条件。
