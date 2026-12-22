"""Private single-owner observation store. No browser sessions, credentials or raw media."""
import os, sqlite3, json, time, re, base64, secrets
from media import srt_rows

import profiles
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
"""

class Library:
    """Select a separate DB by request, including detached indexer jobs."""
    def __init__(self):
        self.connections={}
        for name in profiles.PROFILES:
            file="library.sqlite" if name=="owner" else "library-assistant.sqlite"
            conn=sqlite3.connect(os.path.join(os.environ["STATE_DIRECTORY"],file))
            conn.row_factory=sqlite3.Row
            conn.executescript(SCHEMA)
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
    return dict(account=profiles.active.get(),local_only=True,items=[dict(row) for row in rows])

def set_progress(v,position,source,thought=""):
    row=db.execute("SELECT duration FROM videos WHERE v=?",(v,)).fetchone()
    if not row or not 0<=position<=row["duration"]:raise ValueError("需先读取该视频，位置不可超出片长")
    db.execute("""INSERT INTO progress VALUES(?,?,?,?,?) ON CONFLICT(v) DO UPDATE SET
        position=excluded.position,source=excluded.source,updated=excluded.updated,
        thought=CASE WHEN excluded.source='manual' THEN excluded.thought ELSE progress.thought END""",
        (v,position,source,int(time.time()),thought))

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
        detail=d.get("sampling",job.get("region"))
        if mode=="media":
            detail=dict(media=d["media"],region=job.get("region"),times_seconds=[t for t,_ in d["frames"]])
            if d.get("audio_range"):
                detail["audio_range"]=d["audio_range"]
        if mode in ("sample","adaptive","keyframes") and (d["frames"] or d.get("sheets")):
            if not d.get("sampling"):
                detail=dict(layout="single",region=job.get("region"),times_seconds=[t for t,_ in d["frames"]])
            if resume:
                scope=scope or "c_"+secrets.token_hex(12)
                db.execute("INSERT OR REPLACE INTO chat_resume VALUES(?,?,?)",(scope,v,end))
                db.execute("DELETE FROM chat_resume WHERE rowid IN (SELECT rowid FROM chat_resume ORDER BY rowid DESC LIMIT -1 OFFSET 2048)")
                done=end>=d["duration"]-1e-6
                d["continuation"]=dict(bv=d["bvid"],page=d["page"],start=None if done else end,finished=done)
                d["continuation"]["scope"]="chat" if scope.startswith("h_") else "cursor"
                if scope.startswith("c_"):d["continuation"]["cursor"]=scope
        if mode not in ("metadata","replies","audience"):
            add(v,"interval","tool",start,min(end,d.get("subtitle_next_start") or end) if mode=="info" else end,mode,detail)
        # Analysis positions are local bookmarks, never Bilibili playback heartbeats.
        if mode=="media" and d.get("audio_range"):
            set_progress(v,min(d["duration"],d["audio_range"][1]),"audio_end")
        elif (resume or mode=="media") and d["frames"]:
            set_progress(v,max(t for t,_ in d["frames"]),"sample_point")
        elif resume and d.get("sampling",{}).get("times_seconds"):
            set_progress(v,max(d["sampling"]["times_seconds"]),"sample_point")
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

