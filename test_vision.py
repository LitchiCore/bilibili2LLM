"""Functional cache tests. Set VISION_GPU_TEST=1 on the GPU host for the Bilibili GPU test."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import media
import observation

class VisionTest(unittest.TestCase):
    def test_dash_redundancy(self):
        main="https://a.bilivideo.com/a"
        alt="https://b.bilivideo.com/a"
        audio="https://c.bilivideo.cn:8082/audio"
        info={"dash":{"video":[dict(baseUrl=main,backupUrl=[main,"https://evil.example/a",alt])],
                      "audio":[dict(base_url=audio,backup_url=[alt])]}}
        mapping=media.dash_backups(info)
        self.assertEqual(mapping[audio],[alt])
        choices=[dict(url=main,backups=mapping[main]),dict(url=alt),dict(url=audio,filesize=11)]
        self.assertEqual(list(media.media_candidates(choices,10)),[(main,False),(alt,True)])
        denied=["https://127.0.0.1/a","file:///tmp/media","https://a.bilivideo.com:22/a",
                "https://a.bilivideo.com.evil.com/","https://user@a.bilivideo.com/a"]
        self.assertFalse(list(media.media_candidates([dict(url=u) for u in denied],10)))
        self.assertEqual(len(list(media.media_candidates([dict(url=main+str(i)) for i in range(8)],10))),4)
        long_choices=[dict(url="https://a.bilivideo.com/720",tbr=1000),dict(url="https://a.bilivideo.com/480",tbr=300)]
        self.assertEqual(list(media.media_candidates(long_choices,180_000_000,duration=3600)),[("https://a.bilivideo.com/480",False)])

    def test_distinct_hosts_before_repeats(self):
        a,b,c=["https://"+h+".bilivideo.com/" for h in "abc"]
        choices=[dict(url=a,backups=[a+"2",b]),dict(url=a+"3",backups=[c])]
        self.assertEqual(list(media.media_candidates(choices,20)),
                         [(a,False),(b,True),(c,True),(a+"2",True)])

    def test_slow_stream_and_deadline(self):
        with tempfile.TemporaryDirectory() as tmp,patch("media.httpx.stream") as stream:
            dest=Path(tmp)/"audio.part"
            response=stream.return_value.__enter__.return_value
            response.headers={}
            response.iter_bytes.return_value=[b"x"*1024]
            for now,deadline in [(4,18),(2,1)]:
                with patch("media.time.monotonic",side_effect=[0,now]),self.assertRaises(media.httpx.ReadTimeout):
                    media.fetch("https://a.bilivideo.com/a",dest,5000,deadline=deadline)
            with patch("media.time.monotonic",side_effect=[0,.1]):
                media.fetch("https://a.bilivideo.com/a",dest,5000,deadline=18)
            self.assertEqual(dest.stat().st_size,1024)

    def test_auto_audience(self):
        xml=b'<i><d p="1.0,1,25,16777215,0,0,0,101">first</d><d p="5.0,1,25,16777215,0,0,0,102">second</d><d p="25.0,1,25,16777215,0,0,0,103">spoiler</d></i>'
        def fake_fetch(url,dest,limit,**kw):
            if "comment.bilibili.com" in url: dest.write_bytes(xml)
            elif "web-interface/view" in url: dest.write_bytes(b'{"code":0,"data":{"aid":123}}')
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            with patch.object(observation,"comment_page",return_value={"rows":[{"text":"hot1","likes":10,"root":"1","pictures":[]}],"total":1}):
                out=dict(bvid="BV1GJ411x7h7",range=[0,10])
                observation.audience(dict(mode="adaptive",community="auto",start=0,end=0),out,folder,fake_fetch,set(),"999")
                self.assertEqual(out["danmaku"]["returned"],2)
                self.assertEqual(len(out["comments"]["sample"]),1)
            out_info=dict(bvid="BV1GJ411x7h7",range=[0,10])
            observation.audience(dict(mode="info",community="auto",start=0,end=0),out_info,folder,fake_fetch,set(),"999")
            self.assertNotIn("danmaku",out_info)
            out_partial=dict(bvid="BV1GJ411x7h7",range=[1,8])
            observation.audience(dict(mode="sample",community="auto",start=1,end=8),out_partial,folder,fake_fetch,set(),"999")
            self.assertIn("danmaku",out_partial)
            self.assertNotIn("comments",out_partial)
            out_err=dict(bvid="BV1GJ411x7h7",range=[0,10])
            with tempfile.TemporaryDirectory() as empty_tmp:
                observation.audience(dict(mode="adaptive",community="auto",start=0,end=0),out_err,Path(empty_tmp),lambda *a,**k: (_ for _ in ()).throw(RuntimeError("net")),set(),"999")
            self.assertNotIn("danmaku",out_err)
            self.assertNotIn("comments",out_err)

    def test_search_window(self):
        def load(number):
            return dict(total=43,total_pages=3,results=list(range(1,44))[(number-1)*20:number*20])
        def get(**kw):return media.search_window(kw,load)
        self.assertEqual(get(limit=3,page=2)["results"],[4,5,6])
        for limit in (1,3,7,10,16,20):
            offset=0
            ids=[]
            while offset is not None:
                page=get(limit=limit,offset=offset)
                ids+=page["results"]
                offset=page["next_offset"]
            self.assertEqual(ids,list(range(1,44)))
        self.assertEqual(get(offset=19,limit=4)["results"],[20,21,22,23])
        self.assertEqual(get(offset=3,limit=7)["results"],list(range(4,11)))
        self.assertIsNone(get(offset=40,limit=5)["next_offset"])
        self.assertIn("error",media.search_window(dict(offset=19,limit=3),
                      lambda n:load(n) if n==1 else dict(error="blocked")))
        with self.assertRaises(ValueError):get(offset=400)

    def test_search_helpers(self):
        mixin=media.wbi_mixin("https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png",
                              "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png")
        self.assertEqual(len(mixin),32)
        qs=media.wbi_sign(dict(search_type="video",keyword="原神 音乐!()*",page=1),mixin,wts=1700000000)
        self.assertIn("keyword=%E5%8E%9F%E7%A5%9E%20%E9%9F%B3%E4%B9%90",qs)
        self.assertNotIn("+",qs)
        self.assertRegex(qs,r"&w_rid=[0-9a-f]{32}$")
        self.assertEqual(media.clean_search_text('<em class="keyword">原神</em> &amp; 音乐'),"原神 & 音乐")
        parsed=media.parse_search_results({
            "code":0,
            "data":{
                "numResults":120,"numPages":6,
                "result":[
                    {"type":"live","bvid":"BV1GJ411x7h7","title":"ignore"},
                    {"type":"video","bvid":"bad","title":"ignore"},
                    {"type":"video","bvid":"BV1GJ411x7h7","title":"<em>Demo</em> &amp; Song","author":"UP",
                     "duration":"3:32","pubdate":1700000000,"play":100,"danmaku":2,"like":5,"favorites":3,
                     "typename":"音乐","tag":"OST,BGM","description":"desc text","pic":"//i1.hdslb.com/bfs/archive/abc.jpg"}
                ]
            }
        },dict(keyword="demo",page=1,limit=8))
        self.assertEqual(parsed["returned"],1)
        self.assertEqual(parsed["next_page"],2)
        self.assertEqual(parsed["results"][0]["title"],"Demo & Song")
        self.assertEqual(parsed["results"][0]["tags"],["OST","BGM"])
        self.assertEqual(parsed["results"][0]["cover_url"],"https://i1.hdslb.com/bfs/archive/abc.jpg")
        items=[{"bvid":"BV1GJ411x7h7","title":"One","cover_url":"https://i1.hdslb.com/bfs/archive/1.jpg"},
               {"bvid":"BV1nP1tzVEih","title":"Two","cover_url":None},
               {"bvid":"BV1aAyFzjEjT","title":"Three","cover_url":"https://i1.hdslb.com/bfs/archive/3.jpg"}]
        with tempfile.TemporaryDirectory() as tmp,patch.object(media,"picture_jpeg",side_effect=[(b"jpg1",None),ValueError("bad")]):
            imgs,meta=media.attach_covers(items,2,0,Path(tmp),None,set())
            self.assertEqual(len(imgs),1)
            self.assertEqual(imgs[0][:3],[1,"BV1GJ411x7h7","One"])
            self.assertEqual(meta,dict(covers_returned=1,covers_failed=[[2,"BV1nP1tzVEih"]],next_cover_offset=2))
            imgs2,meta2=media.attach_covers(items,2,2,Path(tmp),None,set())
            self.assertEqual((len(imgs2),meta2["next_cover_offset"]),(0,None))
        blocked=media.parse_search_results({"code":0,"data":{"v_voucher":"v1"}},dict(keyword="demo"))
        self.assertIn("error",blocked)
        self.assertEqual(blocked["results"],[])
        self.assertEqual(media._iso_utc(1700000000),"2023-11-14T22:13:20+00:00")
        self.assertIsNone(media._iso_utc(-1))
        rows=[{"title":"猫和老鼠 配音","uploader":"UP1","category":"搞笑","description":"经典"},{"title":"其他","uploader":"UP2"}]
        self.assertEqual(len(media._filter_kw(rows,"配音")),1)

    def test_comment_pages(self):
        def fake(aid,sort,page,folder,fetch,hits):
            return {"rows":list(range(20*(page-1),20*page)),"total":60}
        with patch.object(observation,"comment_page",fake):
            batch=observation.comments(dict(comment_offset=18,comment_limit=7),1,None,None,set())
            self.assertEqual(batch["sample"],list(range(18,25)))
            self.assertEqual(batch["next_offset"],25)

    def test_comment_nicknames(self):
        import json, perception
        payload=json.dumps({
            "code":0,
            "data":{
                "upper":{"mid":999},
                "page":{"count":2},
                "replies":[
                    {"rpid":1,"parent":0,"mid":999,"like":10,"rcount":1,"ctime":1700000000,"member":{"uname":"UP主本人"},"content":{"message":"顶楼","pictures":[]}},
                    {"rpid":2,"parent":1,"mid":100,"like":3,"rcount":0,"ctime":1700000001,"member":{"uname":"路人甲"},"content":{"message":"围观","pictures":[]}},
                ]
            }
        }).encode()
        def fake_fetch(url,dest,limit,**kw): dest.write_bytes(payload)
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            page=observation.comment_page(123,2,1,folder,fake_fetch,set())
            self.assertEqual(page["rows"][0]["author"],"UP主本人")
            self.assertTrue(page["rows"][0]["is_up"])
            self.assertEqual(page["rows"][1]["author"],"路人甲")
            self.assertNotIn("is_up",page["rows"][1])
            out={}
            perception.replies(dict(root="1",reply_page=1),out,folder,fake_fetch,set(),123)
            self.assertEqual(out["replies"]["sample"][0]["author"],"UP主本人")
            self.assertTrue(out["replies"]["sample"][0]["is_up"])
            self.assertEqual(out["replies"]["sample"][1]["author"],"路人甲")
    def test_picture_hosts(self):
        self.assertEqual(observation.picture_url("http://i0.hdslb.com/bfs/new_dyn/abc.jpg"),
                         "https://i0.hdslb.com/bfs/new_dyn/abc.jpg")
        self.assertEqual(observation.picture_url("//i1.hdslb.com/bfs/archive/sub/abc.png"),
                         "https://i1.hdslb.com/bfs/archive/sub/abc.png")
        for u in ("https://i0.hdslb.com@localhost/bfs/new_dyn/x.jpg","file:///etc/passwd",
                  "https://i0.hdslb.com/bfs/new_dyn/../x.jpg","https://evil.com/bfs/new_dyn/x.jpg"):
            with self.assertRaises(ValueError): observation.picture_url(u)
    def test_pictures(self):
        out={"comments":{"offset":20,"sample":[{"pictures":["a","b"]},{"pictures":["c"]}]}}
        with patch.object(observation,"picture_jpeg",return_value=(b"test",None)):
            observation.attach_pictures(dict(image_offset=1,comment_images=2),out,None,None,set())
        self.assertEqual([row[:2] for row in out["comment_pictures"]],[[21,2],[22,1]])
        self.assertNotIn("pictures",out["comments"]["sample"][0])
    def test_gif(self):
        import io
        from PIL import Image
        frames=[Image.new("RGB",(30,30),c) for c in ("red","blue","green")]
        buf=io.BytesIO()
        frames[0].save(buf,format="GIF",save_all=True,append_images=frames[1:],duration=[100,300,200])
        with Image.open(buf) as im:
            sheet,meta=observation.animation_sheet(im)
        self.assertEqual(meta["timestamps_ms"],[0,100,400])
        self.assertEqual(meta["duration_ms"],600)
        self.assertEqual(sheet.getpixel((612,172)),(0,0,255))
    def test_spread(self):
        self.assertEqual(sorted(observation.spread_order(list(range(91)))),list(range(91)))
        crowded=[(1,str(i)) for i in range(500)]+[(20,"a"),(60,"b"),(95,"c")]
        ordered=observation.spread_order(crowded)
        self.assertEqual(sorted(ordered),sorted(crowded))
        self.assertEqual({t for t,_ in ordered[:7]},{1,20,60,95})

    def test_activity_peaks(self):
        def preview(*args):return bytes(2304*120)
        times,stats=observation.adaptive(None,None,preview,0,10,8,activity=[5,5.1,5.2,5.3])
        self.assertEqual(len(set(times)),8)
        self.assertTrue(all(0<=x<10 for x in times))
        self.assertGreater(stats["extra_peak_frames"],0)
        self.assertEqual(stats["danmaku_bursts"],1)
        self.assertGreaterEqual(len([t for t in times if 5<=t<5.5]),2)
        self.assertEqual(times,sorted(times))

    def test_page(self):
        rows=[(i,i+1,"speech") for i in range(8)]
        text,nxt=media.subtitle_page(rows,0,8,100)
        self.assertEqual(nxt,2)
        self.assertEqual(list(media.srt_rows(text)),rows[:2])
        text,_=media.subtitle_page(rows,nxt,8,100)
        self.assertEqual(list(media.srt_rows(text)),rows[2:4])
    def test_ttl(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            d=root/("a"*64)
            d.mkdir()
            observation.save(d/"audio",b"old")
            os.utime(d,(0,0))
            observation.prune(root)
            self.assertFalse(d.exists())
    def test_changed_session(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict("os.environ",{"CACHE_DIRECTORY":tmp}):
            session=Path(tmp)/"session"
            first=observation.cache_dir("BV1nP1tzVEih",1,session,tmp)
            session.touch()
            self.assertNotEqual(first,observation.cache_dir("BV1nP1tzVEih",1,session,tmp))
    def test_ssrf(self):
        for url in ("http://example.org","https://[::1]/","https://127.0.0.1/"):
            with self.assertRaises(ValueError): media.canonical(url)

    @unittest.skipUnless(os.getenv("VISION_GPU_TEST")=="1","server GPU integration only")
    def test_no_subtitles(self):
        # Use a real video with a known soundtrack and suppress only the platform tracks.
        orig=media.yt_dlp.YoutubeDL.extract_info
        def no_tracks(self,*a,**kw):
            info=orig(self,*a,**kw)
            info["subtitles"]={}
            return info
        job=dict(video="BV1nP1tzVEih",start=20,end=40,mode="info")
        with tempfile.TemporaryDirectory() as tmp,patch.dict("os.environ",{"CACHE_DIRECTORY":tmp}), \
                patch.object(media.yt_dlp.YoutubeDL,"extract_info",no_tracks), \
                patch.object(media.socket,"getaddrinfo",media.public_dns):
            o=media.process(job,Path(tmp))
            self.assertEqual(o["subtitle_source"],"local:whisper-large-v3")
            self.assertNotIn("ocr_error",o)
            # Whisper returns SRT directly. Only the OCR path requires subtitle_cues.
            self.assertTrue(o["subtitle"].strip())
            self.assertEqual(o["subtitle_device"],"cuda")
            self.assertGreater(o["stats"]["gpu_peak_mib"],0)
            rows=list(media.srt_rows(o["subtitle"]))
            self.assertTrue(rows and all(20<=a<b<=40 for a,b,_ in rows))
            self.assertIsNone(o["subtitle_next_start"])
            o2=media.process(dict(job,start=20,end=32),Path(tmp))
            self.assertIn("transcript",o2["stats"]["cache_hits"])
            self.assertEqual(o2["stats"]["download_payload_bytes"],0)
            print("Auto ASR",len(rows),"segments",o["stats"],"reuse",o2["stats"])

if __name__=="__main__": unittest.main()

