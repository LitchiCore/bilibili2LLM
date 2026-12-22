"""Run independently under a temporary state directory, never on production grants."""
import unittest,tempfile,os
from unittest.mock import patch

class Isolated(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import sys
        if 'auth' in sys.modules or 'library' in sys.modules:raise unittest.SkipTest("run test_library separately")
        cls.tmp=tempfile.TemporaryDirectory()
        cls.env=patch.dict(os.environ,STATE_DIRECTORY=cls.tmp.name,
                           B2L_HOST="media.example.test",B2L_OWNER="test-owner")
        cls.env.start()
        global auth,lib,indexer
        import auth,library as lib,indexer
    @classmethod
    def tearDownClass(cls):
        lib.db.close();auth.DB.close()
        cls.env.stop()
        cls.tmp.cleanup()

    def setUp(self):
        self.t={"bv":"BV1nP1tzVEih"}

    def test_separate_progress(self):
        import profiles
        d=dict(bvid=self.t["bv"],page=3,title="demo",duration=18,range=[2,6],audio_range=[2,6],frames=[],media="audio")
        v=lib.key(d["bvid"],3)
        lib.record(d,dict(mode="media"),resume=False)
        token=profiles.active.set("assistant")
        try:
            self.assertEqual(lib.progress(v)["items"],[])
            lib.record(d,dict(mode="media"),resume=False)
            with lib.db:lib.set_progress(v,3,"manual","idea")
            self.assertEqual(lib.progress(v)["items"][0]["position"],3)
            lib.edit(v,"forget",0,"",0,0)
            self.assertFalse(lib.progress(v)["items"])
        finally:profiles.active.reset(token)
        self.assertEqual(lib.progress(v)["items"][0]["position"],6)
        lib.edit(v,"forget",0,"",0,0)

    def test_review_preserves_bookmark_and_chat_cursor(self):
        d=dict(bvid=self.t["bv"],page=4,title="demo",duration=250,range=[180,200],frames=[[199,""]],audio_range=[180,200])
        v=lib.key(d["bvid"],4)
        lib.record(d,dict(mode="adaptive"),scope="h_test")
        for start,intent in [(150,"auto"),(220,"review")]:
            detail=dict(bvid=d["bvid"],page=4,title="demo",duration=250,range=[start,start+1],frames=[[start,""]])
            lib.record(detail|dict(media="frames"),dict(mode="media",playback=intent),resume=False)
            lib.record(detail,dict(mode="adaptive",playback=intent),scope="h_test")
            self.assertEqual(lib.progress(v)["items"][0]["position"],200)
            self.assertEqual(lib.db.execute("SELECT pos FROM chat_resume WHERE scope='h_test' AND v=?",(v,)).fetchone()[0],200)
        lib.record(d|dict(range=[0,5],frames=[[2,""]],audio_range=[0,5]),dict(mode="adaptive",playback="rewatch"),scope="h_test")
        self.assertEqual(lib.progress(v)["items"][0]["position"],5)
        lib.edit(v,"forget",0,"",0,0)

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
