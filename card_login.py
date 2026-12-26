# SPDX-FileCopyrightText: 2026 LitchiCore
# SPDX-License-Identifier: GPL-3.0-only
"""Interactive assistant-only TV QR login for Bilibili native IM. Run as vision-media."""
import asyncio
import base64
import io
import json
import os
import sys
import tempfile
import time
from urllib.parse import urlsplit

import qrcode
import profiles


async def login():
    from bilibili_api.login_v2 import API, Api, Credential
    os.umask(0o077)
    mid = profiles.credentials("assistant").get("mid")
    if not mid:
        raise SystemExit("Log in to the assistant web account first.")
    endpoints = API["qrcode"]["tv"]

    async def request(name, **data):
        endpoint = endpoints[name]
        if urlsplit(endpoint["url"]).netloc != "passport.bilibili.com":
            raise ValueError("unexpected login host")
        return await Api(credential=Credential(), no_csrf=True, **endpoint).update_data(
            local_id=0, ts=int(time.time()), **data).request(raw=True)

    init = await request("get_qrcode_and_auth_code")
    if init.get("code") != 0:
        raise SystemExit(f"QR refused: {init.get('code')}")
    qr = init["data"]
    url = urlsplit(qr["url"])
    if url.scheme != "https" or url.netloc != "passport.bilibili.com":
        raise SystemExit("Unexpected QR issuer")
    buf = io.BytesIO()
    qrcode.make(qr["url"], box_size=7, border=4).save(buf, format="PNG")
    print(base64.b64encode(buf.getvalue()).decode(), flush=True)
    for _ in range(90):
        await asyncio.sleep(2)
        response = await request("get_events", auth_code=qr["auth_code"])
        code = response.get("code")
        if code in (86039, 86090):
            continue
        if code != 0:
            raise SystemExit(f"QR ended: {code}")
        info = response["data"]
        token = info.get("token_info") or info
        uid = token.get("mid") or info.get("mid")
        if not uid:
            uid = next((x["value"] for x in info.get("cookie_info", {}).get("cookies", [])
                        if x.get("name") == "DedeUserID"), None)
        if not uid or int(uid) != mid or profiles.credentials("assistant").get("mid") != mid:
            raise SystemExit("Wrong account. Nothing saved.")
        access = token["access_token"]
        if not access or not token.get("expires_in"):
            raise SystemExit("No usable app session.")
        # IM only uses the assistant app credential. Never retain the rotated web cookies.
        record = dict(mid=mid, access=access, expires=int(time.time())+int(token["expires_in"]))
        with tempfile.NamedTemporaryFile("w", dir=profiles.ROOT, delete=False) as f:
            json.dump(record, f)
        os.replace(f.name, profiles.ROOT / "assistant-im.json")
        print("Assistant app login OK", flush=True)
        return
    raise SystemExit("QR timeout")


if __name__ == "__main__":
    try:
        asyncio.run(login())
    except Exception as exc:
        sys.exit(f"Login failed ({type(exc).__name__})")
