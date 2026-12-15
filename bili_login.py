import base64, io, os, time
from pathlib import Path
from urllib.parse import urlsplit
import httpx, qrcode

os.umask(0o077)
dest=Path("/var/lib/vision-media/session")
base="https://passport.bilibili.com/x/passport-login/web/qrcode/"
with httpx.Client(headers={'User-Agent':'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/135.0.0.0 Safari/537.36','Referer':'https://www.bilibili.com/'},timeout=12,trust_env=False) as c:
    for _ in range(5):
        data=c.get(base+"generate").json()["data"]
        url=urlsplit(data["url"])
        if url.scheme!="https" or url.hostname!="account.bilibili.com":
            raise ValueError("Unexpected QR issuer")
        buf=io.BytesIO()
        qrcode.make(data["url"],box_size=6).save(buf,format="PNG")
        print(base64.b64encode(buf.getvalue()).decode(),flush=True)
        for i in range(65):
            time.sleep(2)
            result=c.get(base+"poll",params={"qrcode_key":data["qrcode_key"]}).json()["data"]
            if result["code"]==86038: break
            if result["code"]==86090: print("confirm",flush=True)
            if result["code"]==0:
                sess=c.cookies["SESSDATA"]
                nav=c.get("https://api.bilibili.com/x/web-interface/nav").json()
                if not nav["data"]["isLogin"]: raise ValueError("Login failed")
                tmp=dest.with_suffix(".tmp")
                tmp.write_text(sess)
                tmp.replace(dest)
                print("ok",flush=True)
                raise SystemExit
raise SystemExit(1)
