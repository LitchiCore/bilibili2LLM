import httpx,sys,base64,hashlib,secrets,re,io
from getpass import getpass
from pathlib import Path
from urllib.parse import urlsplit,parse_qs
from PIL import Image
from site_config import read_site
host, user = read_site(Path("/etc/vision/site.env"))
iss="https://"+host
url=iss if "--public" in sys.argv else "http://127.0.0.1:18765"
c=httpx.Client(base_url=url,headers={"host":host},timeout=85,follow_redirects=False)
client="https://chatgpt.com/oauth/client.json"
redirect="https://chatgpt.com/connector_platform_oauth_redirect"
assert c.get("/mcp").status_code==401
assert c.get("/mcp",headers={"Authorization":"Bearer invalid"}).status_code==401
assert c.get("/.well-known/oauth-authorization-server").json()["issuer"]==iss
assert c.get("/.well-known/oauth-protected-resource/mcp").json()["resource"]==iss+"/mcp"
print("discovery + 401 PASS",flush=True)
owner=Path("/etc/vision/owner")
password=owner.read_text().strip() if owner.exists() else getpass("bilibili2LLM password: ")
def grant():
    v=secrets.token_urlsafe(50)
    challenge=base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).decode().strip("=")
    params=dict(client_id=client,redirect_uri=redirect,resource=iss+"/mcp",response_type="code",state=secrets.token_hex(16),scope="video:read memory:write" if "--write" in sys.argv else "video:read",code_challenge=challenge,code_challenge_method="S256")
    for k,val in (("redirect_uri","https://example.org"),("code_challenge_method","plain"),("resource","https://example.org")):
        assert c.get("/authorize",params={**params,k:val}).status_code==400
    r=c.get("/authorize",params=params)
    assert r.status_code==200,r.status_code
    nonce=re.search('name=csrf value="(.*?)"',r.text)[1]
    h={"Origin":iss,"Cookie":"__Host-vision="+nonce}
    r=c.post("/consent",headers=h,data=dict(user=user,password=password,csrf=nonce))
    assert r.status_code==303,r.status_code
    loc=r.headers["location"]
    q=parse_qs(urlsplit(loc).query)
    assert loc.startswith(redirect+"?") and q["iss"]==[iss] and q["state"]==[params["state"]]
    return dict(client_id=client,grant_type="authorization_code",resource=iss+"/mcp",code=q["code"][0],redirect_uri=redirect,code_verifier=v)
b=grant()
assert c.post("/token",data={**b,"code_verifier":"x"*64}).status_code==400
b=grant()
r=c.post("/token",data=b)
assert r.status_code==200,r.status_code
assert c.post("/token",data=b).status_code==400
refresh=dict(client_id=client,grant_type="refresh_token",refresh_token=r.json()["refresh_token"],resource=iss+"/mcp")
r=c.post("/token",data=refresh)
assert r.status_code==200,r.status_code
assert c.post("/token",data=refresh).status_code==400
print("S256 + iss + rotation + replay PASS",flush=True)
c.headers.update({"Authorization":"Bearer "+r.json()["access_token"],"Accept":"application/json, text/event-stream"})
def rpc(method,**params):
    # Diagnostic downloads are not viewing activity.
    if method=="tools/call" and params.get("name") in ("read_bilibili_media","analyze_bilibili","watch_next"):
        params.setdefault("arguments",{}).setdefault("sync_bili",False)
    r=c.post("/mcp",json=dict(jsonrpc="2.0",id=1,method=method,params=params))
    assert r.status_code==200,r.status_code
    return r.json()["result"]
print(rpc("initialize",protocolVersion="2025-11-25",capabilities={},clientInfo=dict(name="smoke",version="1"))["protocolVersion"])
print([t["name"] for t in rpc("tools/list")["tools"]])
def call(name,**kw):return rpc("tools/call",name=name,arguments=kw)["content"]
import json,time
if "--notebook" in sys.argv:
    catalog={t["name"]:t for t in rpc("tools/list")["tools"]}
    assert "propose_interaction" not in catalog
    assert {"search_memory","edit_memory","bilibili_interact","interaction_drafts"}<=catalog.keys()
    assert catalog["search_memory"]["annotations"]["readOnlyHint"]
    assert "draft_id" in catalog["edit_memory"]["inputSchema"]["properties"]
    assert "search_memory" in call("vision_help",topic="memory")[0]["text"]
    def inspect(name,**args):
        response=rpc("tools/call",name=name,arguments=args)
        assert not response.get("isError"),name
        return json.loads(response["content"][0]["text"])
    for account in ("assistant","owner"):
        data=inspect("search_memory",account=account,limit=2)
        for row in data["hits"]:
            item=inspect("search_memory",account=account,note_id=row["note_id"])["hits"][0]
            assert item["kind"]==row["kind"]
    assert rpc("tools/call",name="propose_interaction",arguments={}).get("isError")
    print("notebook + catalog + legacy tool rejection PASS")
    if "--write" in sys.argv:
        first=inspect("interaction_drafts",action="list",limit=10)
        assert first["retention"]=="until_sent_or_discarded" and first["expires_in_hours"] is None
        if first["next_offset"] is not None:
            second=inspect("interaction_drafts",action="list",limit=10,offset=first["next_offset"])
            assert not {r["id"] for r in first["drafts"]}.intersection(r["id"] for r in second["drafts"])
        print("permanent draft listing PASS")
    sys.exit(0)
if "--emotes" in sys.argv:
    catalog={t["name"]:t for t in rpc("tools/list")["tools"]}
    assert "bilibili_emotes" in catalog
    for name in ("analyze_bilibili","comment_replies"):
        assert "comment_emotes" in catalog[name]["inputSchema"]["properties"]
    def emote_test(name,expect_image=True,**kw):
        result=rpc("tools/call",name=name,arguments=kw)
        assert not result.get("isError"),name
        blocks=result["content"]
        data=json.loads(blocks[0]["text"])
        assert "emote_sheet" not in data and '"_emotes"' not in blocks[0]["text"]
        images=[x for x in blocks if x["type"]=="image"]
        assert len(images)==int(expect_image),(name,len(images))
        for img in images:
            with Image.open(io.BytesIO(base64.b64decode(img["data"]))) as sheet:
                assert sheet.format=="JPEG" and sheet.width>=214
                sheet.verify()
        return data
    q="[妙啊][给心心][拥抱]"
    for i in range(2):
        data=emote_test("bilibili_emotes",keyword=q)
        assert data["account"]=="assistant" and {x["name"] for x in data["items"]}==set(re.findall(r"\[[^]]+\]",q))
        assert all(x["access"]=="free" and not x.get("image_failed") for x in data["items"])
        print("emotes",data["catalog"],data["stats"],flush=True)
    assert "emote_images" in data["stats"]["cache_hits"]
    packs=emote_test("bilibili_emotes",False,action="packs",keyword="小黄脸")
    pid=next(x["pack_id"] for x in packs["items"] if x["name"]=="小黄脸")
    pack=emote_test("bilibili_emotes",pack_id=pid,limit=4)
    more=emote_test("bilibili_emotes",False,pack_id=pid,offset=pack["next_offset"],limit=4,images=False)
    assert not {x["id"] for x in more["items"]}.intersection(x["id"] for x in pack["items"])
    args=dict(video="BV17x411w7KC",account="assistant",mode="audience",community="comments",comment_limit=20)
    plain=emote_test("analyze_bilibili",False,**args)["comments"]
    assert "emotes" not in plain
    top=emote_test("analyze_bilibili",comment_emotes=True,**args)["comments"]
    root=next(x["root"] for x in top["sample"] if x.get("replies",0)>15)
    nested=emote_test("comment_replies",account="assistant",video=args["video"],root=root,comment_emotes=True)["replies"]
    for section,ref in ((top,"number"),(nested,"id")):
        items=section["emotes"]["items"]
        assert items and len({x["id"] for x in items})==len(items)
        assert all(not x.get("image_failed") and set(x["refs"])<={r[ref] for r in section["sample"]} for x in items)
        print("emote references",ref,len(items),sum(len(x["refs"]) for x in items))
    print("emotes PASS",len(catalog),"tools",flush=True)
    if set(sys.argv[1:])<={"--public","--emotes"}:sys.exit(0)
if "--experience" in sys.argv:
    def inspect_tool(name,**args):
        res=rpc("tools/call",name=name,arguments=args)
        assert not res.get("isError"),name
        blocks=res["content"]
        data=json.loads(blocks[0]["text"])
        assert not data.get("index_error")
        return data,[x["type"] for x in blocks]
    names={t["name"] for t in rpc("tools/list")["tools"]}
    assert {"video_shelf","bilibili_interact","interaction_drafts"}<=names
    assert "propose_interaction" not in names
    home,blocks=inspect_tool("bilibili_home",account="assistant",limit=8)
    assert home["items"] and "image" in blocks
    batch=home["batch_id"]
    snap,_=inspect_tool("bilibili_home",account="assistant",action="current",batch_id=batch)
    assert snap["items"][0]["bv"]==home["items"][0]["bv"]
    v,_=inspect_tool("video_metadata",account="assistant",video=f"#1@{batch}")
    assert v["bvid"]==home["items"][0]["bv"]
    inspect_tool("video_shelf",account="assistant",action="list",limit=1)
    if "--write" in sys.argv:inspect_tool("interaction_drafts",action="list")
    bv="BV18sGgzFEz1"
    _,blocks=inspect_tool("analyze_bilibili",video=bv,preset="casual",start=10,end=15,subtitles="none")
    assert "audio" in blocks and "image" in blocks
    d,blocks=inspect_tool("read_bilibili_media",video=bv,preset="immersive",start=90,seconds=3,max_frames=4)
    assert len(d["frame_times"])==4 and "audio" in blocks
    d,blocks=inspect_tool("watch_next",bv=bv,preset="casual",start=80,seconds=4,subtitles="none")
    assert d.get("resume_context") and "audio" in blocks
    print("collage + snapshot + shelf + presets + resume PASS")
if "--accounts" in sys.argv:
    catalog={t["name"]:t for t in rpc("tools/list")["tools"]}
    assert "watch_video" not in catalog and c.post("/watch/tick",json={}).status_code==404
    default=catalog["bilibili_home"]["inputSchema"]["properties"]["account"]["default"]
    def account_call(name,**kw):
        result=rpc("tools/call",name=name,arguments=kw)
        assert not result.get("isError"),name
        blocks=result["content"]
        return json.loads(blocks[0]["text"]),blocks
    for profile in ("owner","assistant"):
        info,_=account_call("my_bilibili",kind="profile",account=profile)
        assert info["logged_in"] and info["account"]==profile
    home,_=account_call("bilibili_home",limit=4,covers=1)
    assert home["account"]==default and home["items"]
    post,blocks=account_call("read_dynamic",post="[动态](https://t.bilibili.com/1279779997335158805)",images=1)
    assert post["attached"] and any(b["type"]=="image" for b in blocks)
    err=rpc("tools/call",name="read_dynamic",arguments=dict(post="https://example.invalid"))
    assert err["isError"] and json.loads(err["content"][0]["text"])["error"]=="invalid_link"
    bv="BV1V71NzKEJ3"
    def clip(**kw):return account_call("read_bilibili_media",video=bv,account="assistant",**kw)[0]
    duration=clip(media="metadata")["duration"]
    assert duration>7505
    data=clip(start=7501,seconds=4,fps=1)
    assert data["audio_range"]==[7501,7505] and len(data["frame_times"])==4
    progress,_=account_call("viewing_progress",account="assistant",bv=bv)
    assert progress["items"][0]["position"]==7505 and not data.get("history_sync")
    tail=clip(start=duration-3,seconds=8,fps=1)
    assert tail["clamped_to_end"] and tail["range"][1]==duration and len(tail["frame_times"])==3
    print("dual login, home, dynamic image, long DASH, tail, local position PASS",default,flush=True)
if "--media" in sys.argv:
    import asyncio,subprocess,wave,imageio_ffmpeg
    from mcp.types import CallToolResult
    from openai_video import respond_to_video_call
    bv="BV18sGgzFEz1"
    def read(kind,**kw):
        blocks=call("read_bilibili_media",video=bv,media=kind,**kw)
        info=json.loads(blocks[0]["text"])
        assert info["bvid"]==bv and info["media"]==kind
        if kind in ("av","audio","mp4"):
            assert info["audio_status"] in ("available","silent") and not info.get("audio_error")
            if kind!="mp4":assert info["audio_checked_range"]==info["audio_range"]
        print(kind,info.get("range"),info.get("frame_times"),info.get("audio_range"),info["stats"]["seconds"],flush=True)
        return info,blocks[1:]
    meta,_=read("metadata")
    print("source",meta["width"],meta["height"],meta["source_fps"],meta["has_audio"],flush=True)
    for extra in ({},{"fps":2}):
        info,blocks=read("av",start=10,seconds=4,max_frames=2,**extra)
        assert info["range"]==info["audio_range"]==[10,14]
        assert info["frame_times"]==[11,13] and "next_start" not in info
        sound=next(b for b in blocks if b["type"]=="audio")
        with wave.open(io.BytesIO(base64.b64decode(sound["data"]))) as wav:
            assert wav.getnframes()==96000 and wav.getframerate()==24000
    info,_=read("av",start=10,seconds=4,max_frames=2,fps=2,sampling="paged")
    assert info["audio_range"]==[10,11] and info["next_start"]==11
    info,blocks=read("av",start=15,seconds=5,fps=4)
    assert info["next_start"]==19 and info["range"]==[15,19]
    assert len([b for b in blocks if b["type"]=="image"])==16
    sound=next(b for b in blocks if b["type"]=="audio")
    assert sound["mimeType"]=="audio/wav"
    with wave.open(io.BytesIO(base64.b64decode(sound["data"]))) as wav:
        assert wav.getframerate()==24000 and wav.getnframes()==96000
    info,blocks=read("frames",start=info["next_start"],seconds=1,fps=4)
    assert len(info["frame_times"])==4 and all(b["type"]!="audio" for b in blocks)
    info,blocks=read("audio",start=19,seconds=1)
    assert [b["type"] for b in blocks]==["audio"]
    for options in ({},dict(fps=24,width=960,max_frames=2)):
        data,blocks=read("mp4",start=11,seconds=3,**options)
        resource=blocks[0]["resource"]
        raw=base64.b64decode(resource["blob"])
        assert resource["mimeType"]=="video/mp4" and len(raw)==data["mp4_bytes"]<=3_000_000
        fps=options.get("fps",4)
        edge=options.get("width",480)
        assert data["fps"]==fps and data["max_edge"]==edge and max(data["width"],data["height"])<=edge
        decoded=subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(),"-hide_banner","-xerror","-i","pipe:0",
                    "-map","0:v","-map","0:a","-progress","pipe:1","-f","null","-"],input=raw,capture_output=True,check=True)
        assert f"frame={3*fps}".encode() in decoded.stdout.splitlines() and data["frame_count"]==3*fps
        video_stream=next(s for s in decoded.stderr.splitlines() if b"Video: h264" in s)
        assert f"{data['width']}x{data['height']}".encode() in video_stream and f" {fps} fps".encode() in video_stream
        print("decoded MP4",data["width"],data["height"],fps,data["frame_count"],len(raw),flush=True)
    class RpcSession:
        async def call_tool(self,name,arguments):
            return CallToolResult.model_validate(rpc("tools/call",name=name,arguments=arguments))
    def adapter(kind,**kwargs):
        item=dict(type=kind,call_id="test",execution="client",video_id="clip",**kwargs)
        reply=asyncio.run(respond_to_video_call(RpcSession(),item,{"clip":bv}))
        assert reply["call_id"]=="test" and isinstance(reply["output"],dict),reply["type"]
        return reply["output"]
    assert adapter("video_metadata_call")["has_audio"]
    output=adapter("video_read_call",start_seconds=1,end_seconds=3,modalities=["audio","frames"],
                   frames=dict(fps=2,size=dict(width=384,height=216),crop=dict(x=0,y=0,width=256,height=144)))
    assert output["audio"]["start_seconds"]==1 and len(output["frames"])==4
    frame=output["frames"][0]["image_url"]
    assert Image.open(io.BytesIO(base64.b64decode(frame.split(",")[1]))).size==(384,216)
    print("WAV, JPEG, MP4, pagination and Responses client adapter PASS",flush=True)
if "--adaptive" in sys.argv:
    import wave
    def ids(**kw):
        block=call("search_bilibili",keyword="区间套定理",order="click",**kw)[0]
        data=json.loads(block["text"])
        assert data["returned"]==kw["limit"]
        return [row["bvid"] for row in data["results"]]
    first=ids(limit=20)
    assert ids(page=2,limit=3)==first[3:6]
    assert ids(offset=6,limit=7)==first[6:13]
    assert ids(offset=18,limit=5)==first[18:]+ids(page=3,limit=10)[:3]
    bv="BV18sGgzFEz1"
    for start,n in ((140,16),(148,4)):
        page=call("read_bilibili_media",bv=bv,start=start,end=150,fps=2)
        info=json.loads(page[0]["text"])
        assert len(info["frame_times"])==n and not info.get("index_error")
    coverage=json.loads(call("video_coverage",video=bv,start=140,seconds=10,step=1)[0]["text"])
    assert coverage["audio_ranges"]==[[140,150]]
    for item in coverage["bins"]:
        if not item.get("sample_times_truncated"):
            assert {item["start"],item["start"]+.5}<=set(item["sample_times"])
    blocks=call("read_bilibili_media",video=bv,start=60,seconds=30,sampling="adaptive",max_frames=16)
    d=json.loads(blocks[0]["text"])
    assert d["audio_range"]==[60,90] and not d["adaptive"].get("fallback")
    assert len(d["frame_times"])==sum(b["type"]=="image" for b in blocks)==16
    audio=next(b for b in blocks if b["type"]=="audio")
    with wave.open(io.BytesIO(base64.b64decode(audio["data"]))) as wav:
        assert (wav.getframerate(),wav.getnframes())==(24000,720000)
    print("Search, coverage and adaptive AV PASS",coverage["known_frame_times"],d["frame_times"],flush=True)
if "--streams" in sys.argv:
    for mode in ("sample","adaptive"):
        blocks=call("analyze_bilibili",video="BV18sGgzFEz1",mode=mode,start=0,end=12,frames=4,
                    subtitles="platform" if mode=="sample" else "auto")
        data=json.loads(blocks[0]["text"])
        imgs=[x for x in blocks if x["type"]=="image"]
        assert data["bvid"]=="BV18sGgzFEz1" and len(imgs)==4
        for x in imgs:Image.open(io.BytesIO(base64.b64decode(x["data"]))).verify()
        print(mode,len(imgs),data.get("subtitle_source"),data["stats"],flush=True)
if "--danmaku" in sys.argv:
    assert "什么梗" in call("vision_help")[0]["text"]
    assert "可见池" in call("vision_help",topic="danmaku")[0]["text"]
    bv="BV1nP1tzVEih"
    def dm(name,**kw):return json.loads(call(name,**kw)[0]["text"])
    args=dict(video=bv,mode="audience",community="danmaku",start=0,end=60)
    for order in ["time","spread"]:
        first=dm("analyze_bilibili",**args,danmaku_limit=3,danmaku_order=order)["danmaku"]
        assert first["next_offset"]==3
        second=dm("analyze_bilibili",**args,danmaku_limit=3,danmaku_order=order,danmaku_offset=3)["danmaku"]
        full=dm("analyze_bilibili",**args,danmaku_limit=6,danmaku_order=order)["danmaku"]
        assert sorted(first["sample"]+second["sample"])==sorted(full["sample"])
        print(order,first["available_in_range"],first["returned"],second["offset"])
    assert dm("search_video",bv=bv,kind="density",end=60)["hits"]
    assert dm("search_video",bv=bv,kind="danmaku",keyword=first["sample"][0][1][:3],end=60)["hits"]
    print("danmaku help + paging + search PASS",flush=True)
if "--timeline" in sys.argv:
    assert "content_items" in call("vision_help",topic="timeline")[0]["text"]
    bv="BV1nP1tzVEih"
    assert "绕过平台轨道" in call("vision_help",topic="subtitles")[0]["text"]
    for policy in ("platform","ocr"):
        cue=json.loads(call("analyze_bilibili",video=bv,mode="info",start=20,end=26,subtitles=policy)[0]["text"])
        print("caption check",policy,cue["subtitle_source"],len(cue.get("subtitle_cues",[])),flush=True)
        if policy=="platform":assert cue["subtitle_source"]=="bilibili"
        else:assert cue["subtitle_cues"] and all(x["source"]=="ocr" for x in cue["subtitle_cues"])
    for collect in (True,False):
        before=time.monotonic()
        blocks=call("video_timeline",bv=bv,start=0,end=12,step=3,images=2,collect=collect)
        data=json.loads(blocks[0]["text"])
        print("timeline",collect,round(time.monotonic()-before,2),data.get("collection"),flush=True)
        if collect:assert [x["status"] for x in data["collection"].values()]==[200,200]
        assert len(data["timeline"])==4 and data["images_returned"]==2
        frames=[f for row in data["timeline"] for f in row["frames"]]
        assert any(f["subtitles"] for f in frames)
        assert all(q["t"]<=f["t"]<q["end"] for f in frames for q in f["subtitles"])
        for block in blocks:
            if block["type"]=="image":Image.open(io.BytesIO(base64.b64decode(block["data"]))).verify()
        print(sorted(set().union(*(r.keys() for r in data["timeline"]))))
    coverage=json.loads(call("video_coverage",bv=bv,step=5)[0]["text"])
    assert coverage["known_frame_times"]>=4 and coverage["next_start"]==120
    def advance(chat=None,**args):
        params=dict(name="watch_next",arguments=dict(seconds=2,frames=4,fps=8,subtitles="platform",**args))
        if chat:params["_meta"]={"openai/session":chat}
        result=rpc("tools/call",**params)
        assert not result.get("isError"),"watch_next failed"
        return json.loads(result["content"][0]["text"])
    chats=[secrets.token_hex(10) for _ in range(2)]
    for i,(code,left) in enumerate([(bv,40),("BV1GJ411x7h7",42)]):
        assert advance(chats[i],bv=code,start=left)["continuation"]["scope"]=="chat"
    for i,(code,left) in enumerate([(bv,40.5),("BV1GJ411x7h7",42.5)]):
        d=advance(chats[i])
        assert d["range"][0]==left and d["bvid"]==code
    x=advance(bv=bv,start=40)["continuation"]["cursor"]
    y=advance(bv=bv,start=42)["continuation"]["cursor"]
    assert x!=y and advance(cursor=x)["range"][0]==40.5 and advance(cursor=y)["range"][0]==42.5
    assert rpc("tools/call",name="watch_next",arguments={}).get("isError")
    print("chat isolation + fallback + frame subtitles PASS")
if "--sheets" in sys.argv:
    assert "sampling" in call("vision_help")[0]["text"]
    assert "focus_time" in call("vision_help",topic="sampling")[0]["text"]
    bv="BV1GJ411x7h7"
    for layout,n,pages,details in [("2x2",7,2,0),("4x4",96,6,0),("mixed",64,4,8),("mixed",64,4,8)]:
        args=dict(video=bv,mode="sample",start=0,end=80,layout=layout,frames=n,subtitles="platform")
        if details:args["focus_time"]=44
        blocks=call("analyze_bilibili",**args)
        meta=json.loads(blocks[0]["text"])
        assert not meta.get("index_error") and "representatives" not in meta
        imgs=[base64.b64decode(x["data"]) for x in blocks if x["type"]=="image"]
        assert len(imgs)==pages+details
        assert len(meta["sampling"]["times_seconds"])==n
        assert meta["sampling"]["times_seconds"]==sorted(meta["sampling"]["times_seconds"])
        for buf in imgs:Image.open(io.BytesIO(buf)).verify()
        if details:assert 44 in meta["sampling"]["detail_times"]
        print(layout,n,len(imgs),sum(map(len,imgs)),meta["stats"],flush=True)
    args=dict(video=bv,mode="sample",start=40,end=45,layout="2x2",frames=8,fps=12,region=[.25,.2,.75,.8],subtitles="platform")
    first=json.loads(call("analyze_bilibili",**args)[0]["text"])
    args["start"]=first["next_frame_start"]
    second=json.loads(call("analyze_bilibili",**args)[0]["text"])
    assert first["sampling"]["times_seconds"][-1]<second["sampling"]["times_seconds"][0]
    print("sheets, zoom, pagination PASS",flush=True)
if "--perception" in sys.argv:
    directory=call("vision_help")[0]["text"]
    for topic in ("accounts","visual","sampling","subtitles","audio","music","search","community","memory","performance"):
        assert topic in directory and len(call("vision_help",topic=topic)[0]["text"])>70
    print("guide PASS",flush=True)
    def obj(name,**kw):
        data=json.loads(call(name,**kw)[0]["text"])
        assert not data.get("index_error"),data.get("index_error")
        return data
    bv="BV1GJ411x7h7"
    track=obj("music_features",video=bv,start=42,end=72)
    song=track["music"]
    assert song["notes"] and song["beats"] and all(42<=n["t"]<n["end"]<=72 for n in song["notes"])
    assert obj("search_video",bv=bv,kind="pitch_note",start=42,end=72)["hits"]
    print("music PASS",song["bpm"],len(song["beats"]),len(song["notes"]),track["stats"],flush=True)
    bv="BV1nP1tzVEih"
    assert obj("analyze_bilibili",video=bv,mode="info",start=20,end=26)["subtitle_source"]=="bilibili"
    for fps in (2,4):
        data=obj("analyze_bilibili",video=bv,mode="info",start=20,end=27,subtitles="ocr",subtitle_fps=fps)
        assert data["subtitle_cues"] and not data.get("whisper_error") and not data.get("ocr_error")
        assert all(x["source"]=="ocr" for x in data["subtitle_cues"])
        assert data["subtitle_next_start"]==(26 if fps==4 else None)
        print("OCR PASS",fps,data["subtitle_region"],len(data["subtitle_cues"]),data["stats"],flush=True)
if "--write" in sys.argv:
    assert "memory:write" in r.json()["scope"].split()
    bv="BV1nP1tzVEih"
    call("video_metadata",video=bv)
    n=json.loads(call("edit_memory",bv=bv,action="add",text="OAuth smoke test")[0]["text"])["note_id"]
    assert json.loads(call("edit_memory",bv=bv,action="delete",note_id=n)[0]["text"])["note_id"]==n
    print("memory write + delete PASS")
else:
    test=rpc("tools/call",name="edit_memory",arguments=dict(bv="BV1nP1tzVEih",action="add",text="must be denied"))
    assert test["isError"] and "memory:write" in test["content"][0]["text"]
assert call("vision_check")[0]["type"]=="image"
for i in range(2):
    import time
    t=time.monotonic()
    out=call("analyze_bilibili",video="BV1GJ411x7h7",start=0,end=10,frames=3)
    images=[x for x in out if x["type"]=="image"]
    print("frames",len(images),"text",out[0].get("text","")[:100],"elapsed",round(time.monotonic()-t,2),flush=True)
    assert len(images)==3
    for x in images: Image.open(io.BytesIO(base64.b64decode(x["data"]))).verify()
print("PASS")

