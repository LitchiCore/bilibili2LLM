"""History transport and eligibility tests. Never contacts Bilibili."""
import os
import sqlite3
import unittest
from unittest.mock import Mock, patch
import httpx
import history_sync as sync
import profiles


class HistoryTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, B2L_SYNC_HISTORY="1"))
        token = profiles.active.set("assistant")
        self.addCleanup(profiles.active.reset, token)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("CREATE TABLE videos(v TEXT PRIMARY KEY,duration REAL);" + sync.SCHEMA)
        self.bv = "BV1GJ411x7h7"
        self.v = self.bv + ":2"
        self.db.execute("INSERT INTO videos VALUES(?,?)", (self.v,83.754))
        self.data = dict(account="assistant", bvid=self.bv, page=2, duration=83.754,
                         range=[75,83.754], audio_range=[75,79.25])
        self.item = sync.candidate(self.data, {"mode":"media"}, True, False)
        self.job = dict(account="assistant", bv=self.bv, page=2, target=79)
        self.client = Mock()
        self.client.post.return_value.json.return_value = dict(code=0)
        self.enterContext(patch("history_sync.time.sleep"))

    def publish(self, *history, **options):
        it = iter(history)
        def get(url):
            if "view?" in url:
                return dict(code=0,data=dict(aid=11,bvid=self.bv,pages=[{},dict(page=2,cid=12,duration=84)]))
            pos = next(it,None)
            return dict(code=0,data=dict(list=[dict(history=dict(bvid=self.bv,cid=12,page=2),progress=pos)]))
        return sync.publish(self.client,dict(bili_jct="test"),self.job|options,get)

    def test_permissions(self):
        for name in sync.TOOLS:
            for account,scope,flag,ok in [
                ("owner",True,True,False),("assistant",False,True,False),
                ("assistant",True,False,False),("assistant",True,None,True)]:
                self.assertEqual(bool(sync.eligible(name,account,dict(social_write=scope),flag)),ok)
        self.assertEqual(self.publish(account="owner")["state"],"failed")
        self.client.post.assert_not_called()

    def test_only_continuous_media(self):
        for mode in ("prefetch","info","metadata","index","ocr","audio","music","visual","audience"):
            self.assertIsNone(sync.candidate(self.data,dict(mode=mode),True,False))
        for delta in (dict(account="owner"),dict(audio_error="error"),dict(index_error="error")):
            self.assertIsNone(sync.candidate(self.data|delta,dict(mode="media"),True,False))
        self.assertIsNone(sync.candidate(self.data,dict(mode="media"),False,False))
        self.assertEqual(self.item["end"],79.25)

    def test_repeat_resume_and_complete(self):
        for pos in (79.25,79.25,78,80,80.1):
            sync.delivered(self.db,self.item|dict(end=pos))
        self.assertEqual(sync.status(self.db,self.v)["target"],80)
        sync.settle(self.db,self.v,79,"verified",79)
        self.assertEqual(sync.status(self.db,self.v)["state"],"queued")
        almost = self.data | dict(range=[80,83.75],audio_range=[80,83.75])
        sync.delivered(self.db,sync.candidate(almost,dict(mode="media"),True,False))
        self.assertEqual(sync.status(self.db,self.v)["target"],83)
        sync.delivered(self.db,sync.candidate(almost | dict(range=[80,83.754]),dict(mode="media"),True,False))
        sync.settle(self.db,self.v,-1,"verified",-1)
        sync.delivered(self.db,self.item)
        self.assertEqual(sync.status(self.db,self.v)["remote"],-1)
        self.assertEqual(sync.status(self.db,self.v)["state"],"verified")

    def test_mp4_needs_confirmation(self):
        sync.delivered(self.db,self.item|dict(kind="mp4",token="test"))
        self.assertEqual(sync.status(self.db,self.v)["state"],"local_only")
        with self.assertRaises(ValueError):sync.confirm_clip(self.db,self.v,83,"test")
        sync.confirm_clip(self.db,self.v,78,"test")
        with self.assertRaises(ValueError):sync.confirm_clip(self.db,self.v,78,"test")
        self.assertEqual(sync.status(self.db,self.v)["target"],78)

    def test_review_and_rewatch(self):
        self.assertIsNone(sync.candidate(self.data,dict(mode="media",playback="review"),True,False))
        for kind in ("audio","mp4"):
            sync.queue(self.db,self.v,83.754)
            sync.settle(self.db,self.v,-1,"verified",-1)
            sync.delivered(self.db,self.item|dict(start=0,end=8,kind=kind,token="once",rewatch=True))
            if kind=="mp4":
                self.assertEqual(sync.status(self.db,self.v)["target"],-1)
                sync.confirm_clip(self.db,self.v,8,"once")
            sync.queue(self.db,self.v,10)
            status=sync.status(self.db,self.v)
            self.assertEqual((status["state"],status["target"]),("rewatch_queued",10))
        self.assertEqual(self.publish(-1,-1,79,rewatch=True)["state"],"verified")
        self.client.post.assert_called_once()
        self.assertEqual(self.publish(80,rewatch=True)["state"],"ahead")
        self.client.post.assert_called_once()

    def test_history_report(self):
        self.assertEqual(self.publish(None,70,79),dict(state="verified",remote=79))
        self.client.post.assert_called_once()
        request = self.client.post.call_args
        self.assertTrue(request.args[0].endswith("/x/v2/history/report"))
        self.assertEqual(request.kwargs["data"],dict(aid=11,cid=12,progress=79,csrf="test"))

    def test_never_replay(self):
        self.assertEqual(self.publish(79)["state"],"verified")
        self.assertEqual(self.publish(80)["state"],"ahead")
        self.assertEqual(self.publish(-1)["state"],"ahead")
        self.assertEqual(self.publish(None,check_only=True)["state"],"unverified")
        self.client.post.assert_not_called()

    def test_timeout_and_failure_log(self):
        self.client.post.side_effect = httpx.ReadTimeout("unknown")
        self.assertEqual(self.publish(None,79)["state"],"verified")
        self.client.post.assert_called_once()
        sync.delivered(self.db,self.item)
        with self.assertLogs(sync.log):
            sync.settle(self.db,self.v,79,"unverified",error="post_unknown")
        sync.delivered(self.db,self.item)
        self.assertEqual(sync.status(self.db,self.v)["recent_failures"][0]["error"],"post_unknown")
        self.assertEqual(sync.status(self.db,self.v)["state"],"unverified")
