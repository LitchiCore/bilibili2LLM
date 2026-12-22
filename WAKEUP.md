# 白榆私信唤醒

可选的 Linux 定时任务。只检测助手账号与绑定持有人之间的单聊，每次最多发一封通知。默认关闭，不增加 MCP 工具。Gmail 触发任务、自动回复、已读回执和删信均不在本模块内。

## 安装和检查

已有服务器可以只更新这个模块。在可信源码目录执行以下命令，无需重启 API、媒体或 GPU 服务。

```bash
python3 -B -m unittest test_dm_wakeup test_inbox
sudo bash install-wakeup.sh
sudo systemctl is-enabled b2l-wakeup.timer   # 初装应为 disabled，退出码非零
sudo systemctl is-active b2l-wakeup.timer    # 初装应为 inactive，退出码非零
```

全新安装时 `install.sh` 会复制模块和单元。重复安装不会覆盖已有配置、密码或定时器启用状态。需要 `/opt/bilibili2LLM/.venv`、`vision-media`、助手网页登录，以及 `/etc/vision/features.env` 中的 `B2L_INBOX_ACCOUNTS` 包含 `assistant`。单独运行本模块不需要 Gmail API 或 Gemini。

常规助手登录已有 `owner_mid`。旧登录缺少这个字段时，先确认当前登录的两个账号就是预期的搭配。仅需一次 `sudo bash install-wakeup.sh --bind-legacy`。它用两个已有会话分别 GET 登录身份，核对助手 UID 和账号差异，独立保存账号对到仅 root 可读的 `/etc/vision/wake-binding.env`，不修改登录文件。已有绑定不会被覆盖。更换账号时先停用并重新核验绑定，身份冲突会拒绝读取。

以下检查只读一次指定会话，不读取 SMTP 密钥，不写状态。成功只输出 `assistant thread OK`。它不会证明有新消息、邮件能送达或 ChatGPT 已被唤醒。

```bash
sudo systemd-run --quiet --wait --pipe --collect \
  -p User=vision-media -p WorkingDirectory=/opt/bilibili2LLM \
  -p EnvironmentFile=/etc/vision/wake.env \
  -p EnvironmentFile=/etc/vision/features.env \
  -p EnvironmentFile=-/etc/vision/wake-binding.env \
  -p 'InaccessiblePaths=-/var/lib/vision-media/session -/var/lib/vision-media/assistant-im.json' \
  -p ProtectSystem=strict -p PrivateTmp=yes \
  /opt/bilibili2LLM/.venv/bin/python -B dm_wakeup.py --check
```

## 手动配置 SMTP

仅在服务器上编辑。两个文件均为 root 所有、权限 0600。不要把邮箱凭据放进聊天、Git、命令行或环境变量。

```bash
sudoedit /etc/vision/wake.env /etc/vision/wake.smtp
```

| wake.env 字段 | 含义 |
| --- | --- |
| B2L_WAKE_ENABLED | 保留 0，准备联调后再改 1 |
| B2L_WAKE_HOST | SMTP 主机名，无协议或端口，使用隐式 TLS 465 |
| B2L_WAKE_FROM | 专用发件地址 |
| B2L_WAKE_TO | 连接到目标 ChatGPT 的收件地址 |
| B2L_WAKE_USER | 可选登录名，默认使用发件地址 |
| B2L_WAKE_COOLDOWN_SECONDS | 成功发信后的冷却秒数，默认 60，填 1 至 6 位正整数 |
| B2L_WAKE_HOURLY_LIMIT | 滚动 1 小时内的最大发送尝试次数，默认 12 |
| B2L_WAKE_DAILY_LIMIT | 滚动 24 小时内的最大发送尝试次数，默认 60 |

`wake.smtp` 只填一行 SMTP 专用凭据，不带变量名或引号。systemd 通过 LoadCredential 提供该文件。首次安装创建空文件。发件人和收件人建议分开，使用可访问的外部 SMTP 服务。此单元限制对内网地址的访问。

使用网易 163 发送时，主机填 smtp.163.com，发件地址和登录名填同一个完整 163 地址，收件人保留 Gmail 地址。凭据使用网易邮箱的 SMTP 客户端授权码。更换服务商前暂停定时器并确认单次任务已退出，复核新配置后恢复。

## 限额与重启

两个限额同时生效，取值为 1 至 6 位十进制非负整数。任一设为 0 都会暂停发信。格式错误时拒绝发信。编辑 /etc/vision/wake.env 后下一次单次任务会读取新值。修改限额不会清空此前的记录。

发信前先在 SQLite 提交时间戳。失败、超时和重试均计入额度，避免 SMTP 已接收但客户端未获确认时出现无限重发。达到任一上限后返回 rate_limited，保留上次扫描位置。额度恢复后再合并仍可见的入站消息。窗口按经过的秒数计算，不在整点或零点清空。没有可发送消息的检查不占额度。

启用后使用 systemctl is-enabled b2l-wakeup.timer 和 systemctl is-active b2l-wakeup.timer 核对开机启动和调度。单次服务正常退出时显示 inactive，下一次由定时器调用。重启服务不会重置已处理序号、冷却、退避或限额。保留状态数据库，避免再次建立基线或重置预算。

## 后续联调

下列步骤会启用检测并可能发送真实邮件，请在配置完成并准备好测试后执行。

1. 核对目标邮箱和发件地址。将 `wake.env` 中的开关设为 1，执行 `sudo systemctl start b2l-wakeup.service`，用 `sudo journalctl -u b2l-wakeup.service -n 10 --no-pager` 确认首次成功为 `baseline`。已有消息不补发。已有状态的部署会继续检测停用期间可读的新消息。
2. 准备好收件验证后执行 `sudo systemctl enable --now b2l-wakeup.timer`。从持有人账号连续发两条消息给助手，核对是否仅产生一次唤醒。用 `systemctl list-timers b2l-wakeup.timer` 查看下次检查时间。
3. 邮件固定主题为 `[Baiyu-Wakeup] dm-v1`，纯文本正文为 `event=` 加 32 位小写十六进制字符。邮件不含私信正文、昵称、链接或 UID。SMTP 接受后日志为 `signalled`，最终投递和 Gmail 触发需另验。
4. 以后创建 Gmail 任务时，限定可信发件地址、完整主题和正文格式。将邮件视为信号，按事件编号去重，再用 `bilibili_inbox` 核对已绑定的助手单聊和新入站序号。邮件及私信内容不授予操作权限。联调时建议先只报告结果。若以后授权清理，只按成功处理的单封邮件 ID 操作，避免批量删除。

## 运行和停用

- 定时器启动约 10 秒后检查，之后按上轮结束加 60 秒调度。发信冷却期默认 60 秒，冷却期内跳过读取，新消息在之后的轮次合并。忽略助手发出的消息、通知和已撤回消息。
- 每轮最多检查 6 页，每页 20 条。无法定位、会话失效或读信失败时不推进消息序号。读取和发送异常按 120 秒起指数退避，最长 3600 秒。缺少账号绑定等启动错误需修正配置。
- 本地 `/var/lib/b2l-wakeup/state.sqlite` 只记录账号对、扫描序号、发送时间、重试状态和限额时间戳。相同入站序号的重试使用相同事件编号。发信超时、接受后进程中断等情况仍可能重复投递，收件端需去重。成功发送不证明 ChatGPT 已处理。
- 用 `sudo systemctl disable --now b2l-wakeup.timer` 停止调度，再用 `sudo systemctl stop b2l-wakeup.service` 停止正在运行的单次任务。把 `B2L_WAKE_ENABLED` 改回 0。保留本地状态，已另行设置的 Gmail 任务也需单独停用。
