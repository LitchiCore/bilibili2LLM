"""Queue assistant-only proposals. Only the local interactive reviewer can send a POST."""
import argparse
from contextlib import closing
import json
import re
import secrets
import sqlite3
import sys
import time
import unicodedata
import httpx
import profiles

ACTIONS=("like","coin","favorite","follow")
BASE="https://api.bilibili.com"
TTL=86400

def clean(s):
    return "".join(c for c in str(s) if not unicodedata.category(c).startswith("C"))[:180]

def connect():
    db=sqlite3.connect(profiles.ROOT/"review.sqlite",isolation_level=None)
    db.row_factory=sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS requests(
        id TEXT PRIMARY KEY, created INTEGER, state TEXT, mid INTEGER, data TEXT, reason TEXT)""")
    now=int(time.time())
    db.execute("UPDATE requests SET state='expired' WHERE state='pending' AND created<=?",(now-TTL,))
    db.execute("DELETE FROM requests WHERE created<?",(now-30*TTL,))
    return db

def proposal(client,job,mid):
    action=job["action"]
    bv=job["bvid"]
    if action not in ACTIONS or not re.fullmatch(r"BV[a-zA-Z0-9]{10}",bv):
        raise ValueError("invalid interaction")
    d=client.get(BASE+"/x/web-interface/view",params={"bvid":bv}).json()
    item=d.get("data") or {}
    if d.get("code")!=0 or item.get("bvid")!=bv:raise ValueError("invalid target")
    owner=item["owner"]
    data=dict(action=action,bv=bv,aid=int(item["aid"]),title=clean(item["title"]),
              uploader=clean(owner["name"]),uid=int(owner["mid"]))
    if action=="coin":data["coins"]=1
    if action=="follow" and data["uid"]==mid:raise ValueError("self follow")
    if action=="favorite":
        folder=str(job.get("folder_id",""))
        if not re.fullmatch("[1-9][0-9]{0,19}",folder):raise ValueError("invalid folder")
        folders=client.get(BASE+"/x/v3/fav/folder/created/list-all",params={"up_mid":mid}).json()
        match=next((f for f in (folders.get("data") or {}).get("list",[]) if str(f["id"])==folder),None)
        if not match:raise ValueError("invalid folder")
        data.update(folder_id=folder,folder_name=clean(match["title"]))
    return data

def enqueue(data,reason,mid):
    with closing(connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        encoded=json.dumps(data,ensure_ascii=False)
        row=db.execute("SELECT id FROM requests WHERE state='pending' AND data=? AND mid=?",(encoded,mid)).fetchone()
        if row:ident=row["id"]
        else:
            if db.execute("SELECT count(*) FROM requests WHERE state='pending'").fetchone()[0]>=30:
                raise ValueError("queue full")
            ident=secrets.token_hex(8)
            db.execute("INSERT INTO requests VALUES(?,?,'pending',?,?,?)",
                       (ident,int(time.time()),mid,encoded,clean(reason)))
        db.commit()
    return dict(id=ident,state="pending",target=data,executed=False,expires_in_hours=24)

def pending(mid):
    with closing(connect()) as db:
        return [dict(id=r["id"],created=r["created"],state=r["state"],target=json.loads(r["data"]),reason=r["reason"])
                for r in db.execute("SELECT * FROM requests WHERE mid=? ORDER BY rowid DESC LIMIT 30",(mid,))]

def payload(data):
    action=data["action"]
    if action=="like":return "/x/web-interface/archive/like",dict(aid=data["aid"],like=1)
    if action=="coin":return "/x/web-interface/coin/add",dict(aid=data["aid"],multiply=1,select_like=0)
    if action=="favorite":return "/x/v3/fav/resource/deal",dict(rid=data["aid"],type=2,add_media_ids=data["folder_id"])
    if action=="follow":return "/x/relation/modify",dict(fid=data["uid"],act=1,re_src=11)
    raise ValueError("unsupported action")

def review(ident,client,creds,confirm):
    # Never retry ambiguous requests. A lost reply can mean the write succeeded.
    with closing(connect()) as db:
        row=db.execute("SELECT * FROM requests WHERE id=? AND state='pending'",(ident,)).fetchone()
        if not row:raise ValueError("not pending")
        mid=row["mid"]
        nav=client.get(BASE+"/x/web-interface/nav").json().get("data") or {}
        if not nav.get("isLogin") or nav.get("mid")!=mid or creds["mid"]!=mid:
            raise ValueError("account mismatch")
        data=json.loads(row["data"])
        if proposal(client,dict(data,bvid=data["bv"]),mid)!=data:raise ValueError("target changed")
        endpoint,body=payload(data)
        answer=confirm(dict(id=ident,account=clean(nav["uname"]),uid=mid,request=data,reason=row["reason"]))
        if answer not in ("approve "+ident,"reject "+ident):return "unchanged"
        state="sending" if answer.startswith("approve ") else "rejected"
        if not db.execute("UPDATE requests SET state=? WHERE state='pending' AND id=? AND created>?",
                          (state,ident,int(time.time())-TTL)).rowcount:raise ValueError("expired or already handled")
        if state=="rejected":return state
        csrf=creds["bili_jct"]
        state="unknown"
        try:
            r=client.post(BASE+endpoint,data=dict(body,csrf=csrf),headers={"Origin":"https://www.bilibili.com","x-csrf-token":csrf})
            r.raise_for_status()
            code=r.json()["code"]
            state="sent" if code==0 else "refused"
        finally:
            db.execute("UPDATE requests SET state=? WHERE id=?",(state,ident))
        return state

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("id",nargs="?")
    args=parser.parse_args()
    c=profiles.credentials("assistant")
    if not c:raise SystemExit("Assistant login required")
    if not args.id:
        print(json.dumps(pending(c["mid"]),ensure_ascii=False,indent=2))
        return
    if not sys.stdin.isatty():raise SystemExit("Interactive terminal required")
    def ask(row):
        print(json.dumps(row,ensure_ascii=False,indent=2))
        print("Only approve if the platform permits it. A coin request spends one coin.")
        return input("Type approve <id> or reject <id>, Enter to leave pending: ").strip()
    with httpx.Client(headers={"User-Agent":"Mozilla/5.0","Referer":"https://www.bilibili.com/"},
                      cookies={"SESSDATA":c["SESSDATA"],"bili_jct":c["bili_jct"]},
                      trust_env=False,follow_redirects=False,timeout=10) as client:
        print(review(args.id,client,c,ask))

if __name__=="__main__":
    try:main()
    except (ValueError,KeyError,httpx.HTTPError,sqlite3.Error) as error:
        raise SystemExit("Review stopped: "+type(error).__name__+". Check status and Bilibili before trying again.")
