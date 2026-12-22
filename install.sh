#!/bin/bash
# Run as root from a trusted checkout on Ubuntu with uv and Python 3.14.
set -euo pipefail
dst=/opt/bilibili2LLM
if [[ "$(pwd -P)" == "$dst" ]]; then echo "Install from a separate checkout" >&2; exit 1; fi
site=/etc/vision/site.env
if [[ ! -f "$site" ]]; then
    python3 -B site_config.py site.env
    install -d -m 0700 /etc/vision
    install -m 0600 site.env "$site"
fi
python3 -B site_config.py "$site"
for user in vision-api vision-media; do
    id "$user" >/dev/null 2>&1 || useradd -r -M -s /usr/sbin/nologin "$user"
done
install -d -m 0755 "$dst"
install -d -m 0700 /etc/vision
install -d -m 0700 -o vision-media -g vision-api /var/lib/vision-media
install -d -m 0700 -o vision-api -g vision-api /var/lib/vision-api
install -m 0644 *.py *.service *.socket gemini-mcp.example.json requirements.lock gpu.lock sense.lock install-music.sh install-sense.sh install-gpu.sh deploy.sh "$dst/"
bash install-wakeup.sh
cd "$dst"
test -x .venv/bin/python || uv venv --python /usr/bin/python3 .venv
uv pip sync --python .venv/bin/python requirements.lock
bash install-gpu.sh
bash install-sense.sh
bash install-music.sh
bash deploy.sh

