"""Adapter for GPT-6.3 Astra Responses client-executed reads. No API calls or keys."""
import base64
import io
import json
import math
from PIL import Image


async def _read(session,video,media,**options):
    result=await session.call_tool("read_bilibili_media",dict(video=video,media=media,**options))
    if result.isError or not result.content:
        raise ValueError("media unavailable")
    return json.loads(result.content[0].text),result.content[1:]


def _jpeg(block,size):
    if not size:
        return block.data
    width,height=size["width"],size["height"]
    if not (1<=width<=1920 and 1<=height<=1920):
        raise ValueError("size")
    buf=io.BytesIO()
    with Image.open(io.BytesIO(base64.b64decode(block.data))) as image:
        image.resize((width,height),Image.Resampling.LANCZOS).save(buf,"JPEG",quality=90)
    return base64.b64encode(buf.getvalue()).decode()


async def respond_to_video_call(session,call,sources):
    """Pass an initialized MCP ClientSession, a response item dict and a trusted video_id -> BV map."""
    kind=call["type"]
    if kind not in ("video_metadata_call","video_read_call") or call.get("execution")!="client":
        raise ValueError("expected a client video call")
    reply=dict(type=kind+"_output",execution="client",call_id=call["call_id"])
    if kind=="video_read_call":
        reply["status"]="completed"
    try:
        video=sources[call["video_id"]]
        meta,_=await _read(session,video,"metadata")
        if kind=="video_metadata_call":
            if not all(meta.get(k) for k in ("width","height","source_fps")):
                raise ValueError("incomplete metadata")
            reply["output"]=dict(duration_seconds=meta["duration"],width=meta["width"],
                                 height=meta["height"],source_fps=meta["source_fps"],has_audio=meta["has_audio"])
            return reply
        start=call.get("start_seconds") or 0
        end=call.get("end_seconds")
        stop=meta["duration"] if end is None else min(meta["duration"],end)
        span=stop-start
        modalities=set(call.get("modalities") or ["frames","audio"])
        if not modalities<= {"frames","audio"} or not (0<=start<stop and .1<=span<=30):
            raise ValueError("window")
        frames=call.get("frames") or {}
        fps=frames.get("fps",2)
        options=dict(start=start,seconds=span)
        if "frames" in modalities:
            if not .1<=fps<=30 or span*fps>16.000001:
                raise ValueError("frame budget")
            options.update(fps=fps,width=960)
            crop=frames.get("crop")
            if crop:
                w,h=meta["width"],meta["height"]
                x,y=crop["x"],crop["y"]
                options["region"]=[x/w,y/h,(x+crop["width"])/w,(y+crop["height"])/h]
        media="av" if len(modalities)==2 else next(iter(modalities))
        data,blocks=await _read(session,video,media,**options)
        output={}
        if "frames" in modalities:
            images=[b for b in blocks if b.type=="image"]
            if len(images)!=math.ceil(span*fps-1e-7):
                raise ValueError("missing frames")
            output["frames"]=[
                dict(timestamp_seconds=t,image_url="data:image/jpeg;base64,"+_jpeg(b,frames.get("size")))
                for t,b in zip(data["frame_times"],images,strict=True)]
        if "audio" in modalities:
            sound=next((b for b in blocks if b.type=="audio"),None)
            if sound and sound.mimeType=="audio/wav":
                output["audio"]=dict(start_seconds=data["audio_range"][0],audio_url="data:audio/wav;base64,"+sound.data)
            elif data.get("audio_status")=="no_audio":
                if not output:
                    reply["output"]="This video has no audio track. No retry is needed."
                    return reply
            elif meta["has_audio"] or data.get("audio_status")=="error":
                raise ValueError("missing audio")
        if not output:
            raise ValueError("empty")
        reply["output"]=output
    except (KeyError,ValueError,TypeError,ArithmeticError,AttributeError,OSError):
        reply["output"]="Media unavailable. Check the source or retry with 0.1–30 seconds and up to 16 frames."
    return reply
