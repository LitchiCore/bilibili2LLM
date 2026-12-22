"""Native share wire format and delivery safety, with no Bilibili network access."""
import json
import unittest
from unittest.mock import Mock, patch

import grpc
import card_im
import inbox
import interactions
import profiles
from video_card_pb2 import VideoReceipt, SendVideo, ClientInfo


class CardTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.data = dict(action="dm_owner", receiver_uid=999, bv="BV1GJ411x7h7",
                         aid=1234, title="test", uploader="author", author_id=234,
                         cover_url="https://i0.hdslb.com/bfs/archive/example.jpg", dm_format="card")
        self.creds = dict(mid=123, bili_jct="csrf")
        self.enterContext(patch.object(card_im, "session", return_value="example"))
        self.enterContext(patch.object(profiles, "credentials", return_value=self.creds))
        token = profiles.active.set("assistant")
        self.addCleanup(profiles.active.reset, token)
        self.channel = self.enterContext(patch.object(grpc, "secure_channel"))
        self.rpc = self.channel.return_value.__enter__.return_value.unary_unary.return_value
        self.rpc.return_value = VideoReceipt(msg_key=907)

    def test_native_roundtrip(self):
        state, detail = interactions.send_action(self.client, self.creds, self.data)
        self.assertEqual((state,detail["format"],detail["msg_keys"]), ("sent","card",["907"]))
        self.client.post.assert_not_called()
        self.rpc.assert_called_once()
        call = self.rpc.call_args
        req = SendVideo.FromString(call.args[0].SerializeToString())
        m = req.msg
        self.assertEqual((m.sender_uid,m.receiver_id,m.receiver_type,m.msg_type), (123,999,1,7))
        card = json.loads(m.content)
        self.assertEqual((card["source"],card["id"],card["author_id"]), (5,"1234","234"))
        info = ClientInfo.FromString(dict(call.kwargs["metadata"])["x-bili-device-bin"])
        self.assertEqual(info.app_id, 9)
        message = inbox.message(dict(sender_uid=123,receiver_id=999,receiver_type=1,
                                     msg_type=7,content=m.content), "999", "123")
        self.assertEqual((message["card_type"], message["bvid"], message["direction"]),
                         ("video", self.data["bv"], "in"))

    def test_missing_login_and_wrong_sender(self):
        with patch.object(card_im,"session",return_value=None):
            status,detail=interactions.send_action(self.client,self.creds,self.data)
            self.assertEqual((status,detail["platform_code"]), ("refused","card_unavailable"))
        with self.assertRaises(ValueError):
            card_im.send(999,self.data,"example")
        self.rpc.assert_not_called()
        self.client.post.assert_not_called()

    def test_ambiguous_does_not_fallback(self):
        self.rpc.return_value=VideoReceipt()
        with self.assertRaises(ValueError):
            interactions.send_action(self.client,self.creds,self.data|{"dm_format":"auto"})
        self.rpc.assert_called_once()
        self.client.post.assert_not_called()

    def test_link_and_part(self):
        self.client.post.return_value.json.return_value = {"code":0,"data":{"msg_key":8}}
        status,detail = interactions.send_action(self.client,self.creds,self.data|dict(
            dm_format="link", page=2,time_seconds=15,message="test"))
        self.assertEqual((status,detail["format"],detail["card_fallback"]),("sent","link",False))
        self.assertIn("?p=2&t=15",self.client.post.call_args.kwargs["data"]["msg[content]"])
        self.rpc.assert_not_called()
