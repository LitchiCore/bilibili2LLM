import base64,io,unittest
from PIL import Image
import sheets

def sample(n,w=480,h=270):
    out=[]
    for i in range(n):
        b=io.BytesIO()
        Image.new("RGB",(w,h),(220 if i%2==0 else 20,20,20 if i%2==0 else 220)).save(b,"JPEG")
        out.append((1e6 if not i else i,float(i),b.getvalue()))
    return out

class Sheets(unittest.TestCase):
    def test_plan(self):
        self.assertEqual([sheets.plan({},s) for s in [5,30,80,600]],
                         [("single",12),("2x2",16),("4x4",32),("4x4",64)])
        for i in range(1,17):self.assertEqual(sheets.plan(dict(frames=i),600),("single",i))
        self.assertEqual(sheets.plan(dict(frames=96),2),("4x4",96))
        self.assertEqual(sheets.plan(dict(fps=8),120),("single",12))
        for layout,n in sheets.LIMITS.items():
            with self.assertRaises(ValueError):sheets.plan(dict(layout=layout,frames=n+1),10)
    def test_times(self):
        self.assertEqual(sheets.clock(3599.9999),"01:00:00.000")
        self.assertEqual(sheets.clock(65.125),"00:01:05.125")
        selected=sample(4)
        focus,times=sheets.detail_times(selected,0,4,{})
        self.assertEqual(focus,3)
        self.assertEqual(len(times),8)
        self.assertIn(3,times)
        for f in [0,3.999]:
            _,times=sheets.detail_times(selected,0,4,dict(focus_time=f))
            self.assertTrue(all(0<=t<4 for t in times))
        with self.assertRaises(ValueError):sheets.detail_times(selected,0,4,dict(focus_time=4))
    def test_order(self):
        d={"frames":[]}
        sheets.render(d,sample(5),{},"2x2",None)
        self.assertEqual(len(d["sheets"]),2)
        self.assertFalse(d["frames"])
        self.assertEqual(d["sampling"]["times_seconds"],[0,1,2,3,4])
        a,b=[Image.open(io.BytesIO(base64.b64decode(x))) for x in d["sheets"]]
        self.assertGreater(a.getpixel((100,50))[0],195)
        self.assertGreater(a.getpixel((1100,50))[2],195)
        self.assertGreater(a.getpixel((100,a.height//2+50))[0],195)
        self.assertLess(max(b.getpixel((1100,50))),50)
    def test_mixed(self):
        d={"frames":[],"range":[0,32]}
        sheets.render(d,sample(17),dict(focus_time=5,detail_frames=4),"mixed",lambda t,w:b"frame")
        self.assertEqual(len(d["sheets"]),2)
        self.assertEqual(len(d["frames"]),4)
        self.assertEqual(d["frames"][2][0],5)
        self.assertNotIn("representatives",d)
    def test_portrait(self):
        image=Image.open(io.BytesIO(sheets.make_sheet(sample(3,240,480),4,1,450000)))
        self.assertLessEqual(max(image.size),1920)
        self.assertGreater(image.getpixel((image.width//8,100))[0],180)
    def test_single(self):
        d={"frames":[]}
        sheets.render(d,sample(3),{},"single",None)
        self.assertEqual(len(d["frames"]),3)
        self.assertNotIn("sheets",d)

