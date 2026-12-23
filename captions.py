"""Extract a likely subtitle band from temporal OCR tracks; retain both sources."""
from difflib import SequenceMatcher
import re,unicodedata

def norm(text):
    return "".join(c for c in unicodedata.normalize("NFKC",text).casefold() if c.isalnum())

def similarity(a,b):
    a,b=norm(a),norm(b)
    if not a or not b:return 0.
    if min(len(a),len(b))>=3 and (a in b or b in a):return 1.
    return SequenceMatcher(None,a,b,autojunk=False).ratio()

def nearby(a,b,speech):
    return [(t,u,s) for t,u,s in speech if t<b+.18 and u>a-.18]

def extract(rows,speech,start,end,fps,region=None):
    step=1/fps
    candidates=[]
    for x in rows:
        l,y,r,z=x["box"]
        mid=(l+r)/2
        text=norm(x["text"])
        if not text or x["confidence"]<.62 or len(text)>120:continue
        if not region and (abs(mid-.5)>.32 or z-y>.16 or z-y<.012 or r-l<.025):continue
        t=max(start,x["t"])
        u=min(end,x["last_seen"]+step)
        if t>=u:continue
        support=max((similarity(x["text"],s) for _,_,s in nearby(t,u,speech)),default=0.)
        candidates.append(dict(t=t,end=round(u,3),text=x["text"],box=x["box"],confidence=x["confidence"],
                               cy=(y+z)/2,cx=mid,support=support))
    if not candidates:return region,[]
    if not region:
        # Group changing lines on similar baselines. A static corner logo is a poor candidate.
        def score(row):
            return (1+row["support"]*4+1.4*(row["cy"]>.66))*(1-abs(row["cx"]-.5))*row["confidence"]
        bands=[]
        for row in candidates:
            band=next((b for b in bands if abs(b[0]["cy"]-row["cy"])<.038),None)
            if band is None:bands.append([row])
            else:band.append(row)
        def rank(b):
            return sum(score(x) for x in b)/len(b)**.5+min(6,len({norm(x["text"]) for x in b}))
        best=max(bands,key=rank)
        center=best[0]["cy"]
        if center<.64 and len({norm(x["text"]) for x in best})<2 and max(x["support"] for x in best)<.45:
            return None,[]
        radius=max(.062,min(.115,max(x["box"][3]-x["box"][1] for x in best)*1.5))
        region=[0,round(max(0,center-radius),4),1,round(min(1,center+radius),4)]
        candidates=[x for x in candidates if region[1]<=x["cy"]<=region[3]]
    cues=[]
    for row in sorted(candidates,key=lambda x:(x["t"],x["cy"],x["cx"])):
        if row["support"]<.3 and speech and row["end"]-row["t"]>=max(6,.85*(end-start)):continue
        previous=next((q for q in reversed(cues) if row["t"]-q["end"]<=step*.2 and
                       abs(row["cy"]-q["cy"])<.042 and
                       (norm(row["text"])==norm(q["text"]) or
                        (min(len(norm(row["text"])),len(norm(q["text"])))>=5 and
                         norm(row["text"]).startswith(norm(q["text"]))) or
                        (min(len(norm(row["text"])),len(norm(q["text"])))>=6 and
                         SequenceMatcher(None,norm(row["text"]),norm(q["text"])).ratio()>=.88))),None)
        if previous:
            previous["end"]=max(previous["end"],row["end"])
            if len(norm(row["text"]))>len(norm(previous["text"])) or (len(norm(row["text"]))==len(norm(previous["text"])) and row["confidence"]>previous["confidence"]):
                previous.update(text=row["text"],confidence=row["confidence"],box=row["box"])
        else:cues.append(row.copy())
    result=[]
    for q in cues:
        matches=nearby(q["t"],q["end"],speech)
        best=max(matches,key=lambda s:similarity(q["text"],s[2]),default=None)
        if best is None:check="unverified"
        else:
            score=similarity(q["text"],best[2])
            check="similar" if score>=.65 else "different"
            q.update(similarity=round(score,3),whisper=best[2][:240])
        for k in ("cx","cy","support"):q.pop(k,None)
        result.append(q|dict(source="ocr",check=check))
    return region,result

def combine(cues,speech,auto):
    result=list(cues)
    if auto:
        for t,u,text in speech:
            overlap=[q for q in cues if min(u,q["end"])-max(t,q["t"])>0]
            coverage=0
            cursor=t
            for q in sorted(overlap,key=lambda x:x["t"]):
                coverage+=max(0,min(u,q["end"])-max(cursor,q["t"]))
                cursor=max(cursor,q["end"])
            if coverage<.55*(u-t) and not any(similarity(q["text"],text)>=.65 for q in overlap):
                result.append(dict(t=t,end=u,text=text,source="whisper",check="gap" if not overlap else "partial_overlap"))
    return sorted(result,key=lambda q:q["t"])

def process(job,out,video_path,audio_path,folder,hits,stats,ff,ocr,transcribe,parse,page):
    start,stop=out["range"]
    fps=job.get("subtitle_fps",2)
    until=min(stop,start+24/fps)
    auto=job.get("subtitles","auto")=="auto"
    region=job.get("subtitle_region")
    data={"range":[start,until]}
    def scan(target,step,area):
        ocr(dict(step=step,region=area),target,video_path(),ff,folder,hits)
        runtime=target.get("ocr_runtime",{})
        stats["ocr_seconds"]=round(stats.get("ocr_seconds",0)+runtime.get("compute_seconds",0),3)
        stats["ocr_peak_mib"]=max(stats.get("ocr_peak_mib",0),runtime.get("gpu_peak_mib") or 0)
    try:
        if not region and (until-start)*fps>5:
            probe={"range":[start,until]}
            scan(probe,(until-start)/3,None)
            area,_=extract(probe["ocr"],[],start,until,fps)
            if area:
                region=[0,max(0,round(area[1]-.04,2)),1,min(1,round(area[3]+.04,2))]
                out["subtitle_detection"]="sampled-band"
            else:
                region=[0,.67,1,1]
                out["subtitle_detection"]="lower-third-fallback"
        else:out["subtitle_detection"]="manual" if region else "full-frame"
        scan(data,1/fps,region)
    except Exception:
        out["ocr_error"]="画面识别失败，可缩短区间重试"
        if auto:until=min(stop,start+24/fps)
    speech=[]
    try:
        if audio_path() is not None:
            source=transcribe(audio_path,start,until,folder,hits,stats)
            speech=list(parse(source["subtitle"]))
            for k in ("subtitle_device","subtitle_precision","subtitle_language"):
                if k in source:out[k]=source[k]
            if source.get("subtitle_next_start") is not None:until=min(until,source["subtitle_next_start"])
    except Exception:
        out["whisper_error"]="语音校验不可用，画面文字未经语音核对"
    stats["gpu_peak_mib"]=max(stats.get("gpu_peak_mib") or 0,stats.get("ocr_peak_mib") or 0)
    band,cues=extract(data.get("ocr",[]),speech,start,until,fps,region)
    if not job.get("subtitle_region"):
        cues=[q for q in cues if q["check"]=="similar" or
              (abs((q["box"][0]+q["box"][2])/2-.5)<.32 and q["box"][3]-q["box"][1]<.16)]
    if auto:
        # Avoid letting persistent page text suppress missing speech.
        cues=[q for q in cues if q["check"]=="similar" or not speech or
              abs((q["box"][0]+q["box"][2])/2-.5)<.26 or q["confidence"]>.98 and q["end"]-q["t"]<3]
    result=combine(cues,speech,auto)
    text,nxt=page(((x["t"],x["end"],x["text"]) for x in result),start,until)
    sources={x["source"] for x in result}
    label=("local:ocr+whisper" if len(sources)>1 else "local:ocr" if cues else
           "local:whisper-large-v3" if result else "failed" if "ocr_error" in out and
           (not auto or "whisper_error" in out) else "none")
    if not result:text="本段未定位到可靠的画面字幕或可用条目，不能据此判断没有对白。"
    out.update(subtitle=text,subtitle_source=label,subtitle_fps=fps,subtitle_region=band,
               subtitle_next_start=nxt if nxt is not None else (until if until<stop else None),
               subtitle_scanned_until=until,subtitle_cues=[x for x in result if nxt is None or x["t"]<nxt],
               subtitle_check="OCR 时间和区域为采样估计。similar/different 仅比较重叠语音的字面相似度，不代表正误；翻译可能不同。subtitle_language 为语音检测语言。")

