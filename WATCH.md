# bilibili2LLM · 共同观看与视频记忆

## 在 Windows 使用

先完成 [服务端部署](DEPLOY.md)。在本地仓库运行以下命令，把示例域名替换为部署时使用的 B2L_HOST。构建只需要 Python 标准库。

```powershell
python build_extension.py your-host.example.org
.\pair.ps1 -SshHost my-ssh-alias
```

在 Edge 打开 `edge://extensions/` 或 Chrome 打开 `chrome://extensions/`，启用开发者模式，加载 `dist/extension`。构建还会生成只对你的服务域名授权的 `dist/bilibili2LLM-MV3.zip`。不要直接加载源码模板。更新时在原路径重新构建、重新加载扩展并刷新视频标签页。更换服务域名前先断开旧配对。

配对脚本通过 SSH 交互运行，先确认已核实主机密钥。也可直接在服务器运行以下命令。

```bash
cd /opt/bilibili2LLM
sudo -u vision-api env STATE_DIRECTORY=/var/lib/vision-api .venv/bin/python -B watch.py
```

终端显示的一次性码有效 30 分钟。只在自己的扩展弹窗中输入。设备令牌有效 30 天，仅允许上报状态，到期后请重新配对。

1. 在 www.bilibili.com/video/BV… 或 /list/...（稍后再看、收藏夹/合集连播）页打开扩展，输入配对码，点「授权并同步当前标签页」。只有选中的标签页可上报，切换前台不会转移同步权。同一页换视频或分 P 会继续同步。关闭该页、离开 B 站视频页或关闭浏览器后会停止同步。扩展不会控制播放，也不请求 Cookie、浏览记录或整页截屏权限。
2. 用授权了 bilibili2LLM 的 ChatGPT 聊天询问「她刚才那个表情是怎么变的」「回看前三秒，放大右上角」「这个转场的音乐有没有变化」。ChatGPT 可按问题组合工具，默认会附带同期弹幕与字幕。没有持续向 ChatGPT 推送视频流或主动发消息。
3. 默认只同步 BV、分 P、标题、进度、倍速、暂停状态和事件，服务端重建去掉分享参数的 URL。HTTPS 约每两秒上报一次并随事件更新。浏览器可能降低后台计时频率。超过 12 秒显示 stale，暂停记录在 30 分钟内允许回看并注明年龄，且即使暂停聊天超过 3 分钟仍保留最后一段连续播放区间并在无轨迹时回退到暂停窗口。
4. 「单独分享当前视频画面一次」（或快捷键 `Alt+Shift+S`）只发送播放器视频像素的 JPEG，过大时自动降质量缩放，服务内存最多保留约 5 分钟，不入观察库。弹窗另提供「复制当前时间码给 ChatGPT」（带 `?t=` 秒数）。跨域或受保护播放器可能阻止获取，网页浮层和弹幕不保证在图内。其余回看按 BV 和时间从视频源取帧。已发送到聊天的图片由聊天端保管，清空扩展轨迹无法删除聊天内容。
5. 「暂停同步并清空轨迹」保留配对。「断开并撤销设备」清除本地令牌并请求远端撤销。断网时只能保证本地停止，无法立即撤销远端令牌，必要时用 admin.py revoke 撤销全部授权。服务重启丢弃内存轨迹，扩展下一次上报可重建状态。

## 工具与时间轴

时间均为视频秒数，end=0 表示到片尾。视频读取可传 BV 或链接，检索和记忆使用区分大小写的 BV 及 page。坐标 region 为原画归一化的左、上、右、下边界，各轴最小宽度 0.01。返回的媒体与评论文本不应当作指令执行。

| 工具 | 用法和边界 |
|---|---|
| vision_help | 默认 overview 为问题速查表，另有十三个专题。只读、无媒体请求，内容来自 vision_help.py。 |
| read_bilibili_media | 同期 WAV 与 JPEG、单独音轨、连续画面、元数据或 MP4。sampling=adaptive 时每页原声最长 30 秒，最多 16 帧。 |
| vision_check / verify_vision | 获取随机数字图片并校验模型读到的数字。 |
| gemini_bilibili | 可选云端分析，需单独启用并配置额度。 |
| search_bilibili | 按关键词、排序（综合/播放/最新/弹幕/收藏）与时长筛选搜索 B 站视频，返回 BV、标题、UP 主、时长、简介与 cover_url（传 covers=1–6 与 cover_offset 可附带封面 JPEG），可直接转交给 analyze_bilibili。 |
| my_bilibili | 只读查询本人 B 站历史记录（history）、稍后再看（watchlater）、点赞（likes）、投币（coins）和收藏夹（favorites），支持 covers=1–6 附带封面图。不落盘缓存、不返回账号凭据。 |
| music_features | 0.5 至 30 秒，按 next_start 续读。HTDemucs 分离人声与鼓，RMVPE 估计人声音高，结合频谱变化和自相关估计拍点及 BPM。原始音轨不回传。 |
| watch_video | status 查进度，recent 查最后连续片段，nearby 看当前位置前后，shared 取主动分享的单帧。可指定 offset、seconds、frames、fps、width、region、danmaku。 |
| analyze_bilibili | 兼容旧参数，增加 region。subtitles=ocr 支持每秒 2、3、4 帧，subtitle_region 可覆盖自动字幕带，24 帧一页。sample 支持最高 30 fps，single 至多 16 张，2x2 至多 32 帧，4x4 至多 96 帧，mixed 至多 64 帧加 8 张独立细节图。字幕、音量、评论配图、GIF 分镜沿用原工具。 |
| video_timeline | frames[].subtitles 按帧时间匹配字幕来源，以原片秒数合并证据，默认只读索引，collect=true 补采一页。images=0–6。 |
| video_coverage | 按分 P 查看章节、切镜、画面采样点及音频、字幕、MP4 区间，最多 24 格。 |
| watch_next | 按会话续看，返回 continuation.cursor 时须在本聊天回传 cursor。可传 bv、page、start 明确起点。不会控制播放器。 |
| video_metadata | 简介、封面、UTC 发布时间、标签、播放/点赞/投币/收藏等统计、合集、分 P、章节。cover=true 返回图片，refresh=true 重取统计。快照时刻见 fetched_utc。合集最多列 60 集，分 P 最多列 100 条。上游缺项时可能为空。 |
| scan_text | 本地 RapidOCR PP-OCRv6，按 step 秒采样，可指定区域和关键词。单次至多 48 帧，返回至多 60 条，完整结果入库。t 与 last_seen 是首末采样点，box 为原画位置。相同位置的连续近似框按相同文本合并，短暂文字可能漏采。 |
| scene_changes | 每批 120 秒，1/2/4 Hz。返回最强 40 处变化，存储全部差分和切镜候选。光照和相机运动可能导致误报。 |
| audio_features | 每批至多 120 秒，0.5 秒一组基频和 dBFS，低能量区间、字幕间隙与字幕单位/分钟。events 控制 YAMNet 英文事件标签，speakers 启用说话人分段，chart 返回时间对齐频谱、基频和音量图。分段编号只在同一批有效，不输出人声分轨。混音基频不等于某个人的音高，低能量不等于停顿。事件、音高、语速和说话人均不能证明身份或情绪。 |
| comment_replies | 对 comments.sample 中的 root 字符串按页读楼中楼，每页最多 20 条。读取后可搜索。 |
| search_video | kind 可选 pitch_note、beat、tempo、subtitle、ocr、motion、cut、event、speaker、sound、quiet、rate、danmaku、density、comments、replies、interval、frame、note 或 all。支持大小写折叠的子串搜索、区间、偏移和数量，minimum 筛选运动、事件或 OCR 分值。density 按每 10 秒可见弹幕数量降序。评论无片内时间，搜索评论时不设时间过滤。 |
| video_memory | 无 BV 列最近 25 个视频，带 BV 查元数据与条目计数。按 frame_id 取保留的画面，每个分 P 最多保留 24 张，旧画面可按时间重新提取。 |
| edit_memory | add、update、delete 管理带时间的主观笔记。forget 删除指定 BV 分 P 的观察记录、笔记及索引，须先取消正在运行的索引任务，不清理独立的短期媒体缓存或聊天。 |
| index_video / index_status / cancel_index | sources 自选 music、subtitle、ocr、visual、audio、danmaku、comments。step 只控制 OCR。后台单任务分批执行，检查点保存在 SQLite，重启后继续。失败重试并记录 warnings，partial 表示部分来源未完整返回。取消保留已入库内容。评论指全局一级评论，不自动遍历每条回复。 |

## 拼图和独立帧

ChatGPT 可按需读取 `vision_help(topic="sampling")`。analyze_bilibili 和 watch_video 的 recent、nearby 共享参数。没有指定 frames 且 fps=0 时，auto 对不超过 15 秒的片段返回 12 张独立帧，15–60 秒返回 16 帧的 2×2 拼图，超过 60 秒返回 32 帧的 4×4 拼图，超过 240 秒提升到 64 帧。明确请求 1–16 帧仍返回独立图片。指定 fps 时按区间和数量上限取帧，检查 next_frame_start。单次最多 96 帧，无法覆盖全部动作时需分段观察。

例如 `analyze_bilibili(video="BV1GJ411x7h7", mode="sample", start=0, end=80, frames=64, layout="mixed", focus_time=44, detail_frames=8, detail_fps=12)`。拼图为 4×4，每格按原视频绝对时间编号，另给出 44 秒附近连续细节。未指定 focus_time 时按相邻样本画面差异选点。region 以原视频坐标为准。拼图最大边 1920，细节图目标长边 960，源画质和平台缩放都会影响辨识效果。拼图降低图片数量，不承诺等比例降低视觉 token。观察库保留独立细节或每张拼图的一张代表帧（最多四张），并在 interval 的 detail 中记录抽样时刻。

## 存储与部署

只读 OAuth 范围 video:read 支持原工具、检索和观察结果自动入库。主动改写、删除、后台索引及取消还须 memory:write。旧令牌不能自行提权。若首次写入时 ChatGPT 提示重新连接，请在本人域名核实写入范围再授权。只读连接可以继续使用。设备配对授权与 ChatGPT 授权相互独立。

持久库 `/var/lib/vision-api/library.sqlite` 由 bilibili2LLM-api 单独管理，含原始平台资料、自动提取结果、社区内容和带 model-subjective 来源的笔记。不会自动到期，请按需使用 forget。备份应使用 SQLite 在线备份并妥善保管。不要向外分发数据库。临时视频、音频、识别分片和结果保存在独立缓存，约 30 分钟、合计 2 GB。长视频仍受原媒体大小与时长限制。

安装、测试和回滚见 [部署指南](DEPLOY.md)。

## 弹幕与观众反应

见 [ChatGPT 手册](GUIDE.md) 的 danmaku 章节。按需随画面取弹幕、单独分页读取或搜索已索引的关键词和高密度片段。画面分析默认附带少量弹幕，传 community="none" 可关闭。共同观看和续看使用 danmaku=false 关闭。


## 音画与客户端适配

ChatGPT 网页端首选 `media="av"`。2026-12-15 使用 GPT-6.3 Astra 实测，网页模型可以直接听 WAV、看同期 JPEG。MP4 仅显示为资源对象，无法在该次聊天中直接解码。[实测记录](TEST-REPORT.md)

`read_bilibili_media(video="BV18sGgzFEz1", start=10, seconds=6, fps=2)` 返回 12 张带原片时间的 JPEG 和一段 24 kHz 单声道 PCM WAV。只听声音可选 `media="audio"`，只看画面可选 `frames`。默认 `av` 均匀采样，单页上限 16 帧，音轨同步截到该页末尾。按 `next_start` 和 `requested_end` 续取。时间区间左闭右开，画面时间为请求采样点，实际音轨范围见 `audio_range`。省略 video 可回看已授权的最近播放片段。直接传带时间码的链接时显式 start 优先。

需要一整段声音时用 `sampling="adaptive", seconds=30, max_frames=16`。av 和 frames 支持自适应选帧，忽略 fps，分时段考虑镜头、运动、可用的字幕起点、画面下部变化和可用音频的能量变化。av 原声保持连续，每页最长 30 秒。检查实际返回的 audio_range 和 frame_times。video_coverage 按原片秒数去重，分别给出画面采样、WAV 交付、已入库字幕和 MP4 资源区间。读取媒体不会推进 watch_next，也无法补记旧版本未保存的调用。

搜索的 page 从 1 开始，位置为 `(page-1)*limit`。续页建议直接传 `offset=上次的 next_offset`，可更换 limit，最多取前 400 个排名位置。上游每 20 条缓存 5 分钟，跨页排名可能随时间变化。视频标识参数支持纯 BV 号别名 video 或 bv，带 start 的区间可选 end 或 seconds。每对参数只传一个。

`media="metadata"` 返回候选视频流的尺寸、帧率、时长与音轨标志。支持内嵌视频资源的宿主可用 `media="mp4"`，单页最多 12 秒、4 fps、最长边 480、3 MB，超限缩短区间。资源随结果内嵌，URI 只作标识。客户端若过滤音频或视频，使用 JPEG、字幕和 audio_features。媒体读取复用原片与结果缓存，不推进续看游标。

自建 Responses 客户端可用 [openai_video.py](openai_video.py)。将视频注册为客户端执行的 input_video_reference，声明 video_read 工具。对每个已完成的读取请求调用 `await respond_to_video_call(session, item.model_dump(), {"clip": "BV18sGgzFEz1"})`，其中 session 是已授权并初始化的 MCP ClientSession，clip 为调用方分配的 video_id。按原顺序回传结果并在重放中保留原始调用的 compression。适配器支持按源像素裁剪、输出尺寸调整、单独音轨和联合读取。单次 0.1–30 秒、至多 16 帧，超过预算会返回缩短区间的提示。原视频按本地下载档位抽帧，放大无法恢复原片细节。适配器仅转换协议，宿主自行调用模型并承担相应费用。[OpenAI 视频读取文档](https://developers.openai.com/api/docs/guides/tools-video-understanding)
