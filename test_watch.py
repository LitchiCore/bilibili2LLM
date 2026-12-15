"""Run independently under a temporary state directory, never on production grants."""
import unittest,tempfile,os,secrets,uuid,time
from unittest.mock import patch
import httpx,asyncio
from starlette.applications import Starlette

class Isolated(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import sys
        if 'auth' in sys.modules or 'library' in sys.modules:raise unittest.SkipTest("run test_watch separately")
        cls.tmp=tempfile.TemporaryDirectory()
        cls.env=patch.dict(os.environ,STATE_DIRECTORY=cls.tmp.name,
                           B2L_HOST="media.example.test",B2L_OWNER="test-owner")
        cls.env.start()
        global watch,auth,lib,indexer
        import watch,auth,library as lib,indexer
    @classmethod
    def tearDownClass(cls):
        lib.db.close();auth.DB.close()
        cls.env.stop()
        cls.tmp.cleanup()

    def setUp(self):
        watch.reset()
        self.c=httpx.AsyncClient(transport=httpx.ASGITransport(app=Starlette(routes=watch.routes)),base_url="https://test")
        self.t=dict(bv="BV1nP1tzVEih",page=1,title="video",position=0,rate=1,paused=False,
                    event="join",stream=str(uuid.uuid4()),seq=1)
        code=secrets.token_urlsafe(16)
        auth.put("pair",code,1800,pair=True)
        self.assertEqual(self.send("tick",self.t),401)
        token=asyncio.run(self.c.post("/watch/pair",json={"code":code})).json()["token"]
        self.assertEqual(self.send("pair",dict(code=code)),403)
        self.assertIsNone(auth.get("access",token))
        self.c.headers["Authorization"]="Bearer "+token
        self.assertEqual(self.send("tick",self.t),204)
    def send(self,op,d):return asyncio.run(self.c.post("/watch/"+op,json=d)).status_code
    def test_privacy(self):
        self.assertEqual(self.send("tick",self.t|dict(cookie="x")),422)
        self.assertEqual(self.send("tick",self.t),409)
        self.assertEqual(self.send("tick",self.t|dict(seq=2,event="frame",jpeg="bad")),400)
        self.assertEqual(self.send("pause",{}),204)
        self.assertEqual(watch.current()["status"],"offline")
        self.assertEqual(self.send("disconnect",{}),204)
        self.assertEqual(self.send("tick",self.t),401)
    def test_tabs(self):
        t=self.t|dict(stream=str(uuid.uuid4()))
        self.assertEqual(self.send("tick",t),204)
        self.assertEqual(self.send("tick",self.t|dict(seq=2,event="progress")),409)
        self.assertEqual(self.send("tick",t|dict(seq=2,event="play",page=2)),204)
        self.assertEqual(watch.current()["event"],"switch")
    def test_seek_and_reconnect(self):
        for seq,event,pos in [(2,"play",.5),(3,"pause",.8),(4,"seeking",193),(5,"seeked",193)]:
            self.assertEqual(self.send("tick",self.t|dict(seq=seq,event=event,position=pos,paused=seq>2)),204)
        self.assertEqual(watch.last_interval(10)[2],.8)
        with patch("watch.time.time",return_value=time.time()+40):
            self.assertEqual(watch.current()["status"],"stale")
            self.assertTrue(watch.current()["can_replay"])
        with patch("watch.time.time",return_value=time.time()+300):
            cur=watch.current()
            self.assertEqual(cur["status"],"stale")
            self.assertTrue(cur["can_replay"])
            self.assertAlmostEqual(watch.last_interval(10)[2],.8)
        watch.reset()
        self.assertEqual(self.send("tick",self.t|dict(seq=6,event="progress")),204)
        self.assertEqual(watch.current()["status"],"live")
        import io
        from PIL import Image
        buf=io.BytesIO()
        Image.new("RGB",(20,20),"red").save(buf,"JPEG")
        import base64
        self.assertEqual(self.send("tick",self.t|dict(seq=7,event="frame",jpeg=base64.b64encode(buf.getvalue()).decode())),204)
        with patch("watch.time.time",return_value=time.time()+120):
            self.assertIsNotNone(watch.current()["shared_frame"])
        with patch("watch.time.time",return_value=time.time()+350):
            self.assertIsNone(watch.current()["shared_frame"])
    def test_pause_heartbeats_keep_played_segment(self):
        base=watch.trail[-1]["at"]
        for seq,t in enumerate(range(2,214,2),2):
            with patch("watch.time.time",return_value=base+t):
                e=self.t|dict(seq=seq,event="pause" if t==12 else "progress",position=min(t,12),paused=t>=12)
                self.assertEqual(self.send("tick",e),204)
                if t>=12:self.assertEqual(watch.last_interval(5)[1:],(7,12))
        with patch("watch.time.time",return_value=base+t+1799):
            self.assertTrue(watch.current()["can_replay"])
            self.assertEqual(watch.last_interval(30)[1:],(0,12))
        with patch("watch.time.time",return_value=base+t+1801):
            self.assertEqual(watch.current()["status"],"offline")
            with self.assertRaises(ValueError):watch.last_interval(5)

    def test_bunched_progress_then_pause(self):
        base=watch.trail[-1]["at"]
        for seq,(t,pos,event) in enumerate([(2,2,"progress"),(4,4,"progress"),
                (7.9,6,"progress"),(8,8,"progress"),(8.2,8.159,"pause")],2):
            with patch("watch.time.time",return_value=base+t):
                self.assertEqual(self.send("tick",self.t|dict(seq=seq,event=event,position=pos,paused=event=="pause")),204)
        self.assertAlmostEqual(watch.last_interval(5)[1],3.159)
        with patch("watch.time.time",return_value=base+9):
            self.assertEqual(self.send("tick",self.t|dict(seq=7,event="progress",position=100)),204)
            self.assertEqual(watch.last_interval(5)[2],8.159)

    def test_pause_then_new_part(self):
        base=watch.trail[-1]["at"]
        with patch("watch.time.time",return_value=base+2):
            self.assertEqual(self.send("tick",self.t|dict(seq=2,event="pause",paused=True,position=2)),204)
            self.assertEqual(watch.last_interval(5)[1:],(0,2))
        with patch("watch.time.time",return_value=base+190):
            self.assertEqual(self.send("tick",self.t|dict(seq=3,event="progress",page=2,position=0)),204)
            self.assertNotIn("last_segment",watch.state)
            with self.assertRaises(ValueError):watch.last_interval(5)

    def test_memory(self):
        d=dict(bvid=self.t["bv"],page=1,title="demo",duration=8,range=[0,8],frames=[],
               ocr=[dict(text="字幕test",t=2,last_seen=4,confidence=.8)],danmaku=dict(sample=[[1,"wow"],[1,"wow"]],ids=["1","2"]))
        v=lib.key(d["bvid"],1)
        for _ in range(2):lib.record(d,dict(mode="ocr"))
        self.assertEqual(len(lib.search(v,"ocr","幕TEST",0,0,5,0)["hits"]),1)
        self.assertEqual(lib.search(v,"density","",0,0,5,0)["hits"][0]["count"],2)
        j=indexer.start(d["bvid"],1,["subtitle"],0,0,2,None)
        with self.assertRaises(ValueError):lib.edit(v,"forget",0,"",0,0)
        indexer.update(j["id"],"cancelled",j["params"])
        lib.edit(v,"forget",0,"",0,0)
        self.assertEqual(lib.history(v,0),{})
        self.assertFalse(lib.search(v,"all","",0,0,5,0)["hits"])

    def test_media_coverage(self):
        import timeline
        bv="BV18sGgzFEz1"
        v=lib.key(bv,1)
        base=dict(bvid=bv,page=1,title="media",duration=200,frames=[])
        for a,b in [(140,148),(148,150),(140,148)]:
            page=dict(base,range=[a,b],media="av",audio_range=[a,b],
                      frames=[[i/2,"YQ=="] for i in range(2*a,2*b)])
            lib.record(page,dict(mode="media"),resume=False)
        lib.record(dict(base,range=[150,155],media="audio",audio_range=[150,154]),
                   dict(mode="media"),resume=False)
        lib.record(dict(base,range=[155,159],media="mp4"),dict(mode="media"),resume=False)
        lib.add(v,"subtitle","platform",139,142,"a")
        lib.add(v,"subtitle","platform",141,143,"b")
        lib.add(v,"subtitle","platform",145,146,"c")
        lib.db.execute("DELETE FROM entries WHERE kind='frame' AND v=?",(v,))
        d=timeline.coverage(v,140,160,30)
        self.assertEqual(d["known_frame_times"],20)
        self.assertEqual(d["bins"][0]["sample_times"],[140+i/2 for i in range(20)])
        self.assertEqual(d["audio_ranges"],[[140,154]])
        self.assertEqual(d["mp4_ranges"],[[155,159]])
        self.assertEqual(d["subtitle_ranges"],[[140,143],[145,146]])
        self.assertEqual(d["subtitle_seconds"],4)
        self.assertIsNone(lib.db.execute("SELECT 1 FROM chat_resume WHERE v=?",(v,)).fetchone())

    def test_timeline(self):
        import timeline
        bv="BV1nP1tzVEih"
        v=lib.key(bv,2)
        d=dict(bvid=bv,page=2,title="demo",duration=80,range=[0,8],frames=[[1,"YQ=="],[4,"Yg=="]],
            next_frame_start=5,metadata=dict(chapters=[dict(start=0,end=4,title="A")]),
            subtitle_cues=[dict(t=1,end=5,text="test",source="ocr")],danmaku=dict(sample=[[4,"wow"]]))
        lib.record(d,dict(mode="sample"),scope="h_a")
        self.assertEqual(timeline.position(None,1,None,"h_a"),(v,5))
        self.assertEqual(timeline.position(bv,1,None,"h_a"),(bv+":1",0))
        lib.record(dict(d,next_frame_start=7),dict(mode="sample"),scope="h_b")
        self.assertEqual(timeline.position(None,1,None,"h_b"),(v,7))
        with self.assertRaises(ValueError):timeline.position(None,1,None,None)
        with self.assertRaises(ValueError):timeline.position(None,1,None,"h_c")
        lib.add(v,"subtitle","platform",0,1,"expired")
        lib.add(v,"subtitle","platform",4,5,"new")
        out,imgs=timeline.aligned(v,0,8,4,2)
        a,b=out["timeline"]
        self.assertNotIn("danmaku",a)
        self.assertEqual(b["danmaku_count"],1)
        self.assertEqual([q["text"] for q in a["frames"][0]["subtitles"]],["test"])
        self.assertEqual([q["text"] for q in b["frames"][0]["subtitles"]],["test","new"])
        for i in range(6):lib.add(v,"subtitle","platform",i/10,i/10+.1,"short")
        out,_=timeline.aligned(v,0,8,8,0)
        self.assertEqual(out["timeline"][0]["frames"][1]["subtitles"][-1]["text"],"new")
        self.assertEqual([x[2] for x in imgs],[b"a",b"b"])
        d.pop("next_frame_start")
        lib.record(d,dict(mode="sample"),resume=False)
        self.assertEqual(timeline.position(bv,2,None,"h_a"),(v,5))
        lib.db.execute("DELETE FROM entries WHERE kind='frame' AND v=?",(v,))
        c=timeline.coverage(v,0,0,2)
        self.assertEqual((c["known_frame_times"],c["sampled_bins"],c["next_start"]),(2,2,48))
        self.assertEqual(c["bins"][1]["status"],"no_recorded_frame")
        self.assertEqual(c["bins"][0]["chapters"],["A"])
        lib.record(dict(d,range=[70,80],frames=[[75,"YQ=="]]),dict(mode="sample"),scope="h_a")
        self.assertEqual(timeline.position(bv,2,None,"h_a"),(v,None))
        self.assertEqual(timeline.position(bv,2,2,"h_a"),(v,2))
        lib.edit(v,"forget",0,"",0,0)
        self.assertEqual(timeline.position(bv,2,None,"h_a"),(v,0))
