import base64
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

import emotes
import emote_sheet
import observation
import perception
import profiles


def icon(key, pid=1, name="[妙啊]", **extra):
    return dict(id=key, package_id=pid, text=name, url=f"//i0.hdslb.com/bfs/emote/{key}.png",
                meta=dict(alias=name.strip("[]"), suggest=["赞", "GREAT"]), **extra)


class EmoteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(profiles, "ROOT", self.root))
        self.enterContext(patch.dict("os.environ", CACHE_DIRECTORY=tmp.name))
        profiles.save_login("assistant", 123, "fake", "token", 1)
        self.packs = [
            dict(id=1, text="小黄脸", type=1, flags=dict(added=True)),
            dict(id=7, text="VIP表情", type=2),
            dict(id=8, text="收费", type=3, flags=dict(added=True, no_access=True)),
            dict(id=9, text="未知", type=6),
        ]
        self.icons = {1:[icon(12), icon(17, name="[DogE]")],
                      7:[icon(18,7,"[开心]"), icon(19,7,"[隐藏]",flags=dict(no_access=True))],
                      8:[icon(20,8,"[围观]")], 9:[icon(21,9,"[疑惑]")]}
        self.requests, self.files, self.hits = [], [], set()

    def get(self, url):
        self.requests.append(url)
        if "/setting/panel?" in url:
            return dict(all_packages=self.packs,
                        user_panel_packages=[dict(p,emote=self.icons[p["id"]]) for p in self.packs[:2]])
        self.assertTrue(url.startswith(emotes.BASE+"package?business=reply&ids="))
        ids = list(map(int, url.split("ids=")[1].split(",")))
        return dict(packages=[dict(p,emote=self.icons[p["id"]]) for p in self.packs if p["id"] in ids])

    def fetch(self, url, path, limit, *, deadline):
        self.assertTrue(url.startswith("https://i0.hdslb.com/bfs/emote/"))
        self.files.append(url)
        Image.new("RGBA", (64,64), (200,80,50,210)).save(path, "PNG")

    def call(self, action="browse", **opts):
        return emotes.run(dict(action=action, **opts),123,self.get,self.root,self.fetch,self.hits)

    def test_search_alias_exact_and_paging(self):
        packs = self.call("packs",keyword="vip")
        self.assertEqual(packs["items"][0]["pack_id"],7)
        d = self.call("search",keyword="[妙啊][DogE][妙啊]",limit=1)
        self.assertEqual(d["next_offset"],1)
        self.assertEqual(d["items"][0]["id"],12)
        self.assertEqual(self.call(keyword="doge")["items"][0]["name"],"[DogE]")
        later = self.call(keyword="[妙啊][DogE]",offset=1)
        self.assertEqual(later["items"][0]["number"],2)
        self.assertIsNone(later["next_offset"])
        d = self.call("search",keyword="great",images=False)
        self.assertEqual(len(d["items"]),4)
        self.assertNotIn("emote_sheet",d)
        self.assertNotIn('"url"',json.dumps(d))
        self.assertIn("notice",d)
        self.assertEqual(self.call(keyword="' OR 1")["items"],[])

    def test_access_and_identity(self):
        self.assertEqual([x["access"] for x in self.call()["items"]],["free","owned","locked","unknown"])
        self.assertEqual(self.call(pack_id=8)["items"][0]["access"],"locked")
        self.assertEqual(self.call(pack_id=9)["items"][0]["access"],"unknown")
        self.assertEqual([x["id"] for x in self.call(keyword="赞",access="usable",images=False)["items"]],[12,17,18])
        self.assertEqual(emotes.access(dict(type=2,expire_time=1),True),"locked")
        self.assertNotEqual(emotes.path(1), emotes.path(123))

    def test_local_picks_persist_and_rollback(self):
        self.call("add",ids=[17,17],note="语境测试")
        self.call("add",ids=[17])
        with self.assertRaises(emotes.InvalidQuery):
            self.call("add",ids=[12,999])
        items = self.call("favorites",images=False)["items"]
        self.assertEqual([(i["id"],i["note"]) for i in items],[(17,"语境测试")])
        self.assertNotIn("note",self.call(ids=[17])["items"][0])
        self.call("remove",ids=[17])
        self.assertFalse(self.call("favorites")["items"])
        self.assertEqual(len(self.requests),1)

    def test_incremental_refresh(self):
        self.assertFalse(emotes.due())
        self.call()
        self.assertTrue(emotes.due())
        self.call("sync")
        self.assertFalse(emotes.due())
        self.assertEqual(len(self.requests),2)
        self.packs[2]["mtime"] = 999
        self.icons[8] = [icon(31,8,"[新增]")]
        with patch("emotes.time.time",return_value=2_500_000_000):
            self.call("sync")
            self.assertTrue(self.requests[-1].endswith("ids=8"))
            self.assertEqual([x["id"] for x in self.call(pack_id=8,images=False)["items"]],[31])
            self.assertEqual(self.call(ids=[20])["items"],[])

    def test_artwork_cache_and_host(self):
        d = self.call(pack_id=1)
        with Image.open(io.BytesIO(base64.b64decode(d["emote_sheet"]))) as sheet:
            self.assertEqual(sheet.format,"JPEG")
            self.assertGreater(sheet.width, sheet.height)
        self.call(pack_id=1)
        self.assertIn("emote_images",self.hits)
        self.assertEqual(len(self.files),2)
        for bad in ("http://127.0.0.1/bfs/emote/1.jpg", "https://i0.hdslb.com@x.test/bfs/emote/1.png", "file:///etc/passwd"):
            out, items = {}, [dict(number=1,name="x",url=bad)]
            emote_sheet.render(out,items,self.root,self.fetch,set())
            self.assertTrue(items[0]["image_failed"])
            self.assertNotIn("url",items[0])
        self.assertEqual(len(self.files),2)

    def test_comments_opt_in_and_references(self):
        c = dict(message="[妙啊][妙啊]",emote={"[妙啊]":icon(12),"[多余]":icon(13)})
        def batch():
            return dict(comments=dict(offset=20,sample=[dict(_emotes=emote_sheet.comment_tokens(c)) for n in range(2)]))
        out = batch()
        observation.attach_pictures({},out,self.root,self.fetch,self.hits)
        self.assertFalse(self.files)
        self.assertNotIn("_emotes",str(out))
        self.assertNotIn("emote_sheet",out)
        out = batch()
        observation.attach_pictures(dict(comment_emotes=True),out,self.root,self.fetch,self.hits)
        self.assertEqual(len(self.files),1)
        self.assertEqual(out["comments"]["emotes"]["items"][0]["refs"],[21,22])
        self.assertNotIn("hdslb",str(out["comments"]))

    def test_nested_paging(self):
        def nested(url, dest, *args, **kw):
            if "api.bilibili.com" not in url:
                return self.fetch(url,dest,*args,**kw)
            replies = [dict(parent=42, rpid=i, like=2, content=dict(message="[妙啊]", emote={"[妙啊]":icon(i)}))
                       for i in range(1,18)]
            dest.write_text(json.dumps(dict(code=0,data=dict(page=dict(count=17),replies=replies))))
        out = {}
        perception.replies(dict(root="42",reply_page=1,comment_emotes=True,emote_offset=16),
                           out,self.root,nested,set(),100)
        items = out["replies"]["emotes"]
        self.assertEqual((items["total"],items["items"][0]["refs"],items["next_offset"]),(17,["17"],None))
        self.assertEqual(len(self.files),1)
