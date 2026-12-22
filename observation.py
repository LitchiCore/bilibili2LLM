"""Private per-video cache, viewer contributions and frame selection."""
import array, hashlib, json, math, os, re, shutil, time
from pathlib import Path
from xml.etree import ElementTree
from PIL import Image, ImageChops, ImageStat, ImageOps, ImageDraw, ImageFont
import base64
import emote_sheet
from io import BytesIO
from urllib.parse import urlsplit

TTL=1800
MAX_BYTES=2_000_000_000
def prune(root,clear=False):
    total=0
    now=time.time()
    for d in sorted(root.iterdir(),key=lambda p:p.stat().st_mtime,reverse=True):
        if d.is_symlink(): continue
        if d.is_file():
            size=d.stat().st_size
            if clear or d.suffix==".tmp" or now-d.stat().st_mtime>TTL or total+size>MAX_BYTES:
                d.unlink(missing_ok=True)
            else: total+=size
            continue
        if not re.fullmatch("[0-9a-f]{64}",d.name): continue
        size=sum(p.stat().st_size for p in d.iterdir() if p.is_file())
        if clear or now-d.stat().st_mtime>TTL or total+size>MAX_BYTES:
            shutil.rmtree(d)
        else: total+=size

def cache_dir(bv,page,session,default):
    key=f"v5:{session.name}:{bv}:{page}:{session.stat().st_mtime_ns if session.exists() else 0}"
    d=Path(os.environ.get("CACHE_DIRECTORY",default))/hashlib.sha256(key.encode()).hexdigest()
    d.mkdir(mode=0o700,exist_ok=True)
    os.utime(d,None)
    for f in d.iterdir():
        try:age=time.time()-f.stat().st_mtime
        except FileNotFoundError:continue
        if age>(100 if f.name.endswith(".part") else TTL):
            f.unlink(missing_ok=True)
    return d

def save(path,raw):
    part=path.with_name(path.name+f".{os.getpid()}.part")
    part.write_bytes(raw)
    part.replace(path)

def cached_json(path,fn,hits,label):
    try:
        data=json.loads(path.read_bytes())
    except FileNotFoundError:
        data=fn()
        save(path,json.dumps(data,ensure_ascii=False).encode())
    else:
        hits.add(label)
    return data

def comment_page(aid,sort,page,folder,fetch,hits):
    def load():
        tmp=folder/f"replies-{os.getpid()}.part"
        try:
            fetch(f"https://api.bilibili.com/x/v2/reply?type=1&oid={aid}&sort={sort}&pn={page}&ps=20",
                  tmp,5_000_000,comment_auth=True)
            payload=json.loads(tmp.read_bytes())
            if payload["code"]!=0: raise ValueError("comments unavailable")
            data=payload["data"]
            upper_mid=(data.get("upper") or {}).get("mid")
            rows=[]
            for r in data.get("replies") or []:
                row=dict(author=((r.get("member") or {}).get("uname") or "").strip()[:60],
                         text=r["content"]["message"][:500],likes=r["like"],time_unix=r.get("ctime"),
                         root=str(r["rpid"]),replies=r.get("rcount",0),_emotes=emote_sheet.comment_tokens(r["content"]),
                         pictures=[p.get("img_src","") for p in (r["content"].get("pictures") or [])[:20]])
                if upper_mid and r.get("mid")==upper_mid: row["is_up"]=True
                rows.append(row)
            return dict(rows=rows,total=int(data["page"]["count"]))
        finally:
            tmp.unlink(missing_ok=True)
    path=folder/f"reply-thread-v3-{sort}-{page}.json"
    if path.exists() and time.time()-path.stat().st_mtime>300: path.unlink()
    return cached_json(path,load,hits,"comments")

def comments(job,aid,folder,fetch,hits):
    order=job.get("comment_sort","hot")
    limit,offset=job.get("comment_limit",20),job.get("comment_offset",0)
    result=dict(source="B站一级评论，整片范围，非对白",order=order,offset=offset,requested=limit,sample=[])
    pos=offset
    started=time.monotonic()
    while len(result["sample"])<limit:
        page,skip=divmod(pos,20)
        try:
            if time.monotonic()-started>12: raise TimeoutError()
            data=comment_page(aid,2 if order=="hot" else 0,page+1,folder,fetch,hits)
        except Exception:
            result["error"]="评论分页暂不可用，可从 next_offset 重试"
            result["next_offset"]=pos
            break
        result["reported_total"]=data["total"]
        rows=data["rows"][skip:skip+limit-len(result["sample"])]
        result["sample"].extend(rows)
        pos+=len(rows)
        if pos>=data["total"] or not rows or (len(data["rows"])<20 and skip+len(rows)>=len(data["rows"])):
            result["next_offset"]=None
            if pos<data["total"]: result["note"]="平台只返回了部分评论，请检查登录状态。"
            break
        result["next_offset"]=pos
    result["returned"]=len(result["sample"])
    return result

def picture_url(value):
    u=urlsplit(value)
    if u.scheme not in ("http","https","") or not re.fullmatch(r"i[0-9]+\.hdslb\.com",u.netloc):
        raise ValueError("invalid picture host")
    if not re.fullmatch(r"/bfs/(?:[a-zA-Z0-9_-]+/){1,3}[a-zA-Z0-9_-]+\.(?:jpg|jpeg|png|webp|gif|avif)",u.path,re.I):
        raise ValueError("invalid picture path")
    return "https://"+u.netloc+u.path

def animation_sheet(im):
    """Use composited frames and their display times, with bounded decode work."""
    starts=[]
    elapsed=0
    cap=min(240,120_000_000//(im.width*im.height))
    truncated=False
    for index in range(cap+1):
        try: im.seek(index)
        except EOFError: break
        if index==cap:
            truncated=True
            break
        starts.append(elapsed)
        elapsed+=max(10,int(im.info.get("duration") or 100))
    if len(starts)<2:
        im.seek(0)
        return im.convert("RGB"),None
    count=min(6,len(starts))
    chosen=[0]
    for i in range(1,count-1):
        target=starts[-1]*i/(count-1)
        chosen.append(min(range(chosen[-1]+1,len(starts)-(count-i-1)),key=lambda k:abs(starts[k]-target)))
    chosen.append(len(starts)-1)
    cols=min(3,count)
    w,h=408,376
    sheet=Image.new("RGB",(cols*w,((count+cols-1)//cols)*h),"#17202a")
    draw=ImageDraw.Draw(sheet)
    font=ImageFont.load_default(size=20)
    for i,idx in enumerate(chosen):
        im.seek(idx)
        frame=im.convert("RGBA")
        frame.thumbnail((w-6,h-38))
        x,y=i%cols*w,i//cols*h
        sheet.paste(frame,(x+(w-frame.width)//2,y+(h-32-frame.height)//2),frame)
        draw.text((x+10,y+h-29),f"#{idx+1}   {starts[idx]/1000:.3f} s",fill="white",font=font)
    return sheet,dict(format=im.format,decoded_frames=len(starts),duration_ms=elapsed,
        truncated=truncated,frame_numbers=[n+1 for n in chosen],timestamps_ms=[starts[n] for n in chosen],
        layout="从左到右、从上到下，时间相对于动图开头")

def picture_jpeg(src,folder,fetch,hits):
    url=picture_url(src)
    path=folder/("pic2-"+hashlib.sha256(url.encode()).hexdigest()+".jpg")
    meta=path.with_suffix(".json")
    if path.exists():
        hits.add("comment_images")
        return path.read_bytes(),json.loads(meta.read_bytes()) if meta.exists() else None
    tmp=folder/f"picture-{os.getpid()}-{hashlib.sha256(url.encode()).hexdigest()[:12]}.part"
    try:
        fetch(url,tmp,9_000_000)
        with Image.open(tmp,formats=["JPEG","PNG","WEBP","GIF","AVIF"]) as im:
            if im.width*im.height>32_000_000: raise ValueError("oversize")
            motion=None
            if im.format=="GIF" or getattr(im,"is_animated",False):
                im,motion=animation_sheet(im)
            im.thumbnail((1280,2400))
            im=ImageOps.exif_transpose(im).convert("RGB")
            for quality in (83,70,55):
                buf=BytesIO()
                im.save(buf,"JPEG",quality=quality)
                if buf.tell()<=420000: break
                im.thumbnail((960,1600))
            if buf.tell()>420000: raise ValueError("oversize")
            if motion: save(meta,json.dumps(motion).encode())
            save(path,buf.getvalue())
            return buf.getvalue(),motion
    finally:
        tmp.unlink(missing_ok=True)

def attach_pictures(job,out,folder,fetch,hits):
    data=out["comments"]
    entries=[]
    for i,row in enumerate(data["sample"],start=data["offset"]+1):
        pics=row.pop("pictures",[])
        row.update(number=i,image_count=len(pics),image_offset=len(entries) if pics else None)
        offsets=[len(entries)+n for n,url in enumerate(pics) if isinstance(url,str) and url.lower().split("?")[0].endswith(".gif")]
        if offsets: row["gif_image_offsets"]=offsets
        entries.extend((i,j,src) for j,src in enumerate(pics,1))
    data["images_in_batch"]=len(entries)
    emote_sheet.attach(job,out,"comments",folder,fetch,hits)
    limit=job.get("comment_images",0)
    if not limit: return
    offset=job.get("image_offset",0)
    started=time.monotonic()
    images=[]
    failed=[]
    for number,index,src in entries[offset:offset+limit]:
        if time.monotonic()-started>14: break
        try:
            raw,motion=picture_jpeg(src,folder,fetch,hits)
            if motion:
                data.setdefault("animations",[]).append(dict(comment=number,picture=index,**motion))
            images.append([number,index,base64.b64encode(raw).decode()])
        except Exception: failed.append([number,index])
    pos=offset+len(images)+len(failed)
    data.update(images_returned=len(images),images_failed=failed,
                next_image_offset=pos if pos<len(entries) else None)
    out["comment_pictures"]=images

def danmaku_hotspots(items,duration,limit=5):
    """Find top visible-danmaku density peaks for long videos (>= 180s)."""
    if not items or not duration or duration<180: return []
    bin_size=30 if duration>=1800 else 15
    bins={}
    for row in items:
        t,text=row[0],(row[1] or "").strip()
        if t<0 or t>=duration: continue
        b=int(t//bin_size)*bin_size
        entry=bins.setdefault(b,[0,[]])
        entry[0]+=1
        if text and len(text)<=40 and text not in entry[1] and len(entry[1])<2:
            entry[1].append(text)
    ranked=sorted(((cnt,b,texts) for b,(cnt,texts) in bins.items() if cnt>=3),
                  key=lambda x:(-x[0],x[1]))[:limit]
    return [dict(t=b,end=min(round(float(duration),1),b+bin_size),count=cnt,sample=texts)
            for cnt,b,texts in ranked]

def audience(job,out,folder,fetch,hits,cid,*,activity=None):
    """Return viewer content without account details or authentication metadata."""
    want=job.get("community","none")
    if want=="none": return
    if want=="auto":
        is_immersive_media=job.get("mode")=="media" and job.get("preset")=="immersive"
        if job.get("mode") not in ("adaptive","sample","keyframes") and not is_immersive_media: return
        start,stop=out["range"]
        def read_auto(url,name):
            path=folder/name
            if not path.exists():
                tmp=folder/f"{name}.{os.getpid()}.part"
                fetch(url,tmp,5_000_000)
                tmp.replace(path)
            else: hits.add(name)
            return path.read_bytes()
        try:
            if not str(cid).isdigit(): raise ValueError()
            raw=read_auto(f"https://comment.bilibili.com/{cid}.xml","danmaku")
            if b"<!DOCTYPE" in raw.upper(): raise ValueError()
            all_items=sorted((round(float(d.attrib["p"].split(",")[0]),3),(d.text or "")[:120],
                          "dm:"+d.attrib["p"].split(",")[7] if len(d.attrib["p"].split(","))>7 and d.attrib["p"].split(",")[7] not in ("","0") else str(i))
                         for i,d in enumerate(ElementTree.fromstring(raw).findall("d")))
            if out.get("duration",0)>=180 and (job.get("start",0)==0 or job.get("include_hotspots")):
                spots=danmaku_hotspots(all_items,out["duration"])
                if spots: out["danmaku_hotspots"]=spots
            items=[i for i in all_items if start<=i[0]<stop]
            if activity is not None:activity.extend(i[0] for i in items)
            dm_limit=int(job.get("auto_danmaku_limit",15))
            if items and dm_limit>0:
                ordered=spread_order(items)
                batch=sorted(ordered[:dm_limit])
                out["danmaku"]=dict(source="B站可见弹幕池，非历史全集，非对白",available_in_range=len(items),
                    requested=dm_limit,returned=len(batch),offset=0,order="spread",
                    next_offset=len(batch) if len(batch)<len(items) else None,
                    sample=[x[:2] for x in batch],ids=[x[2] for x in batch])
        except Exception: pass
        if not is_immersive_media and job.get("start",0)==0 and job.get("end",0)==0 and not out.get("auto_focused_from_url_timestamp"):
            try:
                view=json.loads(read_auto("https://api.bilibili.com/x/web-interface/view?bvid="+out["bvid"],"view"))
                aid=int(view["data"]["aid"])
                cjob=dict(comment_sort="hot",comment_limit=5,comment_offset=0,comment_images=0)
                res=comments(cjob,aid,folder,fetch,hits)
                if "error" not in res and res.get("sample"):
                    out["comments"]=res
                    attach_pictures(cjob,out,folder,fetch,hits)
            except Exception: pass
        return
    start,stop=out["range"]
    def read(url,name):
        path=folder/name
        if not path.exists():
            tmp=folder/f"{name}.{os.getpid()}.part"
            fetch(url,tmp,5_000_000)
            tmp.replace(path)
        else: hits.add(name)
        return path.read_bytes()
    if want in ("danmaku","both"):
        try:
            if not str(cid).isdigit(): raise ValueError()
            raw=read(f"https://comment.bilibili.com/{cid}.xml","danmaku")
            if b"<!DOCTYPE" in raw.upper(): raise ValueError()
            all_items=sorted((round(float(d.attrib["p"].split(",")[0]),3),(d.text or "")[:120],
                          "dm:"+d.attrib["p"].split(",")[7] if len(d.attrib["p"].split(","))>7 and d.attrib["p"].split(",")[7] not in ("","0") else str(i))
                         for i,d in enumerate(ElementTree.fromstring(raw).findall("d")))
            if out.get("duration",0)>=180 and (job.get("start",0)==0 or job.get("include_hotspots")):
                spots=danmaku_hotspots(all_items,out["duration"])
                if spots: out["danmaku_hotspots"]=spots
            items=[i for i in all_items if start<=i[0]<stop]
            if activity is not None:activity.extend(i[0] for i in items)
            limit,offset=job.get("danmaku_limit",50),job.get("danmaku_offset",0)
            order=job.get("danmaku_order","spread")
            if order=="spread":
                # Fixed ordering makes pagination independent of the requested batch size.
                items=spread_order(items)
            batch=sorted(items[offset:offset+limit])
            pos=offset+len(batch)
            out["danmaku"]=dict(source="B站可见弹幕池，非历史全集，非对白",available_in_range=len(items),
                requested=limit,returned=len(batch),offset=offset,order=order,
                next_offset=pos if pos<len(items) else None,sample=[x[:2] for x in batch],ids=[x[2] for x in batch])
        except Exception: out["danmaku"]={"error":"弹幕暂不可用"}
    if want in ("comments","both"):
        try:
            view=json.loads(read("https://api.bilibili.com/x/web-interface/view?bvid="+out["bvid"],"view"))
            aid=int(view["data"]["aid"])
            out["comments"]=comments(job,aid,folder,fetch,hits)
            attach_pictures(job,out,folder,fetch,hits)
        except Exception: out["comments"]={"error":"评论暂不可用"}

def spread_order(items):
    from collections import deque
    from bisect import bisect_left
    # Split the time span, not the number of messages. Equal-time runs split by count.
    stamps=[r[0] if isinstance(r,(tuple,list)) else r for r in items]
    spans=deque([(0,len(items))])
    result=[]
    while spans:
        lo,hi=spans.popleft()
        if lo>=hi: continue
        if stamps[lo]==stamps[hi-1]:
            mid=(lo+hi)//2
        else:
            center=(stamps[lo]+stamps[hi-1])/2
            mid=bisect_left(stamps,center,lo,hi)
            if mid>lo and center-stamps[mid-1]<stamps[mid]-center:mid-=1
        result.append(items[mid])
        spans.extend(((lo,mid),(mid+1,hi)))
    return result

def rms(pcm):
    return round(10*math.log10(max(1,sum(x*x for x in pcm)/max(len(pcm),1))/32768**2),1)

def adaptive(video,audio,ff,start,stop,n,*,subtitle_times=None,activity=()):
    """Preview low-res motion, histogram changes and RMS jumps; keep temporal coverage."""
    span=stop-start
    rate=min(12,180/span)
    previews=[]
    if span<=240:
        raw=ff(video,start,"-t",str(span),"-vf",f"fps={rate},scale=64:36,format=gray",
               "-frames:v","180","-f","rawvideo")
        for i in range(len(raw)//2304):
            previews.append((start+(i+.5)/rate,raw[i*2304:(i+1)*2304]))
    else:
        # Decode isolated previews for long films to avoid scanning every frame.
        count=min(192,max(64,n*2))
        for i in range(count):
            t=start+(i+.5)*span/count
            raw=ff(video,t,"-frames:v","1","-vf","scale=64:36,format=gray","-f","rawvideo")
            if len(raw)==2304: previews.append((t,raw))
    pcm=array.array("h")
    if audio and audio.exists():
        try: pcm.frombytes(ff(audio,start,"-t",str(span),"-ac","1","-ar","2000","-f","s16le"))
        except Exception: pass
    from collections import Counter
    bucket=max(.5,span/60)
    counts=Counter(int((t-start)/bucket) for t in activity if start<=t<stop)
    threshold=max(3,2*sum(counts.values())*bucket/span)
    bursts={i for i,c in counts.items() if c>=threshold}
    scores=[]
    transitions=set()
    if subtitle_times:
        transitions={math.ceil((t-start)*rate-.5) for t in subtitle_times}
    prev=hist=level=None
    for index,(t,raw) in enumerate(previews):
        if t>=stop: break
        im=Image.frombytes("L",(64,36),raw)
        h=im.histogram()
        idx=round((t-start)*2000)
        db=rms(pcm[max(0,idx-400):idx+400]) if len(pcm)>idx else -90
        if prev is not None:
            scene=sum(abs(a-b) for a,b in zip(hist,h))/4608
            diff=ImageChops.difference(im,prev)
            motion=ImageStat.Stat(diff).mean[0]/255
            delta=min(abs(db-level)/20,1)
            onset=0.15 if pcm and level<-38 and db>=-32 else 0.0
            score=.4*scene+.4*motion+.2*delta+onset
            if subtitle_times is not None:
                # Lower-band change is only a visual proxy for burned-in captions.
                band=ImageStat.Stat(diff.crop((0,24,64,36))).mean[0]/255
                score+=.25*max(0,band-motion)+(.18 if index in transitions else 0)
            if int((t-start)/bucket) in bursts:score+=.22
            scores.append((score,t))
        prev,hist,level=im,h,db
    # Reserve at most one quarter of the existing frame budget for local peaks.
    peaks=[]
    if n>=4:
        for score,t in sorted(scores,reverse=True):
            if score<.18 or len(peaks)>=n//4:break
            if all(abs(t-p)>=span/(n*2) for p in peaks):peaks.append(t)
    chosen=[]
    base=n-len(peaks)
    for i in range(base):
        lo=start+i*span/base
        hi=start+(i+1)*span/base
        candidates=[(s,t) for s,t in scores if lo<=t<hi and (not chosen or t-chosen[-1]>=span/(n*4)-1e-9)]
        candidates=[p for p in candidates if all(abs(p[1]-t)>=min(span/(n*3),1/rate) for t in peaks)]
        if candidates:
            chosen.append(max(candidates,key=lambda p:(p[0],-abs(p[1]-(lo+hi)/2)))[1])
        else:
            mid=(lo+hi)/2
            chosen.append(lo+(hi-lo)*.25 if any(abs(t-mid)<1e-6 for t in peaks) else mid)
    chosen=sorted(chosen+peaks)
    signals=dict(previews=len(previews),extra_peak_frames=len(peaks),danmaku_bursts=len(bursts),scene=True,motion=True,audio_change=bool(pcm),speech_onset=bool(pcm))
    if subtitle_times is not None:
        signals.update(caption_boundaries=len(transitions),lower_band_change=True)
    return chosen,signals

