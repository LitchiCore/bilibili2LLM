"""Synthetic accounts only. No network or chat history needed."""
import json
import unittest
from unittest.mock import Mock, patch
import inbox


class InboxTest(unittest.TestCase):
    def setUp(self):
        self.data = {}
        self.get = Mock(side_effect=lambda key, **kw: self.data[key])

    def read(self, section, **opts):
        job = dict(section=section, account="assistant", kind="inbox", limit=1)
        return inbox.query(job | opts, 10, self.get)

    def test_explicit_opt_in(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(inbox.enabled("owner"))
            with patch.dict("os.environ", B2L_INBOX_ACCOUNTS="assistant"):
                self.assertTrue(inbox.enabled("assistant"))
                self.assertFalse(inbox.enabled("owner"))

    def test_summary(self):
        self.data.update(badges={"like": 2, "private": "hidden"}, dm_badges={"follow_unread": 4})
        x = self.read("summary")
        self.assertEqual(x["unread"]["like"], 2)
        self.assertNotIn("hidden", str(x))
        self.assertEqual([call.args[0] for call in self.get.call_args_list], ["badges", "dm_badges"])

    def test_sessions(self):
        def row(uid, system=0, kind=1):
            return dict(session_type=kind, talker_id=uid, system_msg_type=system, session_ts=1000000+uid,
                        last_msg={"content": "hidden"})
        self.data.update(sessions={"session_list": [row(77, 7), row(44, kind=2), row(23), row(22)]},
                         cards={"23": {"name": "test"}})
        result = self.read("sessions")
        self.assertEqual([x["peer_uid"] for x in result["items"]], ["23"])
        self.assertEqual(result["items"][0]["name"], "test")
        self.assertNotIn("hidden", str(result))
        self.read("sessions", cursor=result["next_cursor"])
        self.assertEqual(self.get.call_args_list[-2].kwargs["end_ts"], 1000023)

    def test_thread(self):
        def msg(a, b, seq, kind=1, receiver=1):
            return dict(sender_uid=a, receiver_id=b, receiver_type=receiver, msg_type=kind,
                        msg_seqno=seq, content=json.dumps({"content": "body", "url": "hidden"}))
        self.data["thread"] = dict(messages=[msg(22, 10, 9), msg(10, 22, 8, 2), msg(22, 10, 7, receiver=2),
                                             msg(11, 10, 6), msg(22, 11, 5)], has_more=1)
        result = self.read("thread", peer_uid="22", limit=5)
        self.assertEqual([m["direction"] for m in result["items"]], ["in", "out"])
        self.assertNotIn("hidden", str(result))
        self.read("thread", peer_uid="22", cursor=result["next_cursor"])
        self.assertEqual(self.get.call_args.kwargs["end_seqno"], 5)
        for kw in (dict(peer_uid="23"), dict(peer_uid="22", account="owner"), dict(peer_uid="10")):
            with self.assertRaises(inbox.InvalidQuery):
                self.read("thread", cursor=result["next_cursor"], **kw)

    def test_community(self):
        self.data.update(sessions=dict(session_list=[dict(system_msg_type=7, talker_id=42)]),
                         thread=dict(messages=[dict(sender_uid=42, receiver_id=10, receiver_type=1,
                                                    msg_type=10, content={"title":"notice","text":"hidden"})]))
        result = self.read("community")
        self.assertEqual(result["items"][0]["title"], "notice")
        self.assertNotIn("hidden", str(result))

    def test_notice_paging(self):
        self.data["like"] = dict(total=dict(items=[dict(id=i, like_time=i*2) for i in (23, 22)]))
        cursor = self.read("likes")["next_cursor"]
        self.read("likes", cursor=cursor)
        self.get.assert_called_with("like", id=23, like_time=46, type=1, platform="web")
        with self.assertRaises(inbox.InvalidQuery):
            self.read("replies", cursor=cursor)

    def test_feed(self):
        self.data["feed"] = dict(items=[dict(id_str=str(i)) for i in (22, 21)])
        cursor = self.read("all", kind="feed")["next_cursor"]
        self.read("all", kind="feed", cursor=cursor)
        self.assertEqual(self.get.call_args.kwargs["offset"], 22)
        with self.assertRaises(inbox.InvalidQuery):
            self.read("thread", kind="feed", peer_uid="22")
        with self.assertRaises(inbox.InvalidQuery):
            self.read("video", kind="feed", cursor=cursor)

    def test_followers(self):
        self.data["followers"] = dict(total=22, list=[dict(mid=i) for i in range(20)])
        cursor = self.read("followers", limit=17)["next_cursor"]
        page = self.read("followers", limit=10, cursor=cursor)
        self.assertEqual([x["uid"] for x in page["items"]], ["17", "18", "19"])
        self.read("followers", cursor=page["next_cursor"])
        self.assertEqual(self.get.call_args.kwargs["pn"], 2)
