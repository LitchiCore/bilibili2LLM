"""Run separately. OAuth state and the MCP application live in a temporary directory."""
import base64
import hashlib
import io
import json
import os
import secrets
import sqlite3
from functools import partial
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit

import imageio_ffmpeg
from starlette.testclient import TestClient


class MediaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import sys
        if "auth" in sys.modules:
            raise unittest.SkipTest("run test_multimodal separately")
        cls.tmp=tempfile.TemporaryDirectory()
        cls.env=patch.dict(os.environ,STATE_DIRECTORY=cls.tmp.name,
                           B2L_HOST="media.example.test", B2L_OWNER="test-owner",
                           BILIBILI2LLM_GEMINI_CLI="1",VISION_GEMINI="1")
        cls.env.start()
        # TestClient runs ASGI on its own thread, unlike the production process.
        with patch("sqlite3.connect",partial(sqlite3.connect,check_same_thread=False)):
            import server,auth,media
        cls.server,cls.auth,cls.media=server,auth,media
        cls.client=TestClient(server.app,base_url=auth.ISS,follow_redirects=False)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None,None,None)
        cls.auth.DB.close()
        cls.server.library.db.close()
        cls.env.stop()
        cls.tmp.cleanup()

    def test_clients(self):
        a=self.auth
        c=self.client
        cfg=json.loads(Path("gemini-mcp.example.json").read_text())["mcpServers"]["bilibili2LLM"]["oauth"]
        verifier=secrets.token_urlsafe(48)
        params=dict(client_id=cfg["clientId"],redirect_uri=cfg["redirectUri"],resource=a.AUD,
                    response_type="code",state="test",scope="video:read",code_challenge_method="S256",
                    code_challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="))
        for extra in (dict(redirect_uri=a.REDIR),dict(scope="video:read memory:write"),dict(client_id=a.CLIENT)):
            self.assertEqual(c.get("/authorize",params=params|extra).status_code,400)
        def grant():
            response=c.get("/authorize",params=params)
            self.assertIn("Gemini CLI",response.text)
            with patch.object(a,"PasswordHasher") as hasher,patch.dict(os.environ,VISION_HASH="temporary"):
                hasher.return_value.verify.return_value=True
                r=c.post("/consent",data=dict(user="test-owner",password="test",csrf=response.cookies["__Host-vision"]),
                         headers={"Origin":a.ISS})
            self.assertEqual(r.status_code,303)
            location=r.headers["location"]
            self.assertTrue(location.startswith(a.GEMINI_REDIRECT+"?"))
            return dict(client_id=a.GEMINI_CLIENT,redirect_uri=a.GEMINI_REDIRECT,resource=a.AUD,
                        grant_type="authorization_code",code_verifier=verifier,
                        code=parse_qs(urlsplit(location).query)["code"][0])
        self.assertEqual(c.post("/token",data=grant()|dict(client_id=a.CLIENT,redirect_uri=a.REDIR)).status_code,400)
        token=c.post("/token",data=grant()).json()
        refresh=dict(client_id=a.GEMINI_CLIENT,grant_type="refresh_token",refresh_token=token["refresh_token"])
        self.assertEqual(c.post("/token",data=refresh|dict(client_id=a.CLIENT)).status_code,400)
        renewed=c.post("/token",data=refresh).json()
        self.assertEqual(c.post("/token",data=refresh).status_code,400)
        headers={"Authorization":"Bearer "+renewed["access_token"],"Accept":"application/json, text/event-stream"}
        def rpc(method,**params):
            response=c.post("/mcp",headers=headers,json=dict(jsonrpc="2.0",id=1,method=method,params=params))
            return response.json()["result"]
        catalog={t["name"]:t["inputSchema"] for t in rpc("tools/list")["tools"]}
        self.assertEqual(set(catalog),self.server.GEMINI_TOOLS)
        self.assertIn("bv",catalog["analyze_bilibili"]["properties"])
        self.assertIn("end",catalog["read_bilibili_media"]["properties"])
        import httpx
        with patch.object(self.server,"fetch_worker",return_value=httpx.Response(429)) as worker:
            result=rpc("tools/call",name="read_bilibili_media",arguments=dict(bv="BV18sGgzFEz1",start=4,end=10))
            self.assertTrue(result["isError"])
            self.assertEqual(json.loads(result["content"][0]["text"])["retry_after_ms"],3000)
            job=worker.call_args.args[0]
            self.assertEqual((job["video"],job["seconds"]),("BV18sGgzFEz1",6))
            for args in [dict(video="BV18sGgzFEz1",bv="BV18sGgzFEz1"),dict(bv="bad"),
                         dict(bv="BV18sGgzFEz1",start=2,end=6,seconds=4)]:
                self.assertTrue(rpc("tools/call",name="read_bilibili_media",arguments=args)["isError"])
            worker.assert_awaited_once()
            self.assertEqual(job["fps"],2)
            for args,expected in [({},(4,480)),(dict(fps=24,width=1280),(24,1280)),(dict(fps=60,width=1920),(60,1920))]:
                rpc("tools/call",name="read_bilibili_media",arguments=dict(bv="BV18sGgzFEz1",media="mp4",**args))
                req=worker.call_args.args[0]
                self.assertEqual((req["fps"],req["width"]),expected)
            for args in [dict(media="mp4",fps=.5),dict(media="mp4",width=721),
                         dict(media="mp4",fps=61),dict(media="frames",width=1920),dict(media="av",fps=60)]:
                self.assertTrue(rpc("tools/call",name="read_bilibili_media",arguments=dict(bv="BV18sGgzFEz1",**args))["isError"])
            self.assertEqual(worker.await_count,4)
        for name in ("my_bilibili","bilibili_home","bilibili_interact","interaction_drafts","search_memory","gemini_bilibili","edit_memory","read_bilibili_media"):
            self.assertTrue(rpc("tools/call",name=name,arguments={})["isError"])
        self.assertEqual(c.post("/token",data=refresh|dict(client_id=a.CLIENT,refresh_token=renewed["refresh_token"])).status_code,400)
        with patch.dict(a.CLIENTS,{a.CLIENT:a.REDIR},clear=True):
            self.assertEqual(c.get("/authorize",params=params).status_code,400)
            self.assertEqual(c.post("/mcp",headers=headers,json={}).status_code,401)

    def test_expired_access_and_failed_refresh(self):
        import grants
        a,c=self.auth,self.client
        a.put("access","short",900,**a.CLAIMS)
        a.put("refresh","read-only",3600,**a.CLAIMS)
        body=dict(client_id=a.CLIENT,grant_type="refresh_token",resource=a.AUD,refresh_token="read-only")
        def invoke(access):
            headers={"Authorization":"Bearer "+access,"Accept":"application/json, text/event-stream"}
            return c.post("/mcp",headers=headers,json=dict(jsonrpc="2.0",id=1,method="tools/call",
                          params=dict(name="vision_help",arguments={})))
        with patch.object(grants,"clock",return_value=grants.clock()+901):
            self.assertEqual(invoke("short").status_code,401)
            self.assertEqual(c.post("/token",data=body|dict(scope="video:read memory:write")).status_code,400)
            renewed=c.post("/token",data=body).json()
            self.assertEqual(a.get("access",renewed["access_token"]),a.CLAIMS)
            self.assertFalse(invoke(renewed["access_token"]).json()["result"].get("isError"))
            self.assertEqual(c.post("/token",data=body).status_code,400)

    def test_chatgpt_refresh_and_consent(self):
        a,c=self.auth,self.client
        verifier=secrets.token_urlsafe(48)
        params=dict(client_id=a.CLIENT,redirect_uri=a.REDIR,resource=a.AUD,response_type="code",
                    state="test",scope="video:read memory:write",code_challenge_method="S256",
                    code_challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="))
        page=c.get("/authorize",params=params)
        self.assertIn("消耗硬币",page.text)
        with patch.object(a,"PasswordHasher"),patch.dict(os.environ,VISION_HASH="temporary"):
            result=c.post("/consent",data=dict(user="test-owner",password="test",csrf=page.cookies["__Host-vision"]),
                          headers={"Origin":a.ISS})
        data=dict(client_id=a.CLIENT,redirect_uri=a.REDIR,resource=a.AUD,grant_type="authorization_code",
                  code_verifier=verifier,code=parse_qs(urlsplit(result.headers["location"]).query)["code"][0])
        token=c.post("/token",data=data).json()
        def rotate(refresh):
            return c.post("/token",data=dict(client_id=a.CLIENT,grant_type="refresh_token",refresh_token=refresh)).json()
        self.assertEqual(a.get("access",token["access_token"]),a.SOCIAL)
        self.assertEqual(a.get("access",rotate(token["refresh_token"])["access_token"]),a.SOCIAL)
        a.put("refresh","legacy",300,**a.FULL)
        old=rotate("legacy")["access_token"]
        self.assertEqual(a.get("access",old),a.FULL)
        def interact(access,**args):
            headers={"Authorization":"Bearer "+access,"Accept":"application/json, text/event-stream"}
            return c.post("/mcp",headers=headers,json=dict(jsonrpc="2.0",id=1,method="tools/call",
                params=dict(name="bilibili_interact",arguments=dict(action="coin",bv="BV18sGgzFEz1",**args)))).json()["result"]
        import httpx
        with patch.object(self.server.httpx,"AsyncClient") as worker:
            worker.return_value.__aenter__.return_value.post.return_value=httpx.Response(200,json=dict(executed=True))
            self.assertTrue(interact(old)["isError"])
            self.assertTrue(interact(token["access_token"],account="owner")["isError"])
            worker.assert_not_called()
            result=interact(token["access_token"])
            self.assertFalse(result.get("isError"),result)
            job=worker.return_value.__aenter__.return_value.post.call_args.kwargs["json"]
            self.assertEqual((job["account"],job["kind"]),("assistant","execute"))

    def test_notebook_and_drafts(self):
        import httpx
        a,c=self.auth,self.client
        a.put("access","book-read",300,**a.CLAIMS)
        a.put("access","book-write",300,**a.SOCIAL)
        def rpc(method,token="book-write",**params):
            headers={"Authorization":"Bearer "+token,"Accept":"application/json, text/event-stream"}
            return c.post("/mcp",headers=headers,json=dict(jsonrpc="2.0",id=1,method=method,params=params)).json()["result"]
        def call(name,token="book-write",**args):
            return rpc("tools/call",token,name=name,arguments=args)
        def ok(name,token="book-write",**args):
            r=call(name,token,**args)
            self.assertFalse(r.get("isError"),r)
            return json.loads(r["content"][0]["text"])
        catalog={t["name"]:t for t in rpc("tools/list")["tools"]}
        self.assertNotIn("propose_interaction",catalog)
        self.assertTrue(catalog["search_memory"]["annotations"]["readOnlyHint"])
        self.assertIn("account",catalog["search_memory"]["inputSchema"]["properties"])
        with patch.object(self.server.httpx,"AsyncClient") as worker:
            post=worker.return_value.__aenter__.return_value.post
            bv="BV1GJ411x7h7"
            i="abc0123456789def"
            args=dict(account="assistant",action="add",kind="feedback",draft_id=i)
            self.assertTrue(call("propose_interaction",action="like",bv=bv,reason="ok")["isError"])
            self.assertTrue(call("interaction_drafts",account="owner")["isError"])
            self.assertTrue(call("edit_memory","book-read",**args)["isError"])
            self.assertTrue(call("edit_memory",**dict(args,account="owner"))["isError"])
            diary=ok("edit_memory",account="assistant",action="add",kind="diary",text="只想记下来")["note_id"]
            self.assertFalse(ok("search_memory","book-read",account="owner",keyword="只想记")["hits"])
            post.assert_not_called()
            post.return_value=httpx.Response(200,json=dict(drafts=[]))
            ok("interaction_drafts",limit=2,offset=4)
            job=post.call_args.kwargs["json"]
            self.assertEqual((job["kind"],job["limit"],job["offset"]),("list_drafts",2,4))
            ok("bilibili_interact",action="like",bv=bv,draft=True)
            self.assertEqual(post.call_args.kwargs["json"]["kind"],"draft")
            post.return_value=httpx.Response(200,json=dict(action="danmaku",bv=bv,page=2,time_seconds=12,message="草稿原文"))
            note=ok("edit_memory",**args)["note_id"]
            self.assertEqual(post.call_args.kwargs["json"]["kind"],"draft_snapshot")
            def edit(action,**kw):return ok("edit_memory",account="assistant",action=action,note_id=note,**kw)
            edit("update",lesson="别抢台词",decision="仅练习")
            edit("link",related_id=diary)
            item=ok("search_memory","book-read",account="assistant",draft_id=i,note_id=note)["hits"][0]
            self.assertEqual((item["original"],item["page"],item["start"],item["related_ids"]),("草稿原文",2,12,[diary]))
            self.assertEqual(post.await_count,3)
            ok("edit_memory",account="assistant",action="forget",video=bv,page=2)
            ok("edit_memory",account="assistant",action="delete",note_id=diary)

    def test_emote_permissions(self):
        import httpx
        a,c=self.auth,self.client
        a.put("access","emote-read",300,**a.CLAIMS)
        a.put("access","emote-write",300,**a.FULL)
        def call(access,**args):
            headers={"Authorization":"Bearer "+access,"Accept":"application/json, text/event-stream"}
            return c.post("/mcp",headers=headers,json=dict(jsonrpc="2.0",id=1,method="tools/call",
                params=dict(name="bilibili_emotes",arguments=args))).json()["result"]
        with patch.object(self.server.httpx,"AsyncClient") as worker:
            post=worker.return_value.__aenter__.return_value.post
            post.return_value=httpx.Response(200,json=dict(items=[]))
            self.assertTrue(call("emote-read",action="add",ids=[12])["isError"])
            self.assertTrue(call("emote-write",account="owner",action="remove",ids=[12])["isError"])
            self.assertTrue(call("emote-write",action="sync")["isError"])
            self.assertTrue(call("emote-write",action="add",ids=[12]*17)["isError"])
            post.assert_not_called()
            self.assertFalse(call("emote-read",keyword="妙啊").get("isError"))
            self.assertEqual(post.call_args.kwargs["json"]["account"],"assistant")
            self.assertFalse(call("emote-write",action="add",ids=[12]).get("isError"))
            self.assertEqual(post.call_args.kwargs["json"]["action"],"add")

    def test_disconnect_before_delivery(self):
        import asyncio,history_sync
        a=self.auth
        a.put("access","disconnect",300,**a.SOCIAL)
        async def fake(scope,receive,send):
            scope.update(sync_eligible=True,history_delivery={"kind":"audio"})
            await send(dict(type="http.response.start",status=200,headers=[]))
            await send(dict(type="http.response.body",body=b'{"result":{"isError":false}}'))
        async def send(message):
            if message["type"]=="http.response.body":raise BrokenPipeError()
        scope=dict(type="http",method="POST",path="/mcp",query_string=b"",headers=[
            (b"host",a.HOST.encode()),(b"authorization",b"Bearer disconnect"),(b"content-length",b"2")])
        with patch.object(history_sync,"delivered") as delivered:
            with self.assertRaises(BrokenPipeError):
                asyncio.run(self.server.Guard(fake)(scope,None,send))
            delivered.assert_not_called()

    def test_foreground_history_delivery(self):
        import httpx,history_sync,profiles
        a,c=self.auth,self.client
        a.put("access","history",300,**a.SOCIAL)
        a.put("access","readonly",300,**a.CLAIMS)
        bv="BV18sGgzFEz1"
        def invoke(access,account,**options):
            headers={"Authorization":"Bearer "+access,"Accept":"application/json, text/event-stream"}
            payload=dict(account=account,media="audio",bvid=bv,page=1,title="test",duration=10,
                         range=[0,3],frames=[],audio_range=[0,3],wav="YWJj")
            with patch.object(self.server,"fetch_worker",return_value=httpx.Response(200,json=payload)):
                return c.post("/mcp",headers=headers,json=dict(jsonrpc="2.0",id=1,method="tools/call",
                         params=dict(name="read_bilibili_media",arguments=dict(account=account,video=bv,media="audio",**options)))).json()["result"]
        with patch.dict(os.environ,B2L_SYNC_HISTORY="1"),patch.object(history_sync,"delivered") as delivered:
            for args in (("history","owner"),("readonly","assistant")):
                self.assertFalse(invoke(*args).get("isError"))
            self.assertFalse(invoke("history","assistant",sync_bili=False).get("isError"))
            self.assertFalse(invoke("history","assistant",playback="review").get("isError"))
            delivered.assert_not_called()
            result=invoke("history","assistant")
            self.assertFalse(result.get("isError"),result)
            self.assertEqual(json.loads(result["content"][0]["text"])["history_sync"]["position"],3)
            delivered.assert_called_once()
            self.assertEqual(delivered.call_args.args[1]["end"],3)
            self.assertEqual(delivered.call_args.args[1]["kind"],"audio")

    def test_audio_and_frames(self):
        import media
        root=Path(self.tmp.name)
        cmd=[imageio_ffmpeg.get_ffmpeg_exe(),"-v","error","-f","lavfi","-i"]
        subprocess.run(cmd+["sine=frequency=440:duration=3","-c:a","aac","-f","mp4",str(root/"audio")],check=True)
        subprocess.run(cmd+["color=blue:size=320x240:duration=3","-c:v","libx264","-f","mp4",str(root/"video")],check=True)
        info=dict(title="sample",duration=3,formats=[dict(protocol="https",height=240,width=320,fps=25),
                                                    dict(protocol="https",vcodec="none")])
        job=dict(video="BV1GJ411x7h7",mode="media",start=.5,end=7200,seconds=2,frames=16,
                 width=320,layout="single",fps=10,subtitles="none",community="none")
        def process(mode):
            with patch.object(media,"cache_dir",return_value=root),patch.object(media,"cached_json",return_value=info):
                return media.process(job|dict(media=mode),root)
        av=process("av")
        with patch.object(media,"cache_dir",return_value=root),patch.object(media,"fetch",side_effect=AssertionError):
            warm=job|dict(media="av",cache_only=True)
            with self.assertRaisesRegex(media.Problem,"cache_miss"):media.process(warm,root)
            (root/"meta-v4.json").write_text(json.dumps(info))
            warmed=media.process(warm,root)
            self.assertEqual(warmed["frame_times"],av["frame_times"])
            self.assertEqual(warmed["stats"]["download_payload_bytes"],0)
            with self.assertRaisesRegex(media.Problem,"cache_miss"):
                media.process(warm|dict(video="https://b23.tv/abc"),root)
        self.assertEqual(av["range"],[.5,2.1])
        info["subtitles"]={"danmaku":[{"url":"https://comment.bilibili.com/123.xml"}]}
        (root/"danmaku").write_bytes(b'<i><d p="0.7">here</d><d p="2.1">later</d></i>')
        job.update(community="danmaku")
        self.assertEqual(process("av")["danmaku"]["sample"],[(.7,"here")])
        job.update(community="none")
        self.assertNotIn("danmaku",process("av"))
        self.assertEqual(av["next_start"],2.1)
        self.assertEqual(av["frame_times"],[round(.5+n/10,1) for n in range(16)])
        with wave.open(io.BytesIO(base64.b64decode(av["wav"]))) as wav:
            self.assertEqual((wav.getframerate(),wav.getnframes()),(24000,38400))
        self.assertNotIn("wav",process("frames"))
        job.update(full_audio=True,frames=2)
        capped=process("av")
        self.assertEqual(capped["audio_range"],[.5,2.5])
        self.assertEqual(capped["frame_times"],[1,2])
        self.assertNotIn("next_start",capped)
        self.assertEqual(process("frames")["next_start"],.7)
        job.update(full_audio=False,frames=16)
        for fps,edge,size in [(4,480,(320,240)),(24,256,(256,192)),(60,1920,(320,240))]:
            job.update(fps=fps,width=edge,frames=1)
            clip=process("mp4")
            raw=base64.b64decode(clip["mp4"])
            self.assertIn(b"ftyp",raw[:16])
            self.assertEqual((clip["width"],clip["height"]),size)
            self.assertEqual((clip["fps"],clip["source_fps"],clip["frame_count"]),(fps,25,2*fps))
            self.assertEqual("fps_note" in clip,fps>25)
            self.assertEqual(len(raw),clip["mp4_bytes"])
            result=subprocess.run([cmd[0],"-v","error","-xerror","-i","pipe:0","-map","0:v","-map","0:a",
                                  "-progress","pipe:1","-f","null","-"],input=raw,stdout=subprocess.PIPE,check=True)
            self.assertIn(f"frame={fps*2}".encode(),result.stdout.splitlines())
        with patch.object(media,"MP4_LIMIT",20000):
            with self.assertRaisesRegex(media.Problem,"clip_limit"):
                process("mp4")
        self.assertFalse(list(root.glob("gclip-*.mp4")))
        job.update(width=320,frames=16,fps=10)
        self.assertEqual(process("metadata")["source_fps"],25)
        info["subtitles"]={"zh":[{"data":json.dumps({"body":[{"from":1.22,"to":2,"content":"test"}]})}]}
        job.update(sampling="adaptive",subtitles="platform",fps=0,frames=3)
        adaptive=process("av")
        self.assertEqual(adaptive["audio_range"],[.5,2.5])
        self.assertEqual(len(adaptive["frame_times"]),3)
        self.assertTrue(any(1.22<=t<1.22+1/12 for t in adaptive["frame_times"]))
        self.assertEqual(adaptive["adaptive"]["caption_boundaries"],1)
        self.assertNotIn("subtitle",adaptive)
        job.update(start=2.4,seconds=1,fps=2,sampling="uniform")
        tail=process("av")
        self.assertTrue(tail["clamped_to_end"])
        self.assertEqual(tail["range"],[2.4,3])
        with wave.open(io.BytesIO(base64.b64decode(tail["wav"]))) as wav:
            self.assertAlmostEqual(tail["audio_range"][1],2.4+wav.getnframes()/24000,places=5)
        self.assertTrue(2.95<tail["audio_range"][1]<=3)
        self.assertNotIn("next_start",adaptive)
        with patch.object(media,"_gemini_clip",side_effect=AssertionError):
            (root/"video").unlink()
            self.assertEqual(process("audio")["frames"],[])
