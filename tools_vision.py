"""MCP operations for independent retrieval, search and owner-controlled writes."""
import profiles
import json,base64,math,httpx,timeline
from typing import Literal,Annotated
from pydantic import Field
from mcp.server.fastmcp import Image
from mcp.types import ToolAnnotations,CallToolResult,TextContent
import auth as a, library as lib, indexer
from vision_help import Topic,guide
from perception import region_box
Video=Annotated[str,Field(max_length=2048)]
BV=Annotated[str,Field(pattern=r"^BV[A-Za-z0-9]{10}$")]
Part=Annotated[int,Field(ge=1,le=1000)]
Time=Annotated[float,Field(ge=0,le=864000,allow_inf_nan=False)]
Step=Annotated[float,Field(ge=.2,le=60,allow_inf_nan=False)]
Source=Literal["subtitle","music","ocr","audio","visual","danmaku","comments"]
Kind=Literal["all","pitch_note","beat","tempo","subtitle","ocr","motion","cut","event","speaker","sound","quiet","rate","danmaku","density","comments","replies","interval","frame","note"]

def tool_error(data):
    return CallToolResult(isError=True,content=[TextContent(type="text",text=lib.dump(data))])

def worker_error(r):
    if r.status_code in (429,503,504):return retry_error(r.status_code)
    if r.status_code!=200:
        try:return tool_error(r.json())
        except ValueError:return tool_error(dict(error="worker_failure",status=r.status_code))
    data=r.json()
    if data.get("error"):return tool_error(data)
    return None

def retry_error(status,delay=3000):
    reason={429:"busy",503:"worker_unavailable",504:"timeout"}[status]
    hint="缩短片段或减少帧数后重试" if status==504 else "等待后重试，避免并发重发"
    message=lib.dump(dict(error=reason,status=status,retry_after_ms=delay,hint=hint))
    return CallToolResult(isError=True,content=[TextContent(type="text",text=message)])

def register(mcp,read,security,analyze,fetch_worker):
    readonly=dict(annotations=read,meta=security,structured_output=False)
    write=dict(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=True,openWorldHint=False),
        meta={"securitySchemes":[{"type":"oauth2","scopes":[a.SCOPE,a.WRITE]}]},structured_output=False)
    def denied():
        request=mcp.get_context().request_context.request
        if request.scope.get("memory_write"):return None
        return CallToolResult(isError=True,content=[TextContent(type="text",text="请重新授权 memory:write，原只读授权仍可使用。")],
            _meta={"mcp/www_authenticate":[f'Bearer resource_metadata="{a.ISS}{a.META}/mcp", error="insufficient_scope", scope="{a.SCOPE} {a.WRITE}"']})

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True,destructiveHint=False,openWorldHint=False),
              meta=security,structured_output=False)
    async def vision_help(topic:Topic="overview"):
        """Optional Chinese field guide. Get the problem-to-tool quick reference or one chapter with examples, limits and recovery. No media access."""
        return guide(topic)

    @mcp.tool(**readonly)
    async def video_coverage(bv:BV,page:Part=1,start:Time=0,end:Time=0,step:Literal[1,5,10,30,60,120,300,600]=30):
        """Map actual frame samples, gaps, delivered audio_ranges, indexed subtitle_ranges and separate mp4_ranges. Up to 24 bins. Follow next_start. Sampling or resource delivery cannot establish that a client watched the whole interval."""
        return lib.dump(timeline.coverage(lib.key(bv,page),start,end,step))

    @mcp.tool(**readonly)
    async def video_timeline(bv:BV,page:Part=1,start:Time=0,end:Time=0,step:Literal[1,2,3,5,10,15,30]=5,
                             images:Annotated[int,Field(ge=0,le=6)]=0,collect:bool=False):
        """Align frames, captions, OCR, estimated speakers/events, levels, notes and danmaku by original seconds. Cached by default. collect=true fetches frames, captions, audio and danmaku for this page. Up to 12 bins or 60 s. frames[].subtitles matches each retained frame at its exact timestamp. Request images for JPEGs. See vision_help('timeline')."""
        v=lib.key(bv,page)
        report={}
        if collect:
            stop=min(end or 864000,start+min(60,12*step))
            if stop<=start:raise ValueError("无效时间范围")
            for spec in (dict(mode="sample",width=480,frames=min(12,math.ceil((stop-start)/step)),fps=0,
                              layout="single",community="danmaku",danmaku_limit=300,subtitles="platform"),
                         dict(mode="audio",events=True,speakers=True,chart=False,subtitles="auto")):
                job=dict(video=f"https://www.bilibili.com/video/{bv}?p={page}",start=start,end=stop,**spec)
                item=report[job["mode"]]={}
                try:
                    r=await fetch_worker(job)
                    item["status"]=r.status_code
                    if r.status_code in (429,503,504):item["retry_after_ms"]=3000
                    if r.status_code!=200:break
                    d=r.json()
                    lib.record(d,job,resume=False)
                    item.update(subtitles=d.get("subtitle_source"),subtitle_next_start=d.get("subtitle_next_start"),
                                stats=d.get("stats"),danmaku_next_offset=d.get("danmaku",{}).get("next_offset"))
                    if "error" in d.get("danmaku",{}):item["danmaku_error"]=True
                except httpx.HTTPError:
                    item["error"]="worker unavailable"
                    break
        try:data,frames=timeline.aligned(v,start,end,step,images)
        except ValueError as exc:
            if not report:raise
            return [lib.dump(dict(error=str(exc),collection=report))]
        if report:data["collection"]=report
        result=[lib.dump(data)]
        for fid,t,raw in frames:
            result.extend([f"frame {fid} @ {t}s",Image(data=raw,format="jpeg")])
        return result

    @mcp.tool(**readonly)
    async def watch_next(seconds:Annotated[float,Field(ge=.1,le=180)]=30,bv:BV|None=None,page:Part=1,start:Time|None=None,
                         frames:Annotated[int,Field(ge=1,le=96)]|None=None,layout:Literal["auto","single","2x2","4x4","mixed"]="auto",
                         fps:Annotated[float,Field(ge=0,le=30)]=0,width:Literal[320,480,720,960]=480,
                         subtitles:Literal["auto","platform","local","ocr","none"]="auto",danmaku:bool=True,
                         cursor:Annotated[str,Field(pattern=r"^c_[a-f0-9]{24}$")]|None=None):
        """Continue this chat's visual analysis, never playback. Includes danmaku by default (danmaku=false to skip). Pass the previous continuation.cursor when present. Otherwise use chat context or explicit bv, page and start. Stop at finished=true."""
        scope=cursor or timeline.chat_scope(mcp)
        v,left=timeline.position(bv,page,start,scope)
        if left is None:return [lib.dump(dict(video=v,finished=True))]
        if left>=864000:raise ValueError("起点超出视频范围")
        code,part=v.split(":")
        return await analyze(dict(video=f"https://www.bilibili.com/video/{code}?p={part}",mode="sample",
            start=left,end=min(864000,left+seconds),frames=frames,width=width,layout=layout,fps=fps,
            subtitles=subtitles,community="danmaku" if danmaku else "none"),scope=scope)

    @mcp.tool(**readonly)
    async def search_bilibili(keyword:Annotated[str,Field(min_length=1,max_length=120)],
                              order:Literal["totalrank","click","pubdate","dm","stow"]="totalrank",
                              duration:Literal["all","under_10m","10_30m","30_60m","over_60m"]="all",
                              page:Annotated[int,Field(ge=1,le=400)]=1,
                              limit:Annotated[int,Field(ge=1,le=20)]=8,
                              offset:Annotated[int,Field(ge=0,lt=400)]|None=None,
                              covers:Annotated[int,Field(ge=0,le=6)]=0,
                              cover_offset:Annotated[int,Field(ge=0,le=20)]=0):
        """Find videos by keyword, topic or uploader. Inspect BVs with analyze_bilibili. Page is 1-based at the requested limit. Prefer next_offset as offset (overrides page), especially when changing limit. Up to 400 results. Optional covers returns JPEGs from this slice."""
        q=keyword.strip()
        if not q: raise ValueError("搜索关键词不能为空")
        if offset is None:offset=(page-1)*limit
        if offset>=400:raise ValueError("最多访问前 400 条搜索结果")
        r=await fetch_worker(dict(mode="search",keyword=q,order=order,duration=duration,offset=offset,limit=limit,covers=covers,cover_offset=cover_offset))
        if error:=worker_error(r):return error
        data=r.json()
        pics=data.pop("cover_images",[])
        out=[lib.dump(data)]
        for num,bvid,title,b64 in pics:
            out.extend([f"搜索结果 #{num} 封面 · {bvid} · {title}",Image(data=base64.b64decode(b64),format="jpeg")])
        return out

    @mcp.tool(**readonly)
    async def my_bilibili(kind:Literal["profile","home","history","watchlater","likes","coins","favorites"]="history",
                          folder_id:Annotated[str,Field(pattern=r"^(?:[0-9]{1,20})?$")]="",
                          keyword:Annotated[str,Field(max_length=120)]="",
                          page:Annotated[int,Field(ge=1,le=50)]=1,
                          limit:Annotated[int,Field(ge=1,le=30)]=15,
                          cursor_max:Annotated[int,Field(ge=0)]=0,
                          cursor_view_at:Annotated[int,Field(ge=0)]=0,
                          covers:Annotated[int,Field(ge=0,le=6)]=0,
                          cover_offset:Annotated[int,Field(ge=0,le=30)]=0):
        """Read the user's own Bilibili account lists (profile checks login, home is personalized): history (recent watched), watchlater, likes, coins, or favorites (omit folder_id to list favorite folders first, then pass folder_id to read items). Optional keyword filter, pagination (history uses next_cursor.cursor_max & cursor_view_at), and covers=1-6 (with cover_offset) to attach cover JPEGs."""
        r=await fetch_worker(dict(mode="my_bili",kind=kind,folder_id=folder_id,keyword=keyword.strip(),
            page=page,limit=limit,cursor_max=cursor_max,cursor_view_at=cursor_view_at,covers=covers,cover_offset=cover_offset))
        if error:=worker_error(r):return error
        data=r.json()
        pics=data.pop("cover_images",[])
        out=[lib.dump(data)]
        for num,bvid,title,b64 in pics:
            out.extend([f"列表 #{num} 封面 · {bvid} · {title}",Image(data=base64.b64decode(b64),format="jpeg")])
        return out

    @mcp.tool(**readonly)
    async def bilibili_home(page:Annotated[int,Field(ge=1,le=50)]=1,limit:Annotated[int,Field(ge=1,le=30)]=10,
                            covers:Annotated[int,Field(ge=0,le=6)]=0):
        """Personalized Bilibili homepage of the selected account. No preset interests. Live batches may overlap. Use the same account for follow-ups."""
        return await my_bilibili(kind="home",page=page,limit=limit,covers=covers)

    @mcp.tool(**readonly)
    async def read_dynamic(post:Annotated[str,Field(min_length=1,max_length=2048)],images:Annotated[int,Field(ge=0,le=6)]=3,
                           offset:Annotated[int,Field(ge=0,le=200)]=0):
        """Read a Bilibili post (t.bilibili.com, opus, short link or numeric ID), repost source, text, video BV and pictures. Use next_offset for more images."""
        r=await fetch_worker(dict(mode="dynamic",post=post,images=images,offset=offset))
        if error:=worker_error(r):return error
        data=r.json()
        pics=data.pop("images")
        data["attached"]=[dict(index=n,animation=a) for n,a,_ in pics]
        result=[lib.dump(data)]
        for n,_,jpg in pics:result.extend([f"动态配图 #{n+1}",Image(data=base64.b64decode(jpg),format="jpeg")])
        return result

    @mcp.tool(**readonly)
    async def viewing_progress(bv:BV|None=None,page:Part=1):
        """Last local analysis positions and thoughts per video, or 12 recent. Sampling is not proof of playback. No Bilibili history write."""
        return lib.dump(lib.progress(lib.key(bv,page) if bv else ""))

    @mcp.tool(**write)
    async def report_progress(bv:BV,position:Time,page:Part=1,thought:Annotated[str,Field(max_length=400)]=""):
        """Save a local resume position in seconds, optionally with a subjective thought, for a previously read video. Never sends playback to Bilibili."""
        if error:=denied():return error
        v=lib.key(bv,page)
        with lib.db:lib.set_progress(v,position,"manual",thought)
        return lib.dump(lib.progress(v))

    @mcp.tool(**write)
    async def propose_interaction(bv:BV,action:Literal["like","coin","favorite","follow"],
                                  reason:Annotated[str,Field(min_length=1,max_length=180)],
                                  folder_id:Annotated[str,Field(pattern=r"^(?:[1-9][0-9]{0,19})?$")]=""):
        """Queue a proposal for the assistant account only. Follow targets this video's uploader. Coin means one coin. Favorite needs folder_id. Each request requires separate local human approval. Never say a proposal was executed."""
        if error:=denied():return error
        if (action=="favorite")!=bool(folder_id):raise ValueError("仅收藏操作需提供 folder_id")
        r=await fetch_worker(dict(mode="interaction",kind="proposal",action=action,bvid=bv,reason=reason,folder_id=folder_id))
        if error:=worker_error(r):return error
        return lib.dump(r.json())

    @mcp.tool(**readonly)
    async def music_features(video:Video,start:Time=0,end:Time=0):
        """HTDemucs vocal separation, RMVPE monophonic vocal notes with timestamps, beat positions and estimated BPM. Up to 30 s, follow next_start. Not a complete score."""
        return await analyze(dict(video=video,mode="music",start=start,end=end))

    @mcp.tool(**readonly)
    async def video_metadata(video:Video,cover:bool=False,refresh:bool=False):
        """Bilibili description, cover URL or image, publication time, tags, engagement counts, parts, collection and chapters. Refresh bypasses cached statistics."""
        return await analyze(dict(video=video,mode="metadata",cover=cover,refresh=refresh,start=0,end=0))

    @mcp.tool(**readonly)
    async def scan_text(video:Video,start:Time=0,end:Time=0,step:Step=2,region:list[float]|None=None,keyword:str=""):
        """Local Chinese/English/Japanese OCR. Step in seconds, optional normalized xyxy crop. Up to 48 frames per call. Search indexed hits with search_video."""
        region_box(region)
        return await analyze(dict(video=video,mode="ocr",start=start,end=end,step=step,region=region,width=720),keyword)

    @mcp.tool(**readonly)
    async def audio_features(video:Video,start:Time=0,end:Time=0,events:bool=True,speakers:bool=False,chart:bool=False,
                             subtitles:Literal["auto","platform","local"]="auto"):
        """Up to 120 s. Pitch, level, pauses, caption rate, optional sound events, speaker turns and time-aligned spectrogram. Estimates do not establish emotion or identity."""
        return await analyze(dict(video=video,mode="audio",start=start,end=end,events=events,speakers=speakers,chart=chart,subtitles=subtitles))

    @mcp.tool(**readonly)
    async def scene_changes(video:Video,start:Time=0,end:Time=0,hz:Literal[1,2,4]=2):
        """Locate cuts and motion peaks over up to 120s. Returns strongest changes, indexes all samples."""
        return await analyze(dict(video=video,mode="visual",start=start,end=end,hz=hz,width=720))

    @mcp.tool(**readonly)
    async def comment_replies(video:Video,root:Annotated[str,Field(pattern=r"^[0-9]{1,23}$")],reply_page:Annotated[int,Field(ge=1,le=10000)]=1):
        """Read a Bilibili comment thread by root string from analyze_bilibili comments. 20 replies/page."""
        return await analyze(dict(video=video,mode="replies",root=root,reply_page=reply_page,start=0,end=0))

    @mcp.tool(**readonly)
    async def search_video(bv:BV,page:Part=1,kind:Kind="all",keyword:Annotated[str,Field(max_length=200)]="",start:Time=0,end:Time=0,
            limit:Annotated[int,Field(ge=1,le=80)]=20,offset:Annotated[int,Field(ge=0)]=0,minimum:Annotated[float,Field(ge=0,le=1)]=0):
        """Search previously indexed content by substring, kind and seconds. minimum filters motion, event score or OCR confidence. Use kind='danmaku' for viewer phrases, 'density' for reaction peaks in indexed ten-second bins. Partial indexing can bias rankings. Comments have no video time."""
        return lib.dump(lib.search(lib.key(bv,page),kind,keyword,start,end,limit,offset,minimum))

    @mcp.tool(**readonly)
    async def video_memory(bv:str="",page:Part=1,frame_id:int=0,offset:Annotated[int,Field(ge=0)]=0):
        """List 25 recent videos, inspect a BV's metadata and coverage, or fetch retained frame by search_video frame id. Notes are subjective."""
        v=lib.key(bv,page) if bv else ""
        if not frame_id:return [lib.dump(lib.history(v,offset))]
        row=lib.db.execute("SELECT t,image,detail FROM entries WHERE v=? AND id=? AND kind='frame'",(v,frame_id)).fetchone()
        if not row:return ["画面未保留，请按时间重新抽帧"]
        return [lib.dump(dict(v=v,t=row[0],region=json.loads(row[2]))),Image(data=row[1],format="jpeg")]

    @mcp.tool(**write)
    async def edit_memory(bv:BV,action:Literal["add","update","delete","forget"],page:Part=1,note_id:int=0,text:Annotated[str,Field(max_length=3000)]="",start:Time=0,end:Time=0):
        """Add or replace a subjective observation note. delete removes a note by id. Only on explicit user request, forget erases this BV part's complete history and index."""
        return denied() or lib.dump(lib.edit(lib.key(bv,page),action,note_id,text,start,end))

    @mcp.tool(**write)
    async def index_video(bv:BV,sources:list[Source],page:Part=1,start:Time=0,end:Time=0,step:Step=3,region:list[float]|None=None):
        """Start resumable indexing for selected sources only. end=0 to end; OCR step in seconds, normalized xyxy region. comments are global roots. Returns job id."""
        error=denied()
        if error:return error
        region_box(region)
        return lib.dump(indexer.start(bv,page,sources,start,end,step,region))

    @mcp.tool(**readonly)
    async def index_status(job_id:str=""):
        """Read progress and source warnings for a job or the latest one."""
        return lib.dump(indexer.status(job_id))

    @mcp.tool(**write)
    async def cancel_index(job_id:str):
        """Stop an indexing job after the current worker request. Keeps already indexed results."""
        error=denied()
        if error:return error
        job=indexer.status(job_id)
        if job:indexer.update(job_id,"cancelled",job["params"])
        return lib.dump(indexer.status(job_id))

