"""Offline checks with real MOV/AAC samples, including an embedded track."""
import asyncio
import base64
import io
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

import imageio_ffmpeg
import media
import openai_video
import presets


class AudioStatusTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.exe = imageio_ffmpeg.get_ffmpeg_exe()
        self.formats = [dict(protocol="https", width=320, height=240, fps=25, vcodec="avc1")]
        self.info = dict(duration=3, title="test", formats=self.formats)
        self.enterContext(patch.object(media, "cache_dir", return_value=self.root))
        self.enterContext(patch.object(media, "cached_json", return_value=self.info))
        self.enterContext(patch.object(media, "fetch", side_effect=AssertionError("offline")))

    def make(self, kind):
        cmd = [self.exe, "-v", "error", "-y"]
        if kind != "audio":
            cmd.extend(["-f", "lavfi", "-i", "color=blue:size=320x240:duration=3"])
        if kind != "video":
            cmd.extend(["-f", "lavfi", "-i", "sine=frequency=440:duration=2,adelay=1000:all=1", "-c:a", "aac"])
        if kind != "audio":
            cmd.extend(["-c:v", "libx264"])
        if kind == "audio":
            self.formats.append(dict(protocol="https", vcodec="none", acodec="aac"))
        dest = self.root / ("audio" if kind == "audio" else "video")
        subprocess.run(cmd + ["-f", "mp4", str(dest)], check=True, timeout=10)

    def read(self, kind="av", start=.2, **kw):
        job = dict(video="BV1GJ411x7h7", mode="media", start=start, seconds=.5, end=start+.5,
                   frames=2, fps=2, width=320, layout="single", subtitles="none", community="none")
        if kind in ("adaptive", "features", "music"):
            job.update(mode="audio" if kind=="features" else kind, fps=0, include_audio=True)
        else:
            job["media"]=kind
        return media.process(job | kw, self.root)

    def test_no_track_normal(self):
        self.make("video")
        for kind in ("audio","av","mp4","adaptive","features","music","metadata"):
            with self.subTest(kind=kind):
                out = self.read(kind)
                self.assertEqual(out["audio_status"],"no_audio")
                self.assertFalse(out["has_audio"])
                self.assertFalse({"audio_error","wav","audio_range","audio_checked_range"} & out.keys())
                self.assertEqual(presets.build_next_actions("read_bilibili_media",out),[])
                if kind in ("av","adaptive"):self.assertTrue(out["frames"])
                if kind=="mp4":self.assertTrue(out["mp4"])

    def test_embedded_with_and_without_format_hint(self):
        self.make("muxed")
        for codec in (None,"aac"):
            self.formats[0]["acodec"]=codec
            out = self.read(start=1.3)
            self.assertEqual((out["audio_status"],out["audio_source"]),("available","embedded"))
            self.assertIn("wav",out)
            mp4 = self.read("mp4",start=1.3)
            self.assertEqual(mp4["audio_status"],"available")
            subprocess.run([self.exe,"-v","error","-i","pipe:0","-map","0:a:0","-f","null","-"],
                           input=base64.b64decode(mp4["mp4"]),check=True,timeout=10)

    def test_only_requested_window_is_silent(self):
        self.make("video")
        self.make("audio")
        for kind in ("av","audio","adaptive","mp4","features","music"):
            with self.subTest(kind=kind):
                out = self.read(kind)
                self.assertEqual(out["audio_status"],"silent")
                self.assertNotIn("audio_error",out)
                self.assertTrue(out["has_audio"])
                self.assertEqual(out["audio_checked_range"],[.2,.7])
                if kind in ("av","audio","adaptive"):
                    self.assertEqual(out["audio_range"],[.2,.7])
                    with wave.open(io.BytesIO(base64.b64decode(out["wav"]))) as f:
                        self.assertEqual(f.getnframes(),12000)
                        self.assertFalse(f.readframes(12000).strip(b"\0"))
        self.assertEqual(self.read("audio",start=1.5)["audio_status"],"available")
        self.assertEqual(self.read("adaptive",end=2)["audio_status"],"available")

    def test_quiet_and_empty_pcm(self):
        out={}
        media.describe_audio(out,b"\x01\0"+bytes(9600),1,24000)
        self.assertEqual(out["audio_status"],"available")
        with self.assertRaises(media.MediaUnavailable):
            media.describe_audio({},b"",1,24000)

    def test_corrupt_audio_and_failed_probe(self):
        self.make("video")
        with patch.object(media, "embedded_audio", side_effect=subprocess.TimeoutExpired("probe",1)):
            self.assertEqual(self.read()["audio_status"],"error")
        self.formats.append(dict(protocol="https",vcodec="none"))
        (self.root/"audio").write_bytes(b"not a stream")
        for kind in ("av","adaptive","mp4"):
            out=self.read(kind)
            self.assertEqual(out["audio_status"],"error")
            self.assertIn("audio_error",out)
            self.assertNotIn("audio_range",out)
            self.assertTrue(out.get("frames") or out.get("mp4"))
        with self.assertRaises(media.MediaUnavailable) as err:
            self.read("audio")
        self.assertEqual(media.failure(err.exception)["audio_status"],"error")

    def test_advertised_but_unreachable(self):
        self.make("video")
        self.formats.append(dict(protocol="https",vcodec="none",url="https://example.invalid/a"))
        self.assertEqual(self.read()["audio_status"],"error")

    def test_adapter_no_audio(self):
        call=dict(type="video_read_call",call_id="case",execution="client",video_id="clip",
                  start_seconds=0,end_seconds=1,modalities=["audio"])
        meta=(dict(duration=3,has_audio=False),[])
        absent=(dict(audio_status="no_audio"),[])
        embedded=(dict(audio_status="available",audio_range=[0,1]),
                  [SimpleNamespace(type="audio",data="AA==",mimeType="audio/wav")])
        with patch.object(openai_video,"_read",side_effect=[meta,absent,meta,embedded]):
            run=lambda:asyncio.run(openai_video.respond_to_video_call(None,call,{"clip":"test"}))["output"]
            self.assertIn("no audio track",run())
            self.assertIn("audio",run())
