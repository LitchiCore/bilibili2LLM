import unittest
from typing import get_args
import captions
from vision_help import Topic,guide,CHAPTERS

class GuideTest(unittest.TestCase):
    def test_topics(self):
        self.assertEqual(set(get_args(Topic)),{"overview",*CHAPTERS})
        self.assertIn("无固定观看流程",guide())
        self.assertIn("frames[].subtitles",guide("timeline"))
        self.assertIn("504",guide("performance"))
        self.assertIn("focus_time",guide("sampling"))
        self.assertIn("什么梗",guide())
        for term in ("audio_status","available","silent","no_audio","error"):
            self.assertIn(term,guide("media"))
        self.assertIn("bilibili_emotes",guide())
        self.assertIn("comment_emotes=true",guide("community"))
        self.assertIn("memory:write",guide("emotes"))
        self.assertIn("永久保存",guide("accounts"))
        for term in ("search_memory","diary","feedback","draft_id","related_to","memory:write"):
            self.assertIn(term,guide("memory"))
        for term in ("danmaku=True","danmaku_offset","density","可见池","打字有延迟"):
            self.assertIn(term,guide("danmaku"))
        for topic in CHAPTERS:
            self.assertIn(topic,guide())
            self.assertLess(len(guide(topic)),900)
        self.assertIn('subtitles="ocr"',guide("subtitles"))
        self.assertIn("绕过平台轨道",guide("subtitles"))
        self.assertRaises(KeyError,guide,"../../secret")

class CaptionTest(unittest.TestCase):
    def test_alignment(self):
        def row(t,text,box):return dict(t=t,last_seen=t,confidence=.97,text=text,box=box)
        rows=[row(0,"logo",[.83,.05,.99,.09]),row(0,"你好，World",[.32,.8,.68,.86]),
              row(.5,"你好 World!",[.31,.8,.69,.86]),row(1.5,"Next line",[.35,.8,.65,.85])]
        speech=[(0,1,"你好 world"),(1,1.4,"补充"),(1.5,2,"Other words")]
        band,cues=captions.extract(rows,speech,0,2,2)
        self.assertGreater(band[1],.6)
        self.assertEqual(len(cues),2)
        self.assertEqual(cues[0]["end"],1)
        self.assertEqual([x["check"] for x in cues],["similar","different"])
        self.assertEqual(captions.combine(cues,speech,True)[1]["text"],"补充")
        self.assertEqual(captions.combine(cues,speech,False),cues)
    def test_blank(self):
        self.assertEqual(captions.extract([],[],12,14,4),(None,[]))
        self.assertFalse(captions.combine([],[(12,13,"hello")],False))
        self.assertEqual(captions.combine([],[(12,13,"hello")],True)[0]["source"],"whisper")
    def test_typing(self):
        rows=[dict(t=i*.25,last_seen=i*.25,text=s,confidence=.99,box=[.25,.7,.7,.78])
              for i,s in enumerate(["Hello","Hello world","Hello world!"])]
        _,cues=captions.extract(rows,[],0,.73,4)
        self.assertEqual(len(cues),1)
        self.assertEqual(cues[0]["end"],.73)
        self.assertIn("world",cues[0]["text"])

if __name__=="__main__":unittest.main()
