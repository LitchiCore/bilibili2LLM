"""Private single-owner observation store. No browser sessions, credentials or raw media."""
import os, sqlite3, json, time, re, base64, secrets
from media import srt_rows

import profiles, history_sync
SCHEMA="""
PRAGMA journal_mode=WAL;
PRAGMA secure_delete=ON;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS videos(v TEXT PRIMARY KEY,title TEXT,duration REAL,uploader TEXT,updated INTEGER,meta TEXT);
CREATE TABLE IF NOT EXISTS chat_resume(
 scope TEXT NOT NULL,v TEXT NOT NULL REFERENCES videos(v) ON DELETE CASCADE,
 pos REAL NOT NULL,PRIMARY KEY(scope,v));
CREATE TABLE IF NOT EXISTS entries(
 id INTEGER PRIMARY KEY AUTOINCREMENT,v TEXT REFERENCES videos ON DELETE CASCADE,
 kind TEXT,origin TEXT,t REAL,until REAL,body TEXT,folded TEXT,detail TEXT,identity TEXT,image BLOB,
 UNIQUE(v,kind,identity));
CREATE INDEX IF NOT EXISTS by_time ON entries(v,kind,t);
CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,v TEXT,state TEXT,params TEXT,updated INTEGER);
CREATE TABLE IF NOT EXISTS progress(
 v TEXT PRIMARY KEY REFERENCES videos(v) ON DELETE CASCADE, position REAL, source TEXT,
 updated INTEGER, thought TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS home_batches(
 id INTEGER PRIMARY KEY AUTOINCREMENT, created INTEGER NOT NULL,
 page INTEGER NOT NULL, items TEXT NOT NULL, collage BLOB);
CREATE TABLE IF NOT EXISTS video_shelf(
 bvid TEXT PRIMARY KEY,
 status TEXT NOT NULL DEFAULT '',
 origin TEXT NOT NULL DEFAULT '',
 note TEXT NOT NULL DEFAULT '',
 title TEXT NOT NULL DEFAULT '',
 uploader TEXT NOT NULL DEFAULT '',
 duration REAL NOT NULL DEFAULT 0,
 updated INTEGER NOT NULL,
 tags TEXT NOT NULL DEFAULT '[]',
 events TEXT NOT NULL DEFAULT '[]'
);
"""

SHELF_STATUSES=("","saved","skipped","watched")
SHELF_ORIGINS=("","self_found","from_owner","for_owner","shared_with_owner","watched_together")

class Library:
    """Select a separate DB by request, including detached indexer jobs."""
    def __init__(self):
        self.connections={}
        for name in profiles.PROFILES:
            file="library.sqlite" if name=="owner" else "library-assistant.sqlite"
            conn=sqlite3.connect(os.path.join(os.environ["STATE_DIRECTORY"],file))
            conn.row_factory=sqlite3.Row
            conn.executescript(SCHEMA + history_sync.SCHEMA)
            if "rewatch" not in {r[1] for r in conn.execute("PRAGMA table_info(clip_receipt)")}:
                conn.execute("ALTER TABLE clip_receipt ADD COLUMN rewatch INTEGER NOT NULL DEFAULT 0")
            cols={r[1] for r in conn.execute("PRAGMA table_info(video_shelf)")}
            if "tags" not in cols:
                conn.execute("ALTER TABLE video_shelf ADD COLUMN tags TEXT NOT NULL DEFAULT '[]'")
            if "events" not in cols:
                conn.execute("ALTER TABLE video_shelf ADD COLUMN events TEXT NOT NULL DEFAULT '[]'")
            self.connections[name]=conn
    def current(self):return self.connections[profiles.active.get()]
    def execute(self,*args):return self.current().execute(*args)
    def __enter__(self):return self.current().__enter__()
    def __exit__(self,*args):return self.current().__exit__(*args)
    def close(self):
        for conn in self.connections.values():conn.close()
db=Library()

def progress(v=""):
    rows=db.execute("""SELECT p.*,d.title,d.duration FROM progress p JOIN videos d ON p.v=d.v
      WHERE (?='' OR p.v=?) ORDER BY p.updated DESC,p.rowid DESC LIMIT 12""",(v,v))
    items=[dict(row) for row in rows]
    active=history_sync.enabled() and profiles.active.get()=="assistant"
    if active:
        for item in items:item["sync"]=history_sync.status(db,item["v"])
    return dict(account=profiles.active.get(),local_only=not active,sync_enabled=active,items=items)

def has_video(v):
    return db.execute("SELECT 1 FROM videos WHERE v=?",(v,)).fetchone() is not None

def _clean_note(text,limit=400):
    return "".join(c for c in str(text or "") if c=="\n" or ord(c)>=32).strip()[:limit]

def _lookup_video_info(bvid):
    row=db.execute("SELECT title,uploader,duration FROM videos WHERE v LIKE ? ORDER BY updated DESC LIMIT 1",(bvid+":%",)).fetchone()
    if row:
        return row["title"] or "",row["uploader"] or "",float(row["duration"] or 0)
    for hrow in db.execute("SELECT items FROM home_batches ORDER BY id DESC LIMIT 10"):
        try:items=json.loads(hrow["items"])
        except (TypeError,ValueError):continue
        for item in items:
            if (item.get("bv") or item.get("bvid"))==bvid:
                return item.get("title") or "",item.get("up") or item.get("uploader") or "",0.0
    return "","",0.0

def _parse_shelf_tags(raw_tags,fallback_origin=""):
    try:
        items=json.loads(raw_tags or "[]")
        tags=[str(x) for x in items if x] if isinstance(items,list) else []
    except (TypeError,ValueError):
        tags=[]
    if fallback_origin and fallback_origin not in tags:
        tags.insert(0,fallback_origin)
    return tags

def _parse_shelf_events(raw_events):
    try:
        items=json.loads(raw_events or "[]")
        return items if isinstance(items,list) else []
    except (TypeError,ValueError):
        return []

def set_shelf(bvid,*,status=None,origin=None,note=None,title=None,uploader=None,duration=None):
    if not re.fullmatch(r"BV[A-Za-z0-9]{10}",str(bvid or "")):
        raise ValueError("需要有效 BV 号")
    if status is not None and status not in SHELF_STATUSES:
        raise ValueError(f"不支持的状态: {status}")
    if origin is not None and origin not in SHELF_ORIGINS:
        raise ValueError(f"不支持的来源标记: {origin}")
    with db:
        old=db.execute("SELECT * FROM video_shelf WHERE bvid=?",(bvid,)).fetchone()
        cur_status=old["status"] if old else ""
        cur_origin=old["origin"] if old else ""
        cur_note=old["note"] if old else ""
        cur_title=old["title"] if old else ""
        cur_up=old["uploader"] if old else ""
        cur_dur=float(old["duration"] or 0) if old else 0.0
        cur_tags=_parse_shelf_tags(old["tags"] if old else "[]",cur_origin)
        cur_events=_parse_shelf_events(old["events"] if old else "[]")
        if not (cur_title and cur_up):
            lt,lu,ld=_lookup_video_info(bvid)
            cur_title=cur_title or lt
            cur_up=cur_up or lu
            cur_dur=cur_dur or ld
        now=int(time.time())
        new_status=cur_status if status is None else status
        new_origin=cur_origin if not origin else origin
        new_note=cur_note if note is None else _clean_note(note,400)
        new_title=cur_title if title is None else _clean_note(title,200)
        new_up=cur_up if uploader is None else _clean_note(uploader,80)
        new_dur=cur_dur if duration is None else max(0.0,float(duration or 0))
        if origin:
            if origin not in cur_tags:
                cur_tags.append(origin)
            ev=dict(t=now,tag=origin)
            if note is not None and _clean_note(note,120):
                ev["note"]=_clean_note(note,120)
            cur_events.append(ev)
            cur_events=cur_events[-32:]
        db.execute("""INSERT INTO video_shelf(bvid,status,origin,note,title,uploader,duration,updated,tags,events)
            VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(bvid) DO UPDATE SET
            status=excluded.status,origin=excluded.origin,note=excluded.note,
            title=excluded.title,uploader=excluded.uploader,duration=excluded.duration,
            updated=excluded.updated,tags=excluded.tags,events=excluded.events""",
            (bvid,new_status,new_origin,new_note,new_title,new_up,new_dur,now,dump(cur_tags),dump(cur_events)))
    return dict(bvid=bvid,status=new_status,origin=new_origin,tags=cur_tags,events=cur_events,
                note=new_note,title=new_title,uploader=new_up,duration=new_dur,updated=now)

def remove_shelf(bvid):
    if not re.fullmatch(r"BV[A-Za-z0-9]{10}",str(bvid or "")):
        raise ValueError("需要有效 BV 号")
    with db:
        res=db.execute("DELETE FROM video_shelf WHERE bvid=?",(bvid,))
    return dict(bvid=bvid,removed=bool(res.rowcount))

def list_shelf(status="",origin="",keyword="",limit=20,offset=0):
    where=[]
    args=[]
    if status:
        if status not in SHELF_STATUSES:raise ValueError(f"不支持的状态: {status}")
        where.append("status=?");args.append(status)
    if origin:
        if origin not in SHELF_ORIGINS:raise ValueError(f"不支持的来源标记: {origin}")
        where.append("(origin=? OR instr(tags,?)>0)");args.extend([origin,f'"{origin}"'])
    if keyword and keyword.strip():
        q=f"%{keyword.strip().casefold()}%"
        where.append("(lower(title) LIKE ? OR lower(uploader) LIKE ? OR lower(note) LIKE ? OR lower(bvid) LIKE ?)")
        args.extend([q,q,q,q])
    clause=(" WHERE "+" AND ".join(where)) if where else ""
    total=db.execute("SELECT count(*) FROM video_shelf"+clause,args).fetchone()[0]
    rows=[]
    for r in db.execute(
        "SELECT * FROM video_shelf"+clause+" ORDER BY updated DESC,rowid DESC LIMIT ? OFFSET ?",
        args+[int(limit),int(offset)]):
        item=dict(r)
        item["tags"]=_parse_shelf_tags(item.get("tags"),item.get("origin",""))
        item["events"]=_parse_shelf_events(item.get("events"))
        rows.append(item)
    return dict(account=profiles.active.get(),total=total,returned=len(rows),
                next_offset=offset+limit if offset+limit<total else None,items=rows)

def _seen_from_db(filter_bvids=None,limit=1000):
    target=set(filter_bvids) if filter_bvids is not None else None
    result={}
    shelf_meta={}
    for row in db.execute("SELECT bvid,status,origin,note,tags FROM video_shelf ORDER BY updated DESC LIMIT ?",(limit,)):
        bv=row["bvid"]
        if target is not None and bv not in target:continue
        tags=_parse_shelf_tags(row["tags"],row["origin"] or "")
        if row["origin"] or row["note"] or tags:
            shelf_meta[bv]=dict(origin=row["origin"],tags=tags,note=(row["note"] or "")[:40])
        if row["status"] in ("saved","skipped","watched"):
            entry=dict(seen=row["status"],pos=None)
            if bv in shelf_meta:
                if shelf_meta[bv]["tags"]:entry["tags"]=shelf_meta[bv]["tags"]
                elif shelf_meta[bv]["origin"]:entry["origin"]=shelf_meta[bv]["origin"]
                if shelf_meta[bv]["note"]:entry["note"]=shelf_meta[bv]["note"]
            result[bv]=entry
    for row in db.execute("""SELECT v.v,v.duration,p.position FROM videos v
            LEFT JOIN progress p ON p.v=v.v ORDER BY v.updated DESC LIMIT ?""",(limit,)):
        bv=row["v"].split(":",1)[0]
        if target is not None and bv not in target:continue
        pos=row["position"]
        dur=row["duration"] or 0
        if pos is not None and dur>0 and pos>=0.85*dur:
            status="watched"
        else:
            status="opened"
        old=result.get(bv)
        if old and old.get("seen") in ("saved","skipped"):
            if pos is not None and old.get("pos") is None:
                old["pos"]=round(float(pos),1)
            continue
        if old is None or (status=="watched" and old["seen"]!="watched") or (
            status==old["seen"] and pos is not None and (old["pos"] is None or pos>old["pos"])):
            entry=dict(seen=status,pos=round(float(pos),1) if pos is not None else None)
            if bv in shelf_meta:
                if shelf_meta[bv]["tags"]:entry["tags"]=shelf_meta[bv]["tags"]
                elif shelf_meta[bv]["origin"]:entry["origin"]=shelf_meta[bv]["origin"]
                if shelf_meta[bv]["note"]:entry["note"]=shelf_meta[bv]["note"]
            result[bv]=entry
    if target is None or len(result)<len(target):
        for row in db.execute("SELECT items FROM home_batches ORDER BY id DESC LIMIT 20"):
            try:items=json.loads(row["items"])
            except (TypeError,ValueError):continue
            for item in items:
                bv=item.get("bv") or item.get("bvid")
                if not bv or bv in result:continue
                if target is not None and bv not in target:continue
                entry=dict(seen="shown",pos=None)
                if bv in shelf_meta:
                    if shelf_meta[bv]["tags"]:entry["tags"]=shelf_meta[bv]["tags"]
                    elif shelf_meta[bv]["origin"]:entry["origin"]=shelf_meta[bv]["origin"]
                    if shelf_meta[bv]["note"]:entry["note"]=shelf_meta[bv]["note"]
                result[bv]=entry
    return result

def seen_status(bvids):
    clean=[b for b in bvids if b]
    if not clean:return {}
    return _seen_from_db(filter_bvids=clean,limit=2000)

def all_seen_map(limit=1000):
    return _seen_from_db(filter_bvids=None,limit=limit)

def save_home_batch(page,items,collage=None):
    with db:
        cur=db.execute("INSERT INTO home_batches(created,page,items,collage) VALUES(?,?,?,?)",
                       (int(time.time()),int(page),dump(items),collage))
        bid=cur.lastrowid
        db.execute("DELETE FROM home_batches WHERE id NOT IN (SELECT id FROM home_batches ORDER BY id DESC LIMIT 20)")
        return bid

def get_home_batch(action="current",batch_id=None):
    if action=="current":
        row=(db.execute("SELECT * FROM home_batches WHERE id=?",(batch_id,)).fetchone()
             if batch_id is not None else
             db.execute("SELECT * FROM home_batches ORDER BY id DESC LIMIT 1").fetchone())
    elif action=="prev":
        if batch_id is not None:
            row=db.execute("SELECT * FROM home_batches WHERE id<? ORDER BY id DESC LIMIT 1",(batch_id,)).fetchone()
        else:
            row=db.execute("SELECT * FROM home_batches ORDER BY id DESC LIMIT 1 OFFSET 1").fetchone()
    elif action=="next":
        if batch_id is None:return None
        row=db.execute("SELECT * FROM home_batches WHERE id>? ORDER BY id ASC LIMIT 1",(batch_id,)).fetchone()
    else:
        raise ValueError("不支持的首页操作")
    if not row:return None
    rid=row["id"]
    has_prev=db.execute("SELECT 1 FROM home_batches WHERE id<? LIMIT 1",(rid,)).fetchone() is not None
    has_next=db.execute("SELECT 1 FROM home_batches WHERE id>? LIMIT 1",(rid,)).fetchone() is not None
    return dict(id=rid,created=row["created"],page=row["page"],items=json.loads(row["items"]),
                collage=row["collage"],has_prev=has_prev,has_next=has_next)

def resolve_home_index(index,batch_id=None):
    batch=get_home_batch("current",batch_id)
    if not batch:
        raise ValueError("暂无首页推荐快照，请先调用 bilibili_home 刷新推荐。")
    items=batch["items"]
    if not 1<=int(index)<=len(items):
        raise ValueError(f"编号 #{index} 超出当前批次范围（1..{len(items)}）。")
    item=items[int(index)-1]
    bv=item.get("bv") or item.get("bvid")
    if not bv:raise ValueError(f"编号 #{index} 缺少 BV 号。")
    return dict(bvid=bv,title=item.get("title",""),batch_id=batch["id"],index=int(index))

def set_progress(v,position,source,thought="",*,rewatch=False):
    row=db.execute("SELECT duration FROM videos WHERE v=?",(v,)).fetchone()
    if not row or not 0<=position<=row["duration"]:raise ValueError("需先读取该视频，位置不可超出片长")
    db.execute("""INSERT INTO progress VALUES(?,?,?,?,?) ON CONFLICT(v) DO UPDATE SET
        position=excluded.position,source=excluded.source,updated=excluded.updated,
        thought=CASE WHEN excluded.source='manual' THEN excluded.thought ELSE progress.thought END
        WHERE excluded.source='manual' OR ? OR excluded.position>progress.position""",
        (v,position,source,int(time.time()),thought,rewatch))

def key(bv,page):
    if not re.fullmatch(r"BV[A-Za-z0-9]{10}",bv) or not 1<=page<=1000:raise ValueError("需要 BV 号和有效分 P")
    return f"{bv}:{page}"

def dump(d):return json.dumps(d,ensure_ascii=False,separators=(",",":"))
def add(v,kind,origin,t,end,text="",detail=None,identity=None,image=None):
    identity=identity or dump([origin,t,end,text,detail])
    return db.execute("""INSERT INTO entries(v,kind,origin,t,until,body,folded,detail,identity,image)
        VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(v,kind,identity) DO UPDATE SET
        t=excluded.t,body=excluded.body,folded=excluded.folded,detail=excluded.detail,until=excluded.until,image=excluded.image""",
        (v,kind,origin,t,end,text,text.casefold(),dump(detail),identity,image)).lastrowid

def record(d,job,*,resume=True,scope=None):
    v=key(d["bvid"],d["page"])
    start,end=d["range"]
    end=min(end,d.get("scanned_until",end),d.get("next_frame_start") or end)
    with db:
        db.execute("""INSERT INTO videos VALUES(?,?,?,?,?,?) ON CONFLICT(v) DO UPDATE SET
            title=excluded.title,duration=excluded.duration,updated=excluded.updated,uploader=coalesce(excluded.uploader,videos.uploader),
            meta=coalesce(excluded.meta,videos.meta)""",
            (v,d["title"],d["duration"],d.get("uploader"),int(time.time()),dump(d["metadata"]) if d.get("metadata") else None))
        mode=job["mode"]
        review=job.get("playback")=="review"
        rewatch=job.get("playback")=="rewatch"
        detail=d.get("sampling",job.get("region"))
        if mode=="media":
            detail=dict(media=d["media"],region=job.get("region"),times_seconds=[t for t,_ in d["frames"]])
            if d.get("audio_range"):
                detail["audio_range"]=d["audio_range"]
        if mode in ("sample","adaptive","keyframes") and (d["frames"] or d.get("sheets")):
            if not d.get("sampling"):
                detail=dict(layout="single",region=job.get("region"),times_seconds=[t for t,_ in d["frames"]])
            elif d.get("audio_range"):
                detail=dict(detail)
            if d.get("audio_range") and isinstance(detail,dict):
                detail["audio_range"]=d["audio_range"]
            if resume and not review:
                scope=scope or "c_"+secrets.token_hex(12)
                previous=db.execute("SELECT pos FROM chat_resume WHERE scope=? AND v=?",(scope,v)).fetchone()
                cursor_end=min(d["duration"],max(end,previous["pos"])) if previous and not rewatch else end
                db.execute("INSERT OR REPLACE INTO chat_resume VALUES(?,?,?)",(scope,v,cursor_end))
                db.execute("DELETE FROM chat_resume WHERE rowid IN (SELECT rowid FROM chat_resume ORDER BY rowid DESC LIMIT -1 OFFSET 2048)")
                done=cursor_end>=d["duration"]-1e-6
                d["continuation"]=dict(bv=d["bvid"],page=d["page"],start=None if done else cursor_end,finished=done)
                d["continuation"]["scope"]="chat" if scope.startswith("h_") else "cursor"
                if scope.startswith("c_"):d["continuation"]["cursor"]=scope
        if mode not in ("metadata","replies","audience"):
            add(v,"interval","tool",start,min(end,d.get("subtitle_next_start") or end) if mode=="info" else end,mode,detail)
        # Local evidence only. Foreground delivery is checked separately after MCP response delivery.
        if not review and (resume or mode=="media"):
            if d.get("audio_range"):
                set_progress(v,min(d["duration"],d["audio_range"][1]),"audio_end",rewatch=rewatch)
            elif d["frames"]:
                set_progress(v,max(t for t,_ in d["frames"]),"sample_point",rewatch=rewatch)
            elif resume and d.get("sampling",{}).get("times_seconds"):
                set_progress(v,max(d["sampling"]["times_seconds"]),"sample_point",rewatch=rewatch)
        stored=d["frames"] or d.get("representatives",[])
        for t,img in stored:
            add(v,"frame","video",t,t,"",job.get("region"),dump([t,job.get("region")]),base64.b64decode(img))
        if stored:
            db.execute("DELETE FROM entries WHERE v=? AND kind='frame' AND id NOT IN (SELECT id FROM entries WHERE v=? AND kind='frame' ORDER BY id DESC LIMIT 24)",(v,v))
        for cue in d.get("subtitle_cues",[]):
            add(v,"subtitle","rapidocr" if cue["source"]=="ocr" else "local:whisper-large-v3",
                cue["t"],cue["end"],cue["text"],cue)
        for t,b,text in srt_rows(d.get("subtitle","") if "subtitle_cues" not in d else ""):
            add(v,"subtitle",d["subtitle_source"]+":"+d.get("subtitle_language",""),t,b,text)
        for x in d.get("ocr",[]):
            # Extend overlapping observations from adjacent OCR batches at the same position.
            t=x["t"]
            end_seen=x["last_seen"]
            rows=db.execute("""SELECT id,t,until,detail FROM entries WHERE v=? AND kind='ocr'
                AND folded=? AND t<=? AND until>=?""",
                (v,x["text"].casefold(),end_seen,t-1.05*job.get("step",0))).fetchall()
            detail=x.copy()
            for row in rows:
                other=json.loads(row["detail"])
                if not x.get("box") or max(abs(a-b) for a,b in zip(x["box"],other["box"]))>=.06:continue
                t=min(t,row["t"])
                end_seen=max(end_seen,row["until"])
                detail.update(t=t,last_seen=end_seen,confidence=max(detail["confidence"],other["confidence"]))
                db.execute("DELETE FROM entries WHERE id=?",(row["id"],))
            add(v,"ocr","rapidocr",t,end_seen,x["text"],detail)
        for x in d.get("visual",[]):
            add(v,"motion","frame-difference",x["t"],x["t"],"",x)
            if x["cut"]:add(v,"cut","estimated",x["t"],x["t"],"",x)
        song=d.get("music",{})
        for x in song.get("notes",[]):add(v,"pitch_note","RMVPE-estimate",x["t"],x["end"],x["note"],x)
        for t in song.get("beats",[]):add(v,"beat","pulse-estimate",t,t,"",dict(source=song["beat_source"]))
        if song.get("bpm"):add(v,"tempo","tempo-estimate",start,end,str(song["bpm"]),dict(bpm=song["bpm"]))
        sound=d.get("acoustics",{})
        for field,kind,source in [("events","event","yamnet-estimate"),("speakers","speaker","segment-estimate"),("features","sound","measured/estimated-f0")]:
            for x in sound.get(field,[]):
                add(v,kind,source,x["t"],x.get("end",x["t"]+.5),x.get("text",x.get("speaker","")),x|({"clip_start":start} if kind=="speaker" else {}))
        for t,b in sound.get("low_energy_intervals",[]):add(v,"quiet","measured",t,b)
        if "speech_proxy" in sound:add(v,"rate","caption-estimate",start,end,"",sound["speech_proxy"])
        for kind in ("comments","replies"):
            group=d.get(kind,{})
            for x in group.get("sample",[]):
                add(v,kind,"bilibili-community",None,None,x["text"],{k:a for k,a in x.items() if k!="pictures"}|{"root":group.get("root",x.get("root"))},x.get("id") or x.get("root"))
        for i,(t,text) in enumerate(d.get("danmaku",{}).get("sample",[])):
            ids=d["danmaku"].get("ids",[])
            identity=ids[i] if ids else None
            if identity and identity.startswith("dm:"):
                old=db.execute("""SELECT id FROM entries WHERE v=? AND kind='danmaku' AND t=? AND body=?
                     AND identity NOT LIKE 'dm:%' LIMIT 1""",(v,t,text)).fetchone()
                if old:
                    db.execute("UPDATE OR IGNORE entries SET identity=? WHERE id=?",(identity,old[0]))
            add(v,"danmaku","bilibili-community",t,t,text,identity=identity)

def search(v,kind,q,start,end,limit,offset,minimum=0):
    where=["v=?","instr(folded,?)>0"]
    args=[v,q.casefold()]
    if kind!="all":where.append("kind=?");args.append("danmaku" if kind=="density" else kind)
    if start or end:
        where.append("until>=? AND t<?");args.extend([start,end or 864000])
    if minimum:
        where.append("coalesce(json_extract(detail,'$.motion'),json_extract(detail,'$.score'),json_extract(detail,'$.confidence'),0)>=?")
        args.append(minimum)
    cols="id,kind,origin,t,until,body,detail"
    order="t,id"
    if kind=="density":
        cols="cast(t/10 as int)*10 AS bin_start,count(*) AS count"
        order="count DESC,bin_start"
    sql="SELECT "+cols+" FROM entries WHERE "+" AND ".join(where)+(" GROUP BY bin_start" if kind=="density" else "")+" ORDER BY "+order+" LIMIT ? OFFSET ?"
    rows=[dict(r) for r in db.execute(sql,args+[limit+1,offset])]
    for r in rows:
        if "detail" in r:r["detail"]=json.loads(r["detail"])
    return dict(video=v,hits=rows[:limit],next_offset=offset+limit if len(rows)>limit else None,coverage="仅已索引内容；density 为可见弹幕每 10 秒计数，按密度降序")

def history(v,offset):
    if not v:return [dict(x) for x in db.execute("SELECT v,title,duration,updated FROM videos ORDER BY updated DESC LIMIT 25 OFFSET ?",(offset,))]
    row=db.execute("SELECT * FROM videos WHERE v=?",(v,)).fetchone()
    if not row:return {}
    return dict(row)|dict(meta=json.loads(row["meta"] or "null"),counts=dict(db.execute("SELECT kind,count(*) FROM entries WHERE v=? GROUP BY kind",(v,))))

def edit(v,action,note_id,text,start,end):
    with db:
        if not history(v,0):raise ValueError("未收录此视频")
        if action=="forget":
            if db.execute("SELECT 1 FROM jobs WHERE v=? AND state='running'",(v,)).fetchone():raise ValueError("先取消该视频索引")
            db.execute("DELETE FROM jobs WHERE v=?",(v,))
            db.execute("DELETE FROM videos WHERE v=?",(v,))
            return {"forgotten":v}
        if action!="delete" and (not text.strip() or (end and end<start)):raise ValueError("笔记或时间范围无效")
        if action=="add":
            note_id=add(v,"note","model-subjective",start,end or start,text,identity=secrets.token_hex(16))
        else:
            clause=" WHERE v=? AND id=? AND kind='note'"
            result=db.execute("DELETE FROM entries"+clause,(v,note_id)) if action=="delete" else db.execute(
                "UPDATE entries SET t=?,until=?,body=?,folded=?"+clause,(start,end or start,text,text.casefold(),v,note_id))
            if not result.rowcount:raise ValueError("没有对应笔记")
        return {"action":action,"note_id":note_id}

