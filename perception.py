"""Bounded extensions of the existing video downloader. Runs as vision-media."""
import os, base64, json, re, time, socket, hashlib, math, io
from datetime import datetime, timezone
from PIL import Image,ImageChops,ImageStat
from observation import cached_json,save,picture_jpeg

def region_box(region):
    if region is None:return (0.,0.,1.,1.)
    x,y,r,b=region
    if not (0<=x<r<=1 and 0<=y<b<=1 and r-x>=.01 and b-y>=.01):raise ValueError("invalid crop")
    return x,y,r,b

def crop(region):
    if not region:return ""
    x,y,r,b=region_box(region)
    return f"crop=iw*{r-x:.7f}:ih*{b-y:.7f}:iw*{x:.7f}:ih*{y:.7f},"

def digest(obj):return hashlib.sha256(json.dumps(obj,sort_keys=True).encode()).hexdigest()[:24]

def infer(job):
    data=json.dumps(job).encode()
    if len(data)>32_000_000:raise ValueError("input limit")
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:
        s.settimeout(54)
        s.connect("/run/vision-sense.sock")
        s.sendall(data);s.shutdown(socket.SHUT_WR)
        with s.makefile("rb") as f:return json.loads(f.read(8000000))

def metadata(job,out,folder,fetch,hits,info):
    bv=out["bvid"]
    def load():
        path=folder/f"public-{os.getpid()}.part"
        fetch("https://api.bilibili.com/x/web-interface/view?bvid="+bv,path,5000000)
        d=json.loads(path.read_bytes())["data"]
        tags=[]
        try:
            fetch("https://api.bilibili.com/x/tag/archive/tags?bvid="+bv,path,2000000)
            tags=[x["tag_name"] for x in json.loads(path.read_bytes())["data"]]
        except Exception: pass
        col=d.get("ugc_season") or {}
        episodes=[dict(bvid=e.get("bvid"),title=e.get("title")) for section in col.get("sections",[]) for e in section.get("episodes",[])]
        chapters=[dict(start=c.get("start_time"),end=c.get("end_time"),title=c.get("title")) for c in info.get("chapters") or []]
        hotspots=[]
        dur=float(out.get("duration") or 0)
        if dur>=180:
            try:
                from xml.etree import ElementTree
                from observation import danmaku_hotspots
                page_idx=max(0,min(int(out.get("page",1))-1,len(d.get("pages") or [])-1))
                cid=d["pages"][page_idx]["cid"] if d.get("pages") else None
                if cid and str(cid).isdigit():
                    dm_path=folder/"danmaku"
                    if not dm_path.exists():
                        tmp_dm=folder/f"danmaku.{os.getpid()}.part"
                        fetch(f"https://comment.bilibili.com/{cid}.xml",tmp_dm,5_000_000)
                        tmp_dm.replace(dm_path)
                    else:
                        hits.add("danmaku")
                    raw_dm=dm_path.read_bytes()
                    if b"<!DOCTYPE" not in raw_dm.upper():
                        parsed=sorted((round(float(el.attrib["p"].split(",")[0]),3),(el.text or "")[:120],"")
                                      for el in ElementTree.fromstring(raw_dm).findall("d"))
                        hotspots=danmaku_hotspots(parsed,dur)
            except Exception:
                hotspots=[]
        meta=dict(source="Bilibili",fetched_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            published_utc=datetime.fromtimestamp(d["pubdate"],timezone.utc).isoformat(),description=d["desc"][:6000],
            tags=tags,cover_url=d["pic"].replace("http:","https:"),statistics={k:d["stat"].get(k) for k in
            ("view","like","coin","favorite","reply","share","danmaku")},chapters=chapters,
            parts=[dict(page=p["page"],title=p["part"],duration=p["duration"]) for p in d["pages"][:100]],
            collection=dict(title=col.get("title"),id=col.get("id"),total=col.get("ep_count"),episodes=episodes[:60]) if col else None)
        if hotspots:
            meta["danmaku_hotspots"]=hotspots
        return meta
    path=folder/("details-"+str(out["page"])+".json")
    if job.get("refresh") or (path.exists() and time.time()-path.stat().st_mtime>300):path.unlink(missing_ok=True)
    out["metadata"]=cached_json(path,load,hits,"details")
    if job.get("cover"):
        try:out["cover"]=base64.b64encode(picture_jpeg(out["metadata"]["cover_url"],folder,fetch,hits)[0]).decode()
        except Exception:out["cover_error"]="封面不可用"

def replies(job,out,folder,fetch,hits,aid):
    import emote_sheet
    root=str(job["root"])
    if not re.fullmatch(r"\d{1,23}",root):raise ValueError()
    page=int(job["reply_page"])
    def read():
        path=folder/f"nested-{os.getpid()}.part"
        try:
            fetch(f"https://api.bilibili.com/x/v2/reply/reply?type=1&oid={int(aid)}&root={root}&pn={page}&ps=20",
                  path,5000000,comment_auth=True)
            data=json.loads(path.read_bytes())
            if data["code"]!=0:raise ValueError()
            d=data["data"]
            upper_mid=(d.get("upper") or {}).get("mid")
            rows=[]
            for r in d.get("replies") or []:
                item=dict(id=str(r["rpid"]),parent=str(r["parent"]),
                          author=((r.get("member") or {}).get("uname") or "").strip()[:60],
                          likes=r["like"],text=r["content"]["message"][:500],_emotes=emote_sheet.comment_tokens(r["content"]))
                if upper_mid and r.get("mid")==upper_mid: item["is_up"]=True
                rows.append(item)
            return dict(root=root,page=page,total=d["page"]["count"],source="B站楼中楼，非对白",sample=rows)
        finally:path.unlink(missing_ok=True)
    out["replies"]=cached_json(folder/f"nested-v3-{root}-{page}.json",read,hits,"replies")
    emote_sheet.attach(job,out,"replies",folder,fetch,hits)

def ocr(job,out,video,ff,folder,hits):
    x,y,r,b=region_box(job.get("region"))
    start,end=out["range"]
    step=job["step"]
    until=min(end,start+step*48)
    frames=[]
    rows=[]
    keys={}
    for i in range(48):
        t=round(start+i*step,3)
        if t>=until:break
        path=folder/("ocr-"+digest([t,x,y,r,b])+".json")
        if path.exists():
            rows.extend(json.loads(path.read_bytes()));hits.add("ocr")
            continue
        img=ff(video,t,"-frames:v","1","-vf",crop(job.get("region"))+"scale=1280:1280:force_original_aspect_ratio=decrease",
               "-f","image2pipe","-vcodec","mjpeg","-q:v","5")
        if img:
            frames.append([t,base64.b64encode(img).decode()])
            keys[t]=path
    if frames:
        result=infer(dict(op="ocr",frames=frames))
        out["ocr_runtime"]={k:v for k,v in result.items() if k!="rows"}
        for item in result["rows"]:
            item["box"]=[round((x+(r-x)*v if i%2==0 else y+(b-y)*v),5) for i,v in enumerate(item["box"])]
        for t,path in keys.items():
            group=[row for row in result["rows"] if row["t"]==t]
            save(path,json.dumps(group).encode())
            rows.extend(group)
    merged=[]
    last={}
    for item in sorted(rows,key=lambda z:z["t"]):
        key=re.sub(r"\s+","",item["text"].casefold())
        prev=last.get(key)
        if prev and item["t"]-prev["last_seen"]<=step*1.1 and max(abs(a-b) for a,b in zip(item["box"],prev["box"]))<.06:
            prev["last_seen"]=item["t"]
            prev["confidence"]=max(item["confidence"],prev["confidence"])
        else:
            item["last_seen"]=item["t"]
            merged.append(item);last[key]=item
    out.update(ocr=merged,box_format="normalized xyxy in original frame",scanned_until=until,
               next_start=until if until<end else None)

def visual(job,out,video,ff):
    start,end=out["range"]
    until=min(end,start+120)
    hz=job.get("hz",2)
    raw=ff(video,start,"-t",str(until-start),"-vf",f"fps={hz},scale=96:54,format=gray","-f","rawvideo")
    rows=[]
    prev=None
    size=96*54
    for i in range(len(raw)//size):
        img=Image.frombytes("L",(96,54),raw[i*size:(i+1)*size])
        if prev:
            delta=ImageStat.Stat(ImageChops.difference(prev,img)).mean[0]/255
            hist=sum(abs(a-b) for a,b in zip(prev.histogram(),img.histogram()))/(size*2)
            rows.append(dict(t=round(start+(i+.5)/hz,3),motion=round(delta,4),scene_score=round(hist,4),
                             cut=hist>.29 and delta>.105))
        prev=img
    out.update(visual=rows,scanned_until=until,next_start=until if until<end else None)

def audio(job,out,path,ff,rows):
    start,end=out["range"];until=min(end,start+120)
    pcm=ff(path,start,"-t",str(until-start),"-ac","1","-ar","16000","-f","s16le")
    results=infer(dict(op="audio",start=start,pcm=base64.b64encode(pcm).decode(),
        events=job.get("events",True),speakers=job.get("speakers",False),chart=job.get("chart",False)))
    tokens=0
    spans=[]
    for a,b,text in rows:
        if b<=start or a>=until:continue
        tokens+=len(re.findall(r"[A-Za-z0-9]+|[\u3040-\u30ff\u3400-\u9fff]",text))
        spans.append([max(a,start),min(b,until)])
    if spans:
        spans.sort()
        results["speech_proxy"]=dict(units="字幕中英数字词组和中日文字数/分钟，含停顿，非精确发音速率",
            units_per_minute=round(tokens*60/(until-start),1),
            caption_gaps=[[b,c] for (_,b),(c,_) in zip(spans,spans[1:]) if c-b>=.35])
    out.update(acoustics=results,scanned_until=until,next_start=until if until<end else None)

