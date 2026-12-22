#!/bin/bash
# Optional one-shot installer. Never starts a service or enables a timer.
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
dst=/opt/bilibili2LLM
etc=/etc/vision
if [[ $EUID != 0 ]]; then echo "Run as root." >&2; exit 1; fi
if [[ ${1:-} == --bind-legacy && $# == 1 ]]; then
    # Read nav only during explicit migration. Keep both existing logins untouched.
    cd "$dst"
    if [[ -e $etc/wake-binding.env ]]; then echo "Binding already exists." >&2; exit 1; fi
    pair=$(runuser -u vision-media -- .venv/bin/python -B - <<'PY'
import httpx, profiles
def verify(role):
    session = profiles.credentials(role).get("SESSDATA")
    if not session:
        raise ValueError()
    response = httpx.get("https://api.bilibili.com/x/web-interface/nav",
        cookies={"SESSDATA": session}, headers={"User-Agent": "Mozilla/5.0",
        "Referer": "https://www.bilibili.com/"}, timeout=12, trust_env=False,
        follow_redirects=False).raise_for_status().json()
    data = response.get("data") or {}
    uid = data.get("mid")
    if response.get("code") != 0 or not data.get("isLogin") or type(uid) is not int or uid <= 0:
        raise ValueError()
    return uid
try:
    cred = profiles.credentials("assistant")
    assistant, owner = verify("assistant"), verify("owner")
    if assistant != cred["mid"] or assistant == owner or cred.get("owner_mid") not in (None, owner):
        raise ValueError()
    print(f"{assistant}:{owner}")
except Exception:
    raise SystemExit("Cannot verify distinct logged-in identities. No binding written.")
PY
)
    [[ $pair =~ ^[1-9][0-9]{0,18}:[1-9][0-9]{0,18}$ ]]
    (set -C; printf 'B2L_WAKE_PAIR=%s\n' "$pair" > "$etc/wake-binding.env")
    echo "Verified pair pinned. No sessions changed."
    exit 0
fi
if [[ $# != 0 ]]; then echo "Usage: bash install-wakeup.sh [--bind-legacy]" >&2; exit 1; fi
test -f "$dst/inbox.py" && test -f "$dst/media.py" && test -f "$dst/profiles.py" || exit 1
install -d -m 0700 "$etc"
if [[ "$(pwd -P)" != "$dst" ]]; then
    install -m 0644 dm_wakeup.py test_dm_wakeup.py b2l-wakeup.{service,timer} \
        wake.env.example install-wakeup.sh WAKEUP.md "$dst/"
fi
install -m 0644 b2l-wakeup.service b2l-wakeup.timer /etc/systemd/system/
if [[ ! -e $etc/wake.env ]]; then install -m 0600 wake.env.example "$etc/wake.env"; fi
if [[ ! -e $etc/wake.smtp ]]; then install -m 0600 /dev/null "$etc/wake.smtp"; fi
systemctl daemon-reload
echo "Wakeup units installed. Existing config and timer enablement preserved."
