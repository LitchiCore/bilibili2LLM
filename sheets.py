"""Bounded, chronological contact sheets for the local media worker."""
import base64
import io
import math
import os
from PIL import Image,ImageDraw,ImageFont

LIMITS={"single":16,"2x2":32,"4x4":96,"mixed":64}

def plan(job,span):
    layout=job.get("layout","auto")
    n=job.get("frames")
    if layout=="auto":
        if n is not None:
            layout="single" if n<=16 else "4x4"
        elif job.get("fps") or span<=15:layout="single"
        elif span<=60:layout="2x2"
        else:layout="4x4"
    if n is None:
        n={"single":12,"2x2":16,"4x4":64 if span>240 else 32,"mixed":32}[layout]
    if not 1<=n<=LIMITS[layout]:raise ValueError("frame budget")
    return layout,n

def clock(t):
    minutes,ms=divmod(round(t*1000),60000)
    return f"{minutes//60:02}:{minutes%60:02}:{ms//1000:02}.{ms%1000:03}"

def encode(image,budget):
    for quality in (87,77,65,52,38):
        buf=io.BytesIO()
        image.save(buf,"JPEG",quality=quality,optimize=True,subsampling=2)
        if buf.tell()<=budget:return buf.getvalue()
    # Rare, very noisy footage. Preserve all cells rather than omitting the last ones.
    for _ in range(4):
        image=image.resize((image.width*4//5,image.height*4//5),Image.Resampling.LANCZOS)
        buf=io.BytesIO()
        image.save(buf,"JPEG",quality=65,optimize=True)
        if buf.tell()<=budget:return buf.getvalue()
    raise ValueError("image budget")

def make_sheet(batch,side,first,budget):
    with Image.open(io.BytesIO(batch[0][2])) as im:
        w,h=im.size
    # Each cell has its own caption strip, outside the source pixels.
    label=36 if side==4 else 44
    max_side=1920//side
    scale=min(max_side/w,(max_side-label)/h)
    width=max(270,round(w*scale))
    height=max(2,round(h*scale))
    canvas=Image.new("RGB",(width*side,(height+label)*side),"#101825")
    pen=ImageDraw.Draw(canvas)
    font=ImageFont.load_default(size=min(label-10,width//10))
    for i,(_,t,raw) in enumerate(batch):
        x,y=i%side*width,i//side*(height+label)
        with Image.open(io.BytesIO(raw)) as im:
            size=(max(1,round(im.width*scale)),max(1,round(im.height*scale)))
            frame=im.convert("RGB").resize(size,Image.Resampling.LANCZOS)
            canvas.paste(frame,(x+(width-frame.width)//2,y))
        pen.rectangle((x,y+height,x+width-1,y+height+label-1),fill="#152639")
        pen.text((x+8,y+height+3),f"#{first+i:02}   {clock(t)}",fill="#f5fcff",font=font)
        if x:pen.line((x,y,x,y+height+label-1),fill="#7790a9",width=2)
    return encode(canvas,budget)

def detail_times(selected,start,stop,job):
    fps=job.get("detail_fps",12)
    n=min(job.get("detail_frames",8),max(1,math.ceil((stop-start)*fps)))
    focus=job.get("focus_time")
    if focus is None:
        # First frame has a sentinel difference score, so never prefer it by score.
        focus=max(selected[1:] or selected,key=lambda v:v[0])[1]
    if not start<=focus<stop:raise ValueError("focus_time outside requested interval")
    left=max(start,min(focus-(n//2)/fps,stop-n/fps))
    return focus,[round(left+i/fps,3) for i in range(n) if round(left+i/fps,3)<stop]

def render(out,selected,job,layout,extract):
    if not selected:raise ValueError("no frames")
    if layout=="single":
        out["frames"]=[[t,base64.b64encode(raw).decode()] for _,t,raw in selected]
        return
    side=2 if layout=="2x2" else 4
    per=side*side
    batches=[selected[i:i+per] for i in range(0,len(selected),per)]
    sheet_budget=(2_000_000 if layout=="mixed" else 3_000_000)//len(batches)
    out["sheets"]=[]
    out["sampling"]=dict(layout=layout,grid=[side,side],order="row-major",samples=len(selected),
                         times_seconds=[x[1] for x in selected],region=job.get("region"))
    for i,batch in enumerate(batches):
        raw=make_sheet(batch,side,1+i*per,sheet_budget)
        out["sheets"].append(base64.b64encode(raw).decode())
    if layout=="mixed":
        start,stop=out["range"]
        focus,times=detail_times(selected,start,stop,job)
        for t in times:
            raw=extract(t,960)
            if raw:
                if len(raw)>170000:
                    with Image.open(io.BytesIO(raw)) as im:raw=encode(im,170000)
                out["frames"].append([t,base64.b64encode(raw).decode()])
        out["sampling"].update(focus_time=focus,detail_times=[x[0] for x in out["frames"]])
        if not out["frames"]:out["detail_warning"]="未能取得独立细节帧，请缩短范围重试"
    if not out["frames"]:
        # Retain actual single frames for memory, never tag a whole grid as one instant.
        out["representatives"]=[]
        for batch in batches[:4]:
            _,t,raw=batch[len(batch)//2]
            out["representatives"].append([t,base64.b64encode(raw).decode()])

SEEN_BADGES={
    "saved":("SAVED","#0f766e","#ccfbf1"),
    "skipped":("SKIP","#475569","#e2e8f0"),
    "watched":("DONE","#14532d","#bbf7d0"),
    "opened":("SEEN","#1e3a5f","#bae6fd"),
    "shown":("PREV","#334155","#cbd5e1"),
}

_CJK_FONT_CACHE={}
_CJK_FONT_PATHS=(
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansSC-Regular.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
)

def _load_cjk_font(size):
    size=int(size)
    if size in _CJK_FONT_CACHE:
        return _CJK_FONT_CACHE[size]
    env_font=os.environ.get("B2L_CJK_FONT","").strip()
    candidates=((env_font,) if env_font else ())+_CJK_FONT_PATHS
    font=None
    for path in candidates:
        if not path or not os.path.isfile(path):continue
        try:
            font=ImageFont.truetype(path,size=size)
            break
        except OSError:
            continue
    if font is None:
        font=ImageFont.load_default(size=size)
    _CJK_FONT_CACHE[size]=font
    return font

def _text_width(pen,text,font):
    try:return pen.textlength(text,font=font)
    except AttributeError:
        bb=pen.textbbox((0,0),text,font=font)
        return bb[2]-bb[0]

def _truncate_text(pen,text,font,max_w):
    if not text or _text_width(pen,text,font)<=max_w:
        return text
    ell="…"
    out=""
    for ch in text:
        if _text_width(pen,out+ch+ell,font)>max_w:
            break
        out+=ch
    return out+ell if out else ell

def _wrap_lines(pen,text,font,max_w,max_lines=2):
    text=" ".join(str(text or "").split())
    if not text:return []
    lines=[]
    cur=""
    for i,ch in enumerate(text):
        if _text_width(pen,cur+ch,font)<=max_w:
            cur+=ch
        else:
            if len(lines)==max_lines-1:
                lines.append(_truncate_text(pen,cur+text[i:],font,max_w))
                return lines
            if cur:lines.append(cur)
            cur=ch
    if cur:lines.append(cur)
    return lines[:max_lines]

def make_cover_sheet(cards,budget=950_000):
    """Render 1-20 numbered homepage thumbnails with title, uploader, duration and status badges."""
    if not cards:raise ValueError("no cards")
    count=len(cards)
    cols=4 if count>9 else (3 if count>4 else max(1,min(2,count)))
    rows=math.ceil(count/cols)
    cell_w=min(440,1760//cols)
    thumb_h=round(cell_w*9/16)
    footer_h=68
    cell_h=thumb_h+footer_h
    canvas=Image.new("RGB",(cols*cell_w,rows*cell_h),"#0f172a")
    pen=ImageDraw.Draw(canvas)
    font_num=ImageFont.load_default(size=max(16,thumb_h//12))
    font_tag=ImageFont.load_default(size=max(13,thumb_h//15))
    font_title=_load_cjk_font(15)
    font_meta=_load_cjk_font(13)
    pad=2
    for i,card in enumerate(cards):
        col,row=i%cols,i//cols
        x,y=col*cell_w,row*cell_h
        n=int(card.get("n",i+1))
        raw=card.get("raw")
        pasted=False
        tw,th=cell_w-pad*2,thumb_h-pad
        if raw:
            try:
                with Image.open(io.BytesIO(raw)) as im:
                    im=im.convert("RGB")
                    ratio=max(tw/max(im.width,1),th/max(im.height,1))
                    rw,rh=max(tw,round(im.width*ratio)),max(th,round(im.height*ratio))
                    resized=im.resize((rw,rh),Image.Resampling.LANCZOS)
                    left,top=(rw-tw)//2,(rh-th)//2
                    canvas.paste(resized.crop((left,top,left+tw,top+th)),(x+pad,y+pad))
                    pasted=True
            except Exception:
                pasted=False
        if not pasted:
            pen.rectangle((x+pad,y+pad,x+cell_w-pad-1,y+thumb_h-1),fill="#1b2636",outline="#334155")
            label=f"#{n}"
            bb=pen.textbbox((0,0),label,font=font_num)
            pen.text((x+(cell_w-(bb[2]-bb[0]))//2,y+(thumb_h-(bb[3]-bb[1]))//2),label,fill="#94a3b8",font=font_num)
        num_txt=f"#{n:02}"
        nb=pen.textbbox((0,0),num_txt,font=font_num)
        nw,nh=nb[2]-nb[0]+12,nb[3]-nb[1]+8
        pen.rectangle((x+8,y+8,x+8+nw,y+8+nh),fill="#0f172a",outline="#475569")
        pen.text((x+14,y+10),num_txt,fill="#ffe685",font=font_num)
        seen=card.get("seen")
        if seen in SEEN_BADGES:
            txt,bg,fg=SEEN_BADGES[seen]
            sb=pen.textbbox((0,0),txt,font=font_tag)
            sw,sh=sb[2]-sb[0]+10,sb[3]-sb[1]+6
            pen.rectangle((x+cell_w-sw-8,y+8,x+cell_w-8,y+8+sh),fill=bg,outline="#475569")
            pen.text((x+cell_w-sw-3,y+10),txt,fill=fg,font=font_tag)
        dur=card.get("dur") or ""
        if dur:
            db=pen.textbbox((0,0),dur,font=font_tag)
            dw,dh=db[2]-db[0]+10,db[3]-db[1]+6
            pen.rectangle((x+cell_w-dw-8,y+thumb_h-dh-6,x+cell_w-8,y+thumb_h-6),fill="#0f172a",outline="#475569")
            pen.text((x+cell_w-dw-3,y+thumb_h-dh-4),dur,fill="#f8fafc",font=font_tag)
        # Footer below thumbnail: title (up to 2 lines) + UP / views / duration row.
        fy=y+thumb_h
        pen.rectangle((x+pad,fy,x+cell_w-pad-1,y+cell_h-pad-1),fill="#111c2d",outline="#1e293b")
        inner_w=cell_w-20
        title_lines=_wrap_lines(pen,card.get("title") or "",font_title,inner_w,max_lines=2)
        for li,line in enumerate(title_lines):
            pen.text((x+10,fy+6+li*19),line,fill="#f8fafc",font=font_title)
        right_parts=[p for p in (card.get("views") or "",dur) if p]
        right_txt=" · ".join(right_parts)
        rw_px=_text_width(pen,right_txt,font_meta) if right_txt else 0
        up_max=max(40,inner_w-rw_px-10) if right_txt else inner_w
        up_txt=_truncate_text(pen,card.get("up") or "",font_meta,up_max)
        my=y+cell_h-22
        if up_txt:
            pen.text((x+10,my),up_txt,fill="#94a3b8",font=font_meta)
        if right_txt:
            pen.text((x+cell_w-10-rw_px,my),right_txt,fill="#cbd5e1",font=font_meta)
    return encode(canvas,budget)
