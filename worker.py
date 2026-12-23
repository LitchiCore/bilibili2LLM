import profiles
import asyncio, hashlib, json, os, signal, sys, time
from pathlib import Path
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.responses import JSONResponse,Response
import uvicorn
from observation import prune as prune_media

cache=Path(os.environ["CACHE_DIRECTORY"])
busy=asyncio.Lock()
light_sem=asyncio.Semaphore(3)
LIGHT_MODES={"metadata","audience","replies","search","my_bili","dynamic","interaction"}
MAX_WAITERS=8
inflight={}
active_jobs=0
interactive_waiters=0
def prune():
    prune_media(cache)

def cache_bytes():
    total=0
    try:
        for d in cache.iterdir():
            if d.is_symlink():continue
            if d.is_file():total+=d.stat().st_size
            elif d.is_dir():total+=sum(p.stat().st_size for p in d.iterdir() if p.is_file())
    except OSError:
        return 0
    return total

async def run_job(body,job):
    started=time.monotonic()
    is_prefetch=job.get("mode")=="prefetch" or job.get("cache_only",False)
    sess=profiles.path(job.get("account","owner"))
    salt="v18:"+(str(sess.stat().st_mtime_ns) if sess.exists() else "-")
    if job.get("mode") in ("media","sample","adaptive","keyframes","music","audio","info"):salt+=":audio-status-v1"
    if job.get("media")=="mp4":salt+=":mp4-v3"
    if job.get("mode")=="adaptive" or job.get("community") in ("auto","both","danmaku"):salt+=":timed"
    if job.get("gemini"):
        import gemini
        if not gemini.enabled(): return Response(status_code=403)
    key=body
    if job.get("mode")=="media":
        key=json.dumps({k:v for k,v in job.items() if k!="cache_only"},sort_keys=True).encode()
    path=cache/(hashlib.sha256(key+salt.encode()).hexdigest()+".json")
    result=None
    if job.get("mode") not in ("my_bili","search","interaction","dynamic","prefetch") and path.exists() and not job.get("refresh") and ((job.get("community","none")=="none" and job.get("mode") not in ("metadata","search")) or time.time()-path.stat().st_mtime<=300):
        try: result=json.loads(path.read_bytes())
        except (ValueError,OSError): path.unlink(missing_ok=True)
    if result is not None:
        result["stats"]=dict(seconds=round(time.monotonic()-started,4),download_payload_bytes=0,
            gpu_peak_mib=0,asr_seconds=0,cache_hits=["result"],
            **{k:result["stats"][k] for k in ("sampled_frames","sheets","individual_images") if k in result["stats"]})
        return JSONResponse(result)
    p=await asyncio.create_subprocess_exec(sys.executable,"media.py",stdin=-1,stdout=-1,stderr=-3,start_new_session=True)
    try:
        timeout=4 if job.get("cache_only") else (20 if is_prefetch else 75)
        out,_=await asyncio.wait_for(p.communicate(body),timeout)
    except asyncio.TimeoutError:
        return Response(status_code=504)
    finally:
        if p.returncode is None:
            try: os.killpg(p.pid,signal.SIGKILL)
            except ProcessLookupError: pass
            await p.wait()
    if p.returncode==43 and len(out)<4096:
        return JSONResponse(json.loads(out),status_code=422)
    if p.returncode in (41,42):
        return JSONResponse({"error":"video_stream" if p.returncode==41 else "audio_stream"},status_code=422)
    if p.returncode or len(out)>4500000+6*560000: return Response(status_code=422)
    result=json.loads(out)
    result["stats"]["seconds"]=round(time.monotonic()-started,3)
    out=json.dumps(result,ensure_ascii=False).encode()
    if result.get("audio_error") or job.get("comment_emotes") or job.get("mode") in ("search","interaction","dynamic","prefetch"):
        return Response(out,media_type="application/json")
    if job.get("mode")!="my_bili" and not (job.get("gemini") and not result.get("gemini")) and not result.get("error") and not result.get("cover_error") and not result.get("covers_failed") and not result.get("ocr_error") and not result.get("whisper_error") and result.get("subtitle_source")!="failed" and not result.get("comments",{}).get("images_failed") and not any("error" in result.get(k,{}) for k in ("comments","danmaku")):
        tmp=path.with_suffix(".tmp")
        tmp.write_bytes(out)
        tmp.replace(path)
    return Response(out,media_type="application/json")

def overloaded():
    return JSONResponse({"error":"busy","retry_after_ms":3000},status_code=429,
                        headers={"Retry-After":"3"})

async def execute(body,job,light,background):
    global interactive_waiters,active_jobs
    is_prefetch=job.get("mode")=="prefetch" or job.get("cache_only",False)
    if is_prefetch and (active_jobs>0 or busy.locked() or interactive_waiters or cache_bytes()>1_500_000_000):
        return JSONResponse({"skipped":"budget","stats":{}})
    gate=light_sem if light else busy
    if not light:
        if background and (busy.locked() or interactive_waiters):
            return overloaded()
        if interactive_waiters>=MAX_WAITERS:
            return overloaded()
        interactive_waiters+=1
    try:
        await asyncio.wait_for(gate.acquire(),.05 if background else 20)
    except asyncio.TimeoutError:
        return overloaded()
    finally:
        if not light:interactive_waiters-=1
    active_jobs+=1
    try:
        if not light and active_jobs==1:prune()
        return await run_job(body,job)
    finally:
        gate.release()
        active_jobs-=1
        if not active_jobs:prune()

async def call(r):
    try:
        body=await r.body()
        job=json.loads(body)
    except ValueError:
        return Response(status_code=400)
    if not isinstance(job,dict) or job.get("account","owner") not in profiles.PROFILES:return Response(status_code=400)
    light=job.get("mode") in LIGHT_MODES or job.get("media")=="metadata"
    background=r.headers.get("x-vision-priority")=="background"
    # Normalize the in-flight key only. Keep the original bytes for existing disk caches.
    key=hashlib.sha256(json.dumps(job,sort_keys=True,separators=(",",":")).encode()).digest()
    task=inflight.get(key)
    shared=task is not None
    if not shared:
        if len(inflight)>=20:return overloaded()
        task=asyncio.create_task(execute(body,job,light,background))
        inflight[key]=task
        task.add_done_callback(lambda done:inflight.pop(key,None))
    # One disconnected client must not cancel the work for the other callers.
    response=await asyncio.shield(task)
    if shared and response.status_code==200:
        data=json.loads(response.body)
        stats=data["stats"]
        stats["download_payload_bytes"]=0
        stats["coalesced"]=True
        return JSONResponse(data)
    return response

async def refresh_emotes():
    import emotes
    if active_jobs or interactive_waiters or not await asyncio.to_thread(emotes.due):
        return True
    job=dict(mode="my_bili",kind="emotes",action="sync",account="assistant")
    response=await execute(json.dumps(job).encode(),job,True,True)
    return response.status_code==200

async def clean():
    retry_at=0
    while True:
        if not active_jobs:prune()
        await asyncio.sleep(120)
        if time.monotonic()>=retry_at:
            try:
                if await refresh_emotes():continue
            except Exception:
                pass
            print("Emote index deferred for 30 minutes",file=sys.stderr,flush=True)
            retry_at=time.monotonic()+1800
from contextlib import asynccontextmanager
@asynccontextmanager
async def lifespan(app):
    task=asyncio.create_task(clean())
    try: yield
    finally: task.cancel()
app=Starlette(routes=[Route("/",call,methods=["POST"])],lifespan=lifespan)
if __name__=="__main__":
    uvicorn.run(app,uds="/run/vision-media/api.sock",access_log=False)

