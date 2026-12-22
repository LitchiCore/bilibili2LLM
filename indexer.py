"""One resumable queue slot. Yield the media worker between bounded batches."""
import asyncio,time,json,secrets,profiles
from library import db,dump,record,key

def status(ident=""):
    row=db.execute("SELECT * FROM jobs WHERE id=?",(ident,)).fetchone() if ident else db.execute("SELECT * FROM jobs ORDER BY rowid DESC LIMIT 1").fetchone()
    return dict(row)|{"params":json.loads(row["params"])} if row else {}

def update(ident,state,p):
    with db:
        db.execute("UPDATE jobs SET state=?,params=?,updated=? WHERE id=? AND state='running'",(state,dump(p),int(time.time()),ident))

def start(bv,page,sources,left,end,step,region):
    v=key(bv,page)
    if not sources or (end and end<=left):raise ValueError("请选择来源和有效区间")
    if db.execute("SELECT 1 FROM jobs WHERE state='running'").fetchone():raise ValueError("已有索引任务，请查询进度")
    ident=secrets.token_hex(8)
    p=dict(video=f"https://www.bilibili.com/video/{bv}?p={page}",pending=list(dict.fromkeys(sources)),done=[],start=left,cursor=left,end=end,step=step,region=region,offset=0,batches=0,retries=0,warnings=[])
    with db:db.execute("INSERT INTO jobs VALUES(?,?,'running',?,?)",(ident,v,dump(p),int(time.time())))
    return status(ident)

async def advance(row,fetch):
    ident=row["id"]
    p=json.loads(row["params"])
    src=p["pending"][0]
    community=src in ("danmaku","comments")
    mode="audience" if community else "info" if src=="subtitle" else src
    job=dict(video=p["video"],mode=mode,start=p["cursor"],end=p["end"],width=720,step=p["step"],region=p["region"],frames=6,fps=0)
    if community:job.update(community=src,danmaku_limit=300,comment_limit=100,comment_offset=p["offset"],danmaku_offset=p["offset"])
    if src=="ocr":
        job["end"]=min(p["end"] or 864000,p["cursor"]+p["step"]*(24>>p["retries"]))
    try:
        r=await fetch(job)
        if r.status_code==429:return
        if status(ident).get("state")!="running":return
        r.raise_for_status()
        d=r.json()
        if community and (src not in d or "error" in d[src]):raise ValueError("community")
        if src=="subtitle":
            if d.get("subtitle_source")=="failed" or (d.get("subtitle_source")=="none" and "subtitle_scanned_until" not in d):
                raise ValueError("subtitle")
            for key in ("ocr_error","whisper_error"):
                if d.get(key) and key not in p["warnings"]:p["warnings"].append(key)
        record(d,job,resume=False)
        if community:
            nxt=d[src]["next_offset"]
            if d[src].get("note"):p["warnings"].append(d[src]["note"])
        elif src=="subtitle":nxt=d.get("subtitle_next_start")
        else:
            nxt=d["scanned_until"]
            if nxt>=min(p["end"] or d["duration"],d["duration"])-.0001:nxt=None
        pointer="offset" if community else "cursor"
        if nxt is None:
            p["done"].append(p["pending"].pop(0))
            p.update(cursor=p["start"],offset=0)
        elif nxt<=p[pointer]:raise ValueError("pagination")
        else:p[pointer]=nxt
        p.update(batches=p["batches"]+1,retries=0)
        update(ident,"running" if p["pending"] else ("partial" if p["warnings"] else "complete"),p)
    except Exception as exc:
        p["retries"]+=1
        if p["retries"]>=3:
            p["warnings"].append(src+": "+type(exc).__name__)
            p["pending"].pop(0)
            p.update(cursor=p["start"],offset=0,retries=0)
        update(ident,"running" if p["pending"] else "partial",p)

async def run(fetch):
    while True:
        for name in profiles.PROFILES:
            token=profiles.active.set(name)
            try:
                row=db.execute("SELECT * FROM jobs WHERE state='running'").fetchone()
                if row:await advance(row,fetch)
            finally:
                profiles.active.reset(token)
        await asyncio.sleep(2)
