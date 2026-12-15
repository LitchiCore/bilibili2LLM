#!/bin/bash
set -eu
cd /opt/bilibili2LLM
umask 077
host=$(.venv/bin/python -B site_config.py /etc/vision/site.env)
if ! test -s /etc/vision/auth.env; then
.venv/bin/python - <<'PY'
import secrets,argon2,pathlib
pw=secrets.token_urlsafe(24)
pathlib.Path("/etc/vision/owner").write_text(pw)
pathlib.Path("/etc/vision/auth.env").write_text("VISION_HASH="+argon2.PasswordHasher().hash(pw)+"\n")
PY
fi
id vision-asr >/dev/null 2>&1 || useradd -r -M -s /usr/sbin/nologin vision-asr
install -m644 bilibili2LLM-*.service bilibili2LLM-asr.socket bilibili2LLM-sense.socket /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now bilibili2LLM-asr.socket bilibili2LLM-sense.socket
systemctl enable bilibili2LLM-media bilibili2LLM-api
systemctl restart bilibili2LLM-media bilibili2LLM-api
sleep 3
systemctl is-active bilibili2LLM-api bilibili2LLM-media
status=$(curl -sS -o /dev/null -w "%{http_code}" -H "Host: $host" http://127.0.0.1:18765/mcp)
test "$status" = 401 || { echo "Expected MCP 401, got $status" >&2; exit 1; }
