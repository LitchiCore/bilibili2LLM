import unittest
from unittest.mock import patch
from media import canonical,canonical_info,clip_srt,public_dns
import gemini

class Tests(unittest.TestCase):
    def test_inputs(self):
        for v in ["file:///etc/passwd","https://127.0.0.1","https://b23.tv@localhost/x",
                  "https://www.bilibili.com.evil.org/video/BV1GJ411x7h7",
                  "https://user@www.bilibili.com/video/BV1GJ411x7h7",
                  "https://www.bilibili.com/video/BV1GJ411x7h7?p=0","https://[::1]/video/BV1GJ411x7h7",
                  "https://www.bilibili.com/list/watchlater?bvid=bad",
                  "https://user@bili2233.cn/WMv79vE",
                  "【标题】 https://evil.com/video/BV1GJ411x7h7"]:
            with self.subTest(v=v),self.assertRaises(ValueError): canonical(v)
        self.assertEqual(canonical("https://www.bilibili.com/video/BV1GJ411x7h7/?p=3&url=http://localhost"),("BV1GJ411x7h7",3))
        self.assertEqual(canonical_info("https://www.bilibili.com/list/watchlater?bvid=BV1GJ411x7h7&p=2&t=125.5"),("BV1GJ411x7h7",2,125.5))
        self.assertEqual(canonical_info("https://www.bilibili.com/list/ml12345?bvid=BV1GJ411x7h7"),("BV1GJ411x7h7",1,None))
        self.assertEqual(canonical_info("https://m.bilibili.com/s/video/BV1GJ411x7h7#t=42"),("BV1GJ411x7h7",1,42.0))
        self.assertIsNone(canonical_info("https://www.bilibili.com/video/BV1GJ411x7h7?t=-5")[2])
        self.assertEqual(canonical_info("https://www.bilibili.com/video/BV1GJ411x7h7?t=99999")[2],99999)
        self.assertIsNone(canonical_info("https://www.bilibili.com/video/BV1GJ411x7h7?t=864001")[2])
        long_share="https://www.bilibili.com/video/BV1GJ411x7h7/?spm_id_from=333.1007.tianma.1-1-1.click&vd_source="+"a"*120+"&buvid="+"B"*120+"&share_source=COPY&share_medium=android&share_plat=android&unique_k="+"c"*280+"&t=22.5"
        self.assertGreater(len(long_share),600)
        self.assertEqual(canonical_info(long_share),("BV1GJ411x7h7",1,22.5))
        self.assertEqual(canonical_info("【标题】https://www.bilibili.com/video/BV1GJ411x7h7/?p=2&t=15"),("BV1GJ411x7h7",2,15.0))
        class FakeRedirect:
            def __init__(self,loc): self.headers={"location":loc}
        with patch("media.httpx.get",return_value=FakeRedirect("https://www.bilibili.com/video/BV1aAyFzjEjT?p=1&unique_k=WMv79vE")) as g:
            share="【【AI十项全能】GPT 6.3Astra-哔哩哔哩】 https://bili2233.cn/WMv79vE"
            self.assertEqual(canonical_info(share),("BV1aAyFzjEjT",1,None))
            self.assertEqual(g.call_args[0][0],"https://bili2233.cn/WMv79vE")
        with patch("media.httpx.get",return_value=FakeRedirect("https://www.bilibili.com/video/BV1GJ411x7h7?p=3&t=8")):
            self.assertEqual(canonical_info("https://bili22.cn/abc123"),("BV1GJ411x7h7",3,8.0))
    def test_dns(self):
        answers=[(2,1,6,"",(ip,443)) for ip in ["127.0.0.1","10.0.0.1","169.254.169.254","::1","fe80::1","100.64.0.1","192.168.1.1","1.1.1.1"]]
        with patch("media.resolve",return_value=answers):
            self.assertEqual(public_dns("www.bilibili.com",443),answers[-1:])
            self.assertEqual(public_dns("bili2233.cn",443),answers[-1:])
            for host,port in [("localhost",443),("evil.com",443),("api.bilibili.com",22),("bili2233.cn.evil.com",443)]:
                with self.assertRaises(ValueError): public_dns(host,port)
    def test_subtitles(self):
        result=clip_srt("1\n00:00:00,001 --> 00:00:01,000\nhello\n\n2\n00:00:01,000 --> 00:00:02,000\nworld",1,2)
        self.assertIn("world",result)
        self.assertNotIn("hello",result)
    def test_no_spend(self):
        with patch.dict("os.environ",{},clear=True),self.assertRaises(PermissionError): gemini.describe({},None)
        with patch.dict("os.environ",{"GEMINI_PROXY":"http://127.0.0.1:17890"}):
            self.assertEqual(gemini.proxy_url(),"http://127.0.0.1:17890")
        for bad in ("http://10.0.0.1:7890","http://evil.com:7890","socks5://127.0.0.1:7890","http://127.0.0.1:22"):
            with patch.dict("os.environ",{"GEMINI_PROXY":bad}),self.assertRaises(ValueError): gemini.proxy_url()
        import sqlite3
        db=sqlite3.connect(":memory:")
        captured={}
        class FakeResp:
            def raise_for_status(self): pass
            def json(self): return {"candidates":[{"content":{"parts":[{"text":"纯音频测试通过"}]}}]}
        def fake_post(url,**kw):
            captured["parts"]=kw["json"]["contents"][0]["parts"]
            return FakeResp()
        try:
            with patch.dict("os.environ",{"GEMINI_API_KEY":"dummy-key","GEMINI_MODEL":"gemini-4-hydrogen","GEMINI_DAILY_CALLS":"5"}), \
                 patch.object(gemini.sqlite3,"connect",return_value=db), \
                 patch.object(gemini.httpx,"post",side_effect=fake_post):
                res=gemini.describe({"range":[10,30],"frames":[[10,"AAA"]]},b"mp3data",include_frames=False)
                self.assertEqual(res,"纯音频测试通过")
                mimes=[p.get("inlineData",{}).get("mimeType") for p in captured["parts"] if "inlineData" in p]
                self.assertEqual(mimes,["audio/mpeg"])
                self.assertIn("无画面",captured["parts"][0]["text"])
        finally:
            db.close()
if __name__=="__main__": unittest.main()

