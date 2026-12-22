"""Time-aligned views of the private observation library. Seconds use [start,end)."""
from bisect import bisect_left
import json,math,hashlib
import library as lib

def bounds(v,start,end,span):
    row=lib.db.execute("SELECT duration,meta,title FROM videos WHERE v=?",(v,)).fetchone()
    if not row:raise ValueError("尚未收录该分 P。可先请求媒体，或使用 video_timeline(collect=True)。")
    stop=min(end or row["duration"],row["duration"])
    if not start<stop:raise ValueError("时间段为空或超出视频范围")
    right=min(stop,start+span)
    meta=json.loads(row["meta"] or "{}")
    result=dict(video=v,title=row["title"],duration=row["duration"],range=[start,right],
                next_start=right if right<stop else None)
    return result,[c for c in meta.get("chapters",[]) if c.get("start") is not None and
                   c["start"]<right and (c.get("end") or row["duration"])>start]

def bins(start,end,step):
    return [dict(start=round(start+i*step,6),end=round(min(end,start+(i+1)*step),6))
            for i in range(math.ceil((end-start)/step)) if start+i*step<end-1e-7]

def sample_times(v,start,end):
    # Older single-frame requests may only have retained images. Never expand their
    # requested time ranges into imagined sample timestamps.
    points=set()
    for r in lib.db.execute("""SELECT t,kind,detail FROM entries WHERE v=? AND kind IN ('frame','interval')
                                AND t<? AND until>=?""",(v,end,start)):
        if r["kind"]=="frame":points.add(r["t"])
        else:
            obj=json.loads(r["detail"])
            if isinstance(obj,dict):
                points.update(obj.get("times_seconds",[]))
                points.update(obj.get("detail_times",[]))
    return sorted(t for t in points if start<=t<end)

def media_ranges(v,start,end):
    """Clip delivered WAVs, caption cues and opaque MP4 resources independently."""
    groups={"audio":[],"subtitle":[],"mp4":[]}
    for row in lib.db.execute("""SELECT kind,t,until,detail FROM entries WHERE v=? AND
            (kind='subtitle' OR kind='interval') AND t<? AND until>?""",
            (v,end,start)):
        left,right=row["t"],row["until"]
        kind=row["kind"]
        if kind=="interval":
            detail=json.loads(row["detail"])
            if not isinstance(detail,dict):continue
            if detail.get("audio_range"):
                kind="audio"
                left,right=detail["audio_range"]
            elif detail.get("media")=="mp4":
                kind="mp4"
            else:
                continue
        if left<end and right>start and right>left:
            groups[kind].append((max(start,left),min(end,right)))
    result={}
    for kind,ranges in groups.items():
        merged=[]
        for left,right in sorted(ranges):
            if merged and left<=merged[-1][1]+1e-6:
                merged[-1][1]=max(merged[-1][1],right)
            else:
                merged.append([left,right])
        result[kind+"_ranges"]=merged[:48]
        result[kind+"_seconds"]=round(sum(right-left for left,right in merged),6)
        if len(merged)>48:result[kind+"_ranges_truncated"]=True
    return result

def coverage(v,start,end,step):
    out,chapters=bounds(v,start,end,step*24)
    right=out["range"][1]
    points=sample_times(v,start,right)
    out.update(media_ranges(v,start,right))
    cuts=[r[0] for r in lib.db.execute("SELECT DISTINCT t FROM entries WHERE v=? AND kind='cut' AND t>=? AND t<? ORDER BY t",(v,start,right))]
    rows=bins(start,right,step)
    for b in rows:
        a,z=b["start"],b["end"]
        times=points[bisect_left(points,a):bisect_left(points,z)]
        changes=cuts[bisect_left(cuts,a):bisect_left(cuts,z)]
        b.update(frame_count=len(times),sample_times=times[:24],cut_count=len(changes),cuts=changes[:8])
        if len(times)>24:b["sample_times_truncated"]=True
        edges=[a,*times,z]
        b["largest_gap_s"]=round(max(y-x for x,y in zip(edges,edges[1:])),3)
        b["status"]="sampled" if times else "no_recorded_frame"
        if chapters:b["chapters"]=[c.get("title") for c in chapters if c["start"]<z and (c.get("end") or right)>a][:5]
    out.update(bins=rows,chapters=chapters[:32],chapters_truncated=len(chapters)>32,
               sampled_bins=sum(bool(b["frame_count"]) for b in rows),known_frame_times=len(points),
               caution="画面按取样点去重，含局部画面。audio 为返回的 WAV，subtitle 为入库字幕条目，mp4 为交付的资源。每格最多列 24 个点，全页每类最多列 48 个区间，计数含全部。历史记录可能不全。")
    return out

def aligned(v,start,end,step,images):
    out,chapters=bounds(v,start,end,min(60,step*12))
    right=out["range"][1]
    rows=bins(start,right,step)
    points=sample_times(v,start,right)
    retained=list(lib.db.execute("""SELECT id,t,detail FROM entries WHERE v=? AND kind='frame'
                    AND t>=? AND t<? ORDER BY t,id""",(v,start,right)))
    chosen=[]
    if images and retained:
        # Spread the available frames across the requested interval.
        pool=retained.copy()
        n=min(images,len(pool))
        for i in range(n):
            center=start+(i+.5)*(right-start)/n
            best=min(pool,key=lambda x:abs(x["t"]-center))
            chosen.append(best)
            pool.remove(best)
        chosen.sort(key=lambda x:x["t"])
    for b in rows:
        a,z=b["start"],b["end"]
        samples=points[bisect_left(points,a):bisect_left(points,z)]
        b.update(sample_count=len(samples),sample_times=samples[:8],
                 frames=[dict(id=r["id"],t=r["t"],region=json.loads(r["detail"]),attached=r in chosen,subtitles=[])
                         for r in retained if a<=r["t"]<z])
    kinds=("subtitle","speaker","event","danmaku","ocr","cut","sound","tempo","quiet","note")
    for k in kinds:
        for r in lib.db.execute("""SELECT t,until,body,origin,detail FROM entries WHERE v=? AND kind=?
            AND t<? AND (until>? OR t>=?) ORDER BY t,id""",(v,k,right,start,start)):
            t,u=r["t"],r["until"]
            first=max(0,int((t-start)//step))
            last=min(len(rows),max(first+1,math.ceil((u-start)/step)))
            for i in range(first,last):
                b=rows[i]
                if k=="danmaku":b["danmaku_count"]=b.get("danmaku_count",0)+1
                if k=="sound":
                    db=json.loads(r["detail"]).get("dbfs")
                    if db is not None:b["peak_dbfs"]=max(b.get("peak_dbfs",db),db)
                    continue
                if k=="subtitle":
                    # Match before the per-bin excerpt cap, using half-open cue boundaries.
                    for f in b["frames"]:
                        if t<=f["t"]<u:
                            cue=dict(t=t,end=u,source=r["origin"],text=r["body"][:160])
                            if cue in f["subtitles"]:continue
                            if len(f["subtitles"])<4:f["subtitles"].append(cue)
                            else:f["subtitles_truncated"]=True
                items=b.setdefault(k,[])
                if len(items)>=(5 if k=="subtitle" else 3):
                    b.setdefault("more",{})[k]=b.get("more",{}).get(k,0)+1
                    continue
                item=dict(t=t,source=r["origin"])
                if u>t:item["end"]=u
                if r["body"]:item["text"]=r["body"][:160]
                if k in ("speaker","event","ocr"):
                    detail=json.loads(r["detail"]) or {}
                    for name in ("score","clip_start","confidence","box"):
                        if name in detail:item[name]=detail[name]
                items.append(item)
    out.update(timeline=rows,chapters=chapters[:12],images_returned=len(chosen),
               caution="仅合并已入库证据。缺项不代表不存在，跨格事件可重复。弹幕是观众反应，讲者编号只在 clip_start 相同的分段内可比，note 是主观笔记。")
    return out,[(r["id"],r["t"],lib.db.execute("SELECT image FROM entries WHERE id=?",(r["id"],)).fetchone()[0]) for r in chosen]

def chat_scope(mcp):
    ctx=mcp.get_context().request_context
    meta=ctx.meta.model_dump(by_alias=True) if ctx.meta else {}
    for key in ("openai/conversationId","openai/session"):
        value=meta.get(key)
        if isinstance(value,str) and 0<len(value)<=512:
            return "h_"+hashlib.sha256((key+"|"+value).encode()).hexdigest()
    return None

def position(bv,page,start,scope):
    v=lib.key(bv,page) if bv else None
    if start is not None and not v:raise ValueError("指定起点时请提供 BV 号和分 P")
    if not v and page!=1:raise ValueError("指定分 P 时请同时提供 BV 号")
    row=lib.db.execute("""SELECT r.v,r.pos,d.duration FROM chat_resume r JOIN videos d ON d.v=r.v
                          WHERE r.scope=? AND (? IS NULL OR r.v=?) ORDER BY r.rowid DESC LIMIT 1""",(scope,v,v)).fetchone()
    if start is not None:return v,start
    if not row:
        if v:return v,0
        raise ValueError("本会话没有可用位置。请传本聊天上次的 continuation.cursor，或用 bv、page、start 明确起点。")
    return row["v"],row["pos"] if row["pos"]<row["duration"]-1e-6 else None

def resume_context(v,start):
    """Build compact context when resuming a video past 0s (chapter, recent lines, thought/note)."""
    if not start or start<=0:return None
    row=lib.db.execute("SELECT duration,meta,title FROM videos WHERE v=?",(v,)).fetchone()
    if not row:return None
    duration=row["duration"] or 0
    meta=json.loads(row["meta"] or "{}")
    ctx=dict(resumed_from=round(float(start),1))
    if duration>0:
        ctx["watched_pct"]=round(min(100.0,float(start)/duration*100.0),1)
    chapters=meta.get("chapters") or []
    cur_ch=next((c for c in chapters if c.get("start") is not None and c["start"]<=start<(c.get("end") or duration)),None)
    if cur_ch:
        ctx["chapter"]=dict(title=cur_ch.get("title"),start=cur_ch.get("start"),end=cur_ch.get("end"))
    next_ch=next((c for c in chapters if c.get("start") is not None and c["start"]>start),None)
    if next_ch:
        ctx["next_chapter"]=dict(title=next_ch.get("title"),start=next_ch.get("start"))
    subs=list(lib.db.execute("""SELECT t,body FROM entries WHERE v=? AND kind='subtitle'
        AND t<? AND until>=? ORDER BY t DESC LIMIT 3""",(v,start,max(0.0,start-25.0))))
    if subs:
        ctx["prev_subtitles"]=[[round(r["t"],1),(r["body"] or "")[:120]] for r in reversed(subs)]
    prow=lib.db.execute("SELECT thought FROM progress WHERE v=?",(v,)).fetchone()
    if prow and (prow["thought"] or "").strip():
        ctx["last_thought"]=prow["thought"].strip()[:200]
    nrow=lib.db.execute("SELECT body FROM entries WHERE v=? AND kind='note' ORDER BY id DESC LIMIT 1",(v,)).fetchone()
    if nrow and (nrow["body"] or "").strip():
        ctx["last_note"]=nrow["body"].strip()[:200]
    return ctx

