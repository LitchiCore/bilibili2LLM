import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import struct
import httpx
import dash
from contextlib import closing
import interactions as ix
import media
import profiles

class Accounts(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.enterContext(patch.object(profiles,"ROOT",Path(root.name)))
        self.client=Mock()
        self.job=dict(action="coin",bvid="BV18sGgzFEz1")
        self.creds=dict(mid=123,bili_jct="test")
        self.item=dict(bvid=self.job["bvid"],owner=dict(mid=234,name="test"),title="video",aid=1234)
        self.nav=dict(isLogin=True,mid=123,uname="assistant")
        def get(url,**kw):
            return httpx.Response(200,request=httpx.Request("GET",url),json=dict(code=0,data=self.nav if url.endswith("/nav") else self.item))
        self.client.get.side_effect=get

    def test_isolation(self):
        profiles.save_login("owner",1,"primary",None)
        with self.assertRaises(media.Problem) as e:
            media.process(dict(account="assistant"),profiles.ROOT)
        self.assertEqual(e.exception.data["error"],"login_required")
        with self.assertRaises(ValueError):profiles.save_login("assistant",1,"same","x",1)
        profiles.save_login("assistant",2,"second","x",1)
        self.assertEqual(profiles.credentials("owner")["SESSDATA"],"primary")
        with self.assertRaises(ValueError):profiles.save_login("owner",2,"same","x")
        with self.assertRaises(ValueError):profiles.path("../session")

    def profile(self,response,account="assistant"):
        profiles.save_login("assistant",123,"test-sess","test-csrf",1)
        if account=="owner":profiles.save_login("owner",1,"primary",None)
        def get(url):
            if url.endswith("/nav"):
                payload=dict(code=0,data=self.nav)
            else:
                self.assertEqual(url,f"https://api.bilibili.com/x/web-interface/card?mid={self.nav['mid']}")
                if isinstance(response,Exception):raise response
                payload=response
            return httpx.Response(200,request=httpx.Request("GET",url),json=payload)
        with patch.object(media.httpx,"Client") as client:
            client.return_value.__enter__.return_value.get.side_effect=get
            return media.process(dict(mode="my_bili",kind="profile",account=account),profiles.ROOT)

    def test_profile_bio_and_counts(self):
        sign="音乐 <3 🎵\n第二行 > 1"
        card=dict(mid="123",sign=sign,face="//i0.hdslb.com/bfs/face/abc.jpg",
                  level_info=dict(current_level=4),attention=17,birthday="private")
        self.nav["money"]=20
        out=self.profile(dict(code=0,data=dict(card=card,following=False,follower=0,archive_count=3,like_num=5)))
        self.assertEqual((out["uid"],out["nickname"],out["account"]),("123","assistant","assistant"))
        self.assertEqual((out["bio"],out["bio_status"]),(sign,"present"))
        self.assertEqual(out["avatar_url"],"https://i0.hdslb.com/bfs/face/abc.jpg")
        self.assertEqual(out["space_url"],"https://space.bilibili.com/123")
        self.assertEqual([out[k] for k in ("level","following","followers","video_count","likes_received")],[4,17,0,3,5])
        self.assertFalse({"birthday","money","bili_jct","SESSDATA","card"} & out.keys())

    def test_profile_empty_owner_bio(self):
        self.nav.update(mid=1,uname="owner")
        with patch.object(profiles,"owner_uid",return_value=1):
            out=self.profile(dict(code=0,data=dict(card=dict(mid=1,sign="",face="https://example.org/a.jpg"))),"owner")
        self.assertEqual((out["account"],out["bio"],out["bio_status"]),("owner","","empty"))
        self.assertIsNone(out["avatar_url"])

    def test_profile_unavailable_bio(self):
        for response in (httpx.ReadTimeout("private"),dict(code=-412),dict(code=0,data=dict(card=dict(mid=123)))):
            with self.subTest(response=response):
                out=self.profile(response)
                self.assertTrue(out["logged_in"])
                self.assertEqual((out["nickname"],out["bio"],out["bio_status"]),("assistant",None,"unavailable"))
                self.assertIn("warning",out)
                self.assertNotIn("private",str(out))

    def test_profile_account_mismatch(self):
        with self.assertRaises(media.Problem) as error:
            self.profile(dict(code=0,data=dict(card=dict(mid=1,sign="private"))))
        self.assertEqual(error.exception.data["error"],"account_mismatch")
        self.assertNotIn("private",str(error.exception.data))
        with patch.object(profiles,"owner_uid",return_value=1),self.assertRaises(media.Problem) as error:
            self.profile(dict(code=0,data=dict(card=dict(mid=123,sign="wrong"))),"owner")
        self.assertEqual(error.exception.data["error"],"account_mismatch")

    def enqueue(self):
        data=ix.build_action(self.client,self.job,123)
        return ix.enqueue(data,"reason",123)["id"]

    def test_durable(self):
        now=1700000000
        with patch("interactions.time.time",return_value=now):
            i=self.enqueue()
        for days in (1,31,365):
            with patch("interactions.time.time",return_value=now+days*86400):
                page=ix.list_drafts(123)
                self.assertEqual(page["pending_total"],1)
                self.assertEqual(page["drafts"][0]["created"],now)
                self.assertIsNone(page["expires_in_hours"])
                self.assertEqual(i,self.enqueue())
                self.assertEqual(ix.edit_draft(123,i,reason="changed")["reason"],"changed")
        self.client.post.assert_not_called()

    def test_single_use(self):
        with patch("interactions.time.time",return_value=1000000):
            i=self.enqueue()
        self.client.post.return_value=httpx.Response(200,json=dict(code=0),request=httpx.Request("POST","https://example.test"))
        r=ix.send_drafts(self.client,self.creds,123,[i,i])
        self.assertEqual([item["state"] for item in r["results"]],["sent","skipped"])
        self.client.post.assert_called_once()
        self.assertEqual(self.client.post.call_args.kwargs["data"]["multiply"],1)
        self.assertEqual(ix.list_drafts(123,True)["drafts"][0]["state"],"sent")

    def test_draft_pages_and_cleanup(self):
        ids=[ix.enqueue(dict(action="comment",message=str(n)),"",123)["id"] for n in range(37)]
        a=ix.list_drafts(123)
        b=ix.list_drafts(123,offset=a["next_offset"])
        self.assertEqual(a["pending_counts"],{"comment":37})
        self.assertEqual([r["id"] for r in a["drafts"]+b["drafts"]],ids[::-1])
        self.assertEqual((b["next_offset"],b["returned"]),(None,7))
        self.assertEqual(ix.list_drafts(321)["returned"],0)
        self.assertEqual(ix.discard_drafts(321,ids[:1])["discarded"],0)
        self.assertEqual(ix.discard_drafts(123,ids)["discarded"],10)
        with closing(ix.connect()) as db:
            db.execute("UPDATE requests SET state='expired' WHERE id=?",(ids[-1],))
        self.assertEqual(ix.list_drafts(123)["pending_total"],26)
        with patch("interactions.time.time",return_value=2**33):
            self.assertEqual(ix.list_drafts(123,True)["returned"],26)
            self.assertEqual(ix.list_drafts(123)["pending_total"],26)

    def test_draft_snapshot(self):
        data=dict(action="danmaku",bv=self.job["bvid"],page=2,time_seconds=2,message="original",cid=999)
        i=ix.enqueue(data,"",123)["id"]
        snapshot=ix.draft_snapshot(123,i)
        self.assertNotIn("cid",snapshot)
        with self.assertRaises(ValueError):ix.draft_snapshot(321,i)
        ix.edit_draft(123,i,message="new")
        self.assertEqual(snapshot["message"],"original")
        ix.discard_drafts(123,[i])
        with self.assertRaises(ValueError):ix.draft_snapshot(123,i)
        private=ix.enqueue(dict(action="dm_owner",message="secret"),"",123)["id"]
        with self.assertRaises(ValueError):ix.draft_snapshot(123,private)

    def test_removed_approval_fails_closed(self):
        profiles.save_login("assistant",123,"test-sess","test-csrf",1)
        with patch.object(media.httpx,"Client") as client:
            client.return_value.__enter__.return_value=self.client
            for args in ({"kind":"proposal"},{}):
                with self.assertRaises(media.Problem):
                    media.process(dict(mode="interaction",account="assistant",**self.job,**args),profiles.ROOT)
            self.assertEqual(ix.list_drafts(123)["pending_total"],0)
            self.client.post.assert_not_called()

    def test_timeout_never_replays(self):
        i=self.enqueue()
        self.client.post.side_effect=httpx.ReadTimeout("lost")
        rows=ix.send_drafts(self.client,self.creds,123,[i,i])["results"]
        self.assertEqual([r["state"] for r in rows],["unknown","skipped"])
        self.assertEqual(ix.list_drafts(123,True)["drafts"][0]["state"],"unknown")
        self.client.post.assert_called_once()

    def test_likes_and_private_favorites(self):
        self.assertTrue(all(ix.direct_allowed(a) for a in ("like","create_folder","favorite")))
        folder=ix.build_action(self.client,dict(action="create_folder",title="test",private=True),123)
        self.assertEqual(folder["privacy"],1)
        self.client.get.side_effect=[httpx.Response(200,json=dict(code=0,data=self.item)),
            httpx.Response(200,json=dict(code=0,data=dict(list=[dict(id=99,title="test")])))]
        data=ix.build_action(self.client,dict(self.job,action="favorite",folder_id="99"),123)
        self.assertEqual(ix.payload(data)[1]["add_media_ids"],"99")
        with patch.dict("os.environ",B2L_DIRECT_LIGHT_ACTIONS="0"):
            self.assertFalse(any(ix.direct_allowed(a) for a in ("like","create_folder","favorite")))
        self.client.post.assert_not_called()

    def test_post(self):
        for link in ("123456","https://www.bilibili.com/opus/123456","https://t.bilibili.com/123456?foo=1"):
            self.assertEqual(media.post_id(link),"123456")
        for link in ("https://t.bilibili.com@localhost/123456","https://t.bilibili.com.invalid/123456"):
            with self.assertRaises(media.Problem):media.post_id(link)
        self.assertEqual(media.failure(httpx.ReadTimeout("sensitive"))["error"],"timeout")

    def test_markdown(self):
        post="https://t.bilibili.com/123456"
        self.assertEqual(media.post_id(f"[{post}]({post})"),"123456")
        self.assertEqual(media.post_id(f"<{post}>"),"123456")
        with self.assertRaises(media.Problem):media.post_id(f"[{post}](https://localhost/123456)")
        self.assertEqual(media.canonical_info("[分享](https://www.bilibili.com/video/BV1GJ411x7h7?t=7305)"),("BV1GJ411x7h7",1,7305))

    def test_ambiguous_coin_counts_and_drafts_respect_policy(self):
        data=ix.build_action(self.client,self.job,123)
        ident=ix.enqueue(data,"later",123)["id"]
        self.client.post.side_effect=httpx.ReadTimeout("lost")
        with patch.dict("os.environ",B2L_DAILY_COIN_LIMIT="1"):
            first=ix.execute_direct(self.client,self.creds,data,"",123)
            self.assertEqual(first["error"],"write_ambiguous")
            batch=ix.send_drafts(self.client,self.creds,123,[ident])
            self.assertEqual(batch["results"][0]["error"],"coin_budget_exceeded")
            self.assertEqual(ix.list_drafts(123)["pending_total"],1)
        self.client.post.assert_called_once()
        dm=ix.enqueue(dict(action="dm_owner",receiver_uid=789,message="test"),"",123)["id"]
        out=ix.send_drafts(self.client,self.creds,123,[dm],resolve_owner=lambda:456)
        self.assertEqual(out["results"][0]["error"],"owner_mismatch")
        with patch.dict("os.environ",B2L_AUTO_DM_OWNER="0"):
            out=ix.send_drafts(self.client,self.creds,123,[dm],resolve_owner=lambda:789)
            self.assertEqual(out["results"][0]["error"],"disabled_action")
        self.client.post.assert_called_once()

    def test_index(self):
        b=struct.pack(">I4sI4sIIIIIHHIII",8,b"ftyp",44,b"sidx",0,1,1000,0,0,0,1,20,5000,0)
        self.assertEqual(dash.index(b,72)[1:],([0,5],[52,72]))
        for invalid in (b[:20],b[:-12]+struct.pack(">III",2**31,1,0)):
            with self.assertRaises(dash.RangeError):dash.index(invalid,72)
        with self.assertRaises(dash.RangeError):dash.index(b,71)
