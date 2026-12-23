"""Personal writing lives alongside observations in each account's SQLite database."""
import json
import secrets
import sqlite3
import time

KINDS=("note","diary","feedback")
FIELDS=("revised","assessment","decision","lesson")
PERSONAL="kind IN ('note','diary','feedback')"

def setup(db):
    # NULL entries.v is an independent diary/feedback entry. Existing note IDs stay valid.
    db.executescript(f"""
        CREATE INDEX IF NOT EXISTS personal_entries ON entries(id) WHERE {PERSONAL};
        CREATE TABLE IF NOT EXISTS memory_links(
            a INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
            b INTEGER NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
            PRIMARY KEY(a,b), CHECK(a<b));
        CREATE INDEX IF NOT EXISTS memory_backlinks ON memory_links(b,a);
    """)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='memory_fts'").fetchone():return
    # Trigrams support unsegmented Chinese. Older SQLite builds can still use instr.
    try:
        db.executescript(f"""
            BEGIN IMMEDIATE;
            CREATE VIRTUAL TABLE memory_fts USING fts5(folded,tokenize='trigram');
            INSERT INTO memory_fts(rowid,folded) SELECT id,folded FROM entries WHERE {PERSONAL};
            CREATE TRIGGER memory_insert AFTER INSERT ON entries WHEN new.{PERSONAL} BEGIN
                INSERT INTO memory_fts(rowid,folded) VALUES(new.id,new.folded);
            END;
            CREATE TRIGGER memory_edit AFTER UPDATE OF folded ON entries WHEN new.{PERSONAL} BEGIN
                UPDATE memory_fts SET folded=new.folded WHERE rowid=new.id;
            END;
            CREATE TRIGGER memory_delete AFTER DELETE ON entries WHEN old.{PERSONAL} BEGIN
                DELETE FROM memory_fts WHERE rowid=old.id;
            END;
            COMMIT;
        """)
    except sqlite3.OperationalError as exc:
        db.rollback()
        if not any(msg in str(exc) for msg in ("no such module: fts5","no such tokenizer: trigram")):raise

def _get(db,ident):
    row=db.execute(f"SELECT * FROM entries WHERE id=? AND {PERSONAL}",(ident,)).fetchone()
    if not row:raise ValueError("该账号下没有这条记忆")
    return row

def edit(db,v,action,note_id,text,start,end,*,kind=None,related_id=0,channel=None,
         draft_id=None,snapshot=None,**fields):
    if action not in ("add","update","delete","link","unlink"):raise ValueError("无效操作")
    if action=="add" and note_id:raise ValueError("新增记忆无需 note_id")
    if not db.in_transaction:db.execute("BEGIN IMMEDIATE")
    old=_get(db,note_id) if action!="add" else None
    if old:
        if (kind and kind!=old["kind"]) or (v and old["v"]!=v):raise ValueError("记忆类型或视频不匹配")
        kind,v=old["kind"],old["v"]
    kind=kind or "note"
    result=dict(action=action,kind=kind,note_id=note_id)
    if action=="delete":
        db.execute("DELETE FROM entries WHERE id=?",(note_id,))
        return result
    if action in ("link","unlink"):
        if note_id==related_id:raise ValueError("不能关联自身")
        _get(db,related_id)
        pair=tuple(sorted((note_id,related_id)))
        sql="INSERT OR IGNORE INTO memory_links VALUES(?,?)" if action=="link" else "DELETE FROM memory_links WHERE a=? AND b=?"
        return dict(result,related_id=related_id,changed=bool(db.execute(sql,pair).rowcount))
    if related_id:raise ValueError("建立或解除关联用 link/unlink")
    if kind not in KINDS or (kind=="note" and not v) or (kind=="diary" and v):
        raise ValueError("视频笔记需要 bv，独立日记用 kind=diary 且不传 bv")
    now=int(time.time())
    info=(json.loads(old["detail"] or "null") or {}) if old else dict(created=now)
    info["updated"]=now
    fields={k:val.strip() for k,val in fields.items() if k in FIELDS and val is not None}
    if kind!="feedback" and (fields or channel or draft_id or snapshot):
        raise ValueError("反馈字段仅供 kind=feedback 使用")
    if kind=="feedback":
        if old and (draft_id or snapshot or (text is not None and text!=old["body"])):
            raise ValueError("原稿保留，修改稿请用 revised")
        if snapshot:
            if text is not None and text!=snapshot["message"]:raise ValueError("原稿与草稿不一致")
            if channel and channel!=snapshot["action"]:raise ValueError("草稿类型不符")
            channel,text=snapshot["action"],snapshot["message"]
            info["draft_id"]=draft_id
            info["context"]=snapshot.get("context","")
            if "time_seconds" in snapshot:start=end=snapshot["time_seconds"]
        elif draft_id:raise ValueError("未读取草稿")
        if old and channel and channel!=info["channel"]:raise ValueError("不能更改原稿类型")
        if not old:
            if channel not in ("comment","reply","danmaku"):raise ValueError("反馈需指定 channel 或提供 draft_id")
            info["channel"]=channel
        info.update(fields)
    if text is None and old:text=old["body"]
    if not text or not text.strip() or "\0" in text:raise ValueError("请提供正文或反馈原稿")
    if v:
        if not db.execute("SELECT 1 FROM videos WHERE v=?",(v,)).fetchone():
            if not snapshot:raise ValueError("未收录此视频")
            # A draft can predate any viewing. Register only its known metadata, no progress.
            db.execute("INSERT INTO videos(v,title,updated) VALUES(?,?,?)",(v,snapshot.get("title",""),now))
        if start is None:start=old["t"] if old else 0
        if end is None and old and start==old["t"]:end=old["until"]
        end=end or start
        if end<start:raise ValueError("时间范围无效")
    else:
        if start or end:raise ValueError("时间码需要关联视频")
        start=end=None
    folded="\n".join([text]+[info.get(k,"") for k in (*FIELDS,"context")]).casefold().rstrip()
    values=(start,end,text,folded,json.dumps(info,ensure_ascii=False))
    if old:
        db.execute("UPDATE entries SET t=?,until=?,body=?,folded=?,detail=? WHERE id=?",(*values,note_id))
    else:
        result["note_id"]=db.execute("""INSERT INTO entries(v,kind,origin,identity,t,until,body,folded,detail)
            VALUES(?,?,?,?,?,?,?,?,?)""",(v,kind,"model-subjective",secrets.token_hex(16),*values)).lastrowid
    return result

NEIGHBORS="SELECT b FROM memory_links WHERE a=? UNION ALL SELECT a FROM memory_links WHERE b=?"

def search(db,*,keyword="",kind="all",v=None,note_id=0,related_to=0,draft_id=None,limit=10,offset=0):
    clauses=["e."+PERSONAL]
    args=[]
    for column,value in (("kind",kind if kind!="all" else None),("v",v),("id",note_id)):
        if value:
            clauses.append("e."+column+"=?")
            args.append(value)
    if related_to:
        clauses.append("e.id IN ("+NEIGHBORS+")")
        args.extend((related_to,related_to))
    if draft_id:
        clauses.append("json_extract(e.detail,'$.draft_id')=?")
        args.append(draft_id)
    terms=list(dict.fromkeys(keyword.casefold().split()))
    if len(terms)>12 or "\0" in keyword:raise ValueError("请提供最多 12 个关键词")
    fts=db.execute("SELECT 1 FROM sqlite_master WHERE name='memory_fts'").fetchone()
    for term in terms:
        if fts and len(term)>=3:
            predicate="e.id IN (SELECT rowid FROM memory_fts WHERE memory_fts MATCH ?)"
            args.append('"'+term.replace('"','""')+'"')
        else:
            predicate="instr(e.folded,?)>0"
            args.append(term)
        clauses.append("("+predicate+" OR instr(lower(v.title),?)>0 OR instr(lower(v.uploader),?)>0)")
        args.extend((term,term))
    rows=db.execute("""SELECT e.id,e.kind,e.v,e.t,e.until,e.body,e.detail,e.origin,v.title,v.uploader
        FROM entries e LEFT JOIN videos v ON v.v=e.v WHERE """+" AND ".join(clauses)+
        " ORDER BY e.id DESC LIMIT ? OFFSET ?",(*args,limit+1,offset)).fetchall()
    hits=[]
    for r in rows[:limit]:
        ident=r["id"]
        info=json.loads(r["detail"] or "null") or {}
        item=dict(note_id=ident,kind=r["kind"],origin=r["origin"],created=info.get("created"),updated=info.get("updated"))
        if r["v"]:
            bv,page=r["v"].split(":")
            item.update(bv=bv,page=int(page),title=r["title"],uploader=r["uploader"],start=r["t"],end=r["until"])
        if r["kind"]=="feedback":
            item.update(channel=info["channel"],draft_id=info.get("draft_id"))
        if note_id:
            item.update(info)
            item["original" if r["kind"]=="feedback" else "text"]=r["body"]
        else:
            parts=[("original" if r["kind"]=="feedback" else "text",r["body"])]
            parts.extend((k,info[k]) for k in (*FIELDS,"context") if info.get(k))
            label,body=next(((k,b) for k,b in parts if any(t in b.casefold() for t in terms)),parts[0])
            pos=min((body.casefold().find(t) for t in terms if t in body.casefold()),default=0)
            begin=max(0,pos-60)
            item.update(field=label,excerpt=body[begin:begin+240],more=len(body)>240 or len(parts)>1)
        links=[row[0] for row in db.execute(NEIGHBORS+" LIMIT 21",(ident,ident))]
        item.update(related_ids=links[:20],more_links=len(links)>20)
        hits.append(item)
    return dict(hits=hits,next_offset=offset+limit if len(rows)>limit else None)
