"""Bounded, chronological contact sheets for the local media worker."""
import base64
import io
import math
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

