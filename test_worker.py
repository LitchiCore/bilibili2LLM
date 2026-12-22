"""Concurrency and cancellation tests without real downloads."""
import asyncio
import json
import tempfile
import unittest
from unittest.mock import patch

class Request:
    headers={}
    def __init__(self,**job):self.job=job
    async def body(self):return json.dumps(self.job).encode()

class WorkerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict("os.environ",CACHE_DIRECTORY=tmp):
            import worker
        self.w=worker
        for name,value in dict(busy=asyncio.Lock(),light_sem=asyncio.Semaphore(3),
                               inflight={},prune=lambda:None).items():
            self.enterContext(patch.object(worker,name,value))

    async def test_shared_job_survives_cancellation(self):
        w=self.w
        ready,release=asyncio.Event(),asyncio.Event()
        async def run(body,job):
            ready.set()
            await release.wait()
            return w.JSONResponse(dict(stats=dict(download_payload_bytes=12)))
        with patch.object(w,"run_job",side_effect=run) as mock:
            first=asyncio.create_task(w.call(Request(mode="media",video="a")))
            await asyncio.wait_for(ready.wait(),1)
            rest=[asyncio.create_task(w.call(Request(video="a",mode="media"))) for _ in range(5)]
            first.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):await first
            for response in await asyncio.gather(*rest):
                stats=json.loads(response.body)["stats"]
                self.assertTrue(stats["coalesced"])
                self.assertEqual(stats["download_payload_bytes"],0)
            mock.assert_awaited_once()
            self.assertFalse(w.inflight)

    async def test_emotes_idle_only(self):
        w=self.w
        with patch("emotes.due",return_value=True) as due,patch.object(w,"execute") as run:
            with patch.object(w,"active_jobs",1):
                await w.refresh_emotes()
                due.assert_not_called()
            run.return_value=w.Response(status_code=200)
            self.assertTrue(await w.refresh_emotes())
            self.assertEqual(run.await_args.args[1],dict(mode="my_bili",kind="emotes",action="sync",account="assistant"))
            self.assertEqual(run.await_args.args[2:],(True,True))

    async def test_prewarm_yields_to_foreground(self):
        w=self.w
        req=Request(mode="media",media="av",cache_only=True)
        req.headers={"x-vision-priority":"background"}
        with patch.object(w,"run_job") as run,patch.object(w,"active_jobs",1):
            self.assertEqual(json.loads((await w.call(req)).body)["skipped"],"budget")
            run.assert_not_awaited()

    async def test_queue_and_light_pool(self):
        w=self.w
        started,release=asyncio.Event(),asyncio.Event()
        async def run(body,job):
            if job["mode"]=="media":
                started.set()
                await release.wait()
            return w.JSONResponse(dict(stats={}))
        with patch.object(w,"run_job",side_effect=run):
            jobs=[asyncio.create_task(w.call(Request(mode="media",video=i))) for i in range(6)]
            await asyncio.wait_for(started.wait(),1)
            light=await asyncio.wait_for(w.call(Request(mode="search")),1)
            self.assertEqual(light.status_code,200)
            with patch.object(w,"MAX_WAITERS",1):
                full=await w.call(Request(mode="media",video=10))
                self.assertEqual(full.status_code,429)
                self.assertEqual(int(full.headers["Retry-After"])*1000,json.loads(full.body)["retry_after_ms"])
            release.set()
            self.assertEqual([r.status_code for r in await asyncio.gather(*jobs)],[200]*6)
            self.assertEqual(w.interactive_waiters,0)
