import base64, io, os, time
import argparse, profiles
from urllib.parse import urlsplit
import httpx, qrcode

os.umask(0o077)
parser=argparse.ArgumentParser()
parser.add_argument("--account",choices=profiles.PROFILES,default="owner")
account=parser.parse_args().account
nav_url="https://api.bilibili.com/x/web-interface/nav"
owner_mid=None
if account=="assistant":
    sess=profiles.credentials("owner").get("SESSDATA")
    if not sess:raise SystemExit("owner login required")
    owner=httpx.get(nav_url,cookies={"SESSDATA":sess},headers={"User-Agent":"Mozilla/5.0","Referer":"https://www.bilibili.com/"},trust_env=False,timeout=12).json()
    owner_mid=(owner.get("data") or {}).get("mid")
    if not owner_mid:raise SystemExit("owner session expired")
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
                try:
                    profiles.save_login(account,nav["data"]["mid"],sess,c.cookies.get("bili_jct"),owner_mid)
                except ValueError as exc:
                    print("rejected",flush=True)
                    raise SystemExit(str(exc))
                print("ok",flush=True)
                raise SystemExit
raise SystemExit(1)
