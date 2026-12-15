"""One active browser stream; short-lived playback state never goes into video memory."""
import base64, binascii, io, secrets, time
from collections import deque
from typing import Literal
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.responses import JSONResponse,Response
from starlette.routing import Route
import grants

class Tick(BaseModel):
    model_config=ConfigDict(extra="forbid",allow_inf_nan=False)
    bv:str=Field(pattern=r"^BV[A-Za-z0-9]{10}$")
    page:int=Field(ge=1,le=1000)
    title:str=Field(max_length=220)
    position:float=Field(ge=0,le=864000)
    rate:float=Field(gt=0,le=16)
    paused:bool
    event:Literal["join","progress","play","pause","seeking","seeked","ratechange","ended","switch","frame","waiting","playing"]
    stream:str=Field(pattern="^[a-f0-9-]{36}$")
    seq:int=Field(ge=1,le=2**53-1)
    jpeg:str|None=Field(default=None,max_length=480000)

STALE_AFTER=12
LIVE_TTL=15
PAUSED_TTL=1800
STATE_TTL=1800
SHOT_TTL=300
TRAIL_TTL=180

trail=deque(maxlen=240)
state={}
def reset():
    state.clear()
    trail.clear()

def expire():
    ts=time.time()
    if state.get("seen",0)<ts-STATE_TTL: reset()
    if state.get("shot_at",0)<ts-SHOT_TTL:
        state.pop("shot",None)
        state.pop("shot_info",None)
    while trail and trail[0]["at"]<ts-TRAIL_TTL: trail.popleft()

def _scan_trail(entries,seconds):
    for i in range(len(entries)-1,0,-1):
        end=entries[i]
        start=end
        for j in range(i-1,-1,-1):
            e=entries[j]
            dt=start["at"]-e["at"]
            delta=start["position"]-e["position"]
            # Timestamps are server receipt times. Two consecutive 2s ticks
            # can arrive back-to-back after a network delay.
            rate=max(start["rate"],e["rate"])
            if (e["bv"],e["page"])!=(start["bv"],start["page"]) or start["event"] in ("seeking","seeked","switch","join") or dt>20 or delta<-.05 or delta>max(dt*rate+1,2.25*rate): break
            start=e
            if end["position"]-start["position"]>=seconds: break
        if end["position"]-start["position"]>.08:
            return end,max(start["position"],end["position"]-seconds),end["position"]
    return None

def current(seconds=15):
    expire()
    now=time.time()
    last=trail[-1] if trail else state.get("last_tick")
    if not last: return {"status":"offline"}
    age=round(now-last["at"],2)
    recent=[dict(event=e["event"],position=e["position"],seconds_ago=round(now-e["at"],2),
                 bv=e["bv"],page=e["page"],rate=e["rate"],paused=e["paused"]) for e in trail if now-e["at"]<=seconds]
    return dict(status="stale" if age>STALE_AFTER else "live",age_seconds=age,
        **{k:v for k,v in last.items() if k not in ("stream","seq","at")},
        can_replay=age<=(PAUSED_TTL if last["paused"] else LIVE_TTL),url=f"https://www.bilibili.com/video/{last['bv']}?p={last['page']}",
        history=recent,shared_frame=state.get("shot_info"))

def last_interval(seconds):
    expire()
    last=trail[-1] if trail else state.get("last_tick")
    if not last or time.time()-last["at"]>(PAUSED_TTL if last["paused"] else LIVE_TTL): raise ValueError("播放状态已过期，请恢复扩展同步")
    # The live trail shrinks during a pause. Only the saved interval records
    # the full contiguous run at the time playback last advanced.
    seg=state.get("last_segment")
    if seg and (seg[0]["bv"],seg[0]["page"])==(last["bv"],last["page"]) and seg[2]-seg[1]>.08:
        return seg[0],max(seg[1],seg[2]-seconds),seg[2]
    if last["paused"] and last["position"]>.2:
        return last,max(0.0,last["position"]-seconds),last["position"]
    raise ValueError("还没有连续播放轨迹，请先播放几秒")

async def sync(r):
    expire()
    action=r.path_params["action"]
    try: obj=await r.json()
    except Exception: return Response(status_code=400)
    if not isinstance(obj,dict): return Response(status_code=400)
    if action=="pair":
        code=obj.get("code")
        if not grants.get("pair",code,True): return Response(status_code=403)
        token=secrets.token_urlsafe(32)
        grants.put("device",token,30*86400,role="publish")
        return JSONResponse({"token":token})
    scheme,_,token=r.headers.get("authorization","").partition(" ")
    if scheme!="Bearer" or not grants.get("device",token,action=="disconnect"):
        return Response(status_code=401)
    owner=grants.key(token)
    if action in ("pause","disconnect"):
        if state.get("owner")==owner: reset()
        return Response(status_code=204)
    if action!="tick": return Response(status_code=404)
    try: t=Tick.model_validate(obj)
    except ValidationError: return Response(status_code=422)
    if t.event=="join" and state.get("stream")==t.stream and state.get("owner")==owner:
        return Response(status_code=409)
    if t.event=="join" or not state:
        reset()
        state.update(owner=owner,stream=t.stream,seq=0)
    if state.get("owner")!=owner or state.get("stream")!=t.stream or t.seq<=state["seq"]:
        return Response(status_code=409)
    previous=state.get("last_tick")
    if previous and (previous["bv"],previous["page"])!=(t.bv,t.page):
        state.pop("shot",None)
        state.pop("shot_info",None)
        state.pop("last_segment",None)
        trail.clear()
        if t.event!="frame": t.event="switch"
    if t.jpeg is not None:
        if t.event!="frame": return Response(status_code=400)
        try:
            raw=base64.b64decode(t.jpeg,validate=True)
            with Image.open(io.BytesIO(raw),formats=["JPEG"]) as img:
                if img.width*img.height>2304000: raise ValueError()
                img.verify()
        except Exception: return Response(status_code=400)
        state.update(shot=raw,shot_at=time.time(),shot_info=dict(bv=t.bv,page=t.page,position=t.position))
    entry=dict(**t.model_dump(exclude={"jpeg"}),at=time.time())
    state.update(seen=entry["at"],seq=t.seq,last_tick=entry)
    trail.append(entry)
    if previous and t.position>previous["position"] and t.event not in ("seeked","seeking","switch","join"):
        seg=_scan_trail(list(trail),TRAIL_TTL)
        if seg and seg[0] is entry: state["last_segment"]=seg
    return Response(status_code=204)

routes=[Route("/watch/{action}",sync,methods=["POST"])]
if __name__=="__main__":
    code=secrets.token_urlsafe(16)
    grants.put("pair",code,1800,pair=True)
    print(code)

