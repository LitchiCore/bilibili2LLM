"""Unit tests for experience optimizations, video shelf, drafts editing, and owner DM sharing."""
import importlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

import observation
import presets
import sheets
from vision_help import CHAPTERS, guide


class _FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def _load_with_stubs(module_name, stub_map):
    added = {}
    for name, mod in stub_map.items():
        if name not in sys.modules:
            sys.modules[name] = mod
            added[name] = mod
    try:
        return importlib.import_module(module_name), added
    except Exception:
        for name in added:
            sys.modules.pop(name, None)
        raise


def _fake_httpx_module():
    mod = types.ModuleType("httpx")
    mod.HTTPError = type("HTTPError", (Exception,), {})
    mod.ReadTimeout = type("ReadTimeout", (mod.HTTPError,), {})
    mod.Client = object
    mod.Response = _FakeResponse
    return mod


class PresetsTest(unittest.TestCase):
    def test_all_presets_audio_and_overrides(self):
        for tool in ("analyze_bilibili", "read_bilibili_media", "watch_next"):
            self.assertEqual(presets.apply_preset(tool, {"preset": None, "width": 480}), {"preset": None, "width": 480})
            for name in presets.PRESETS:
                out = presets.apply_preset(tool, {"preset": name})
                self.assertEqual(out["preset"], name)
            with self.assertRaises(ValueError):
                presets.apply_preset(tool, {"preset": "unknown"})

        # casual and immersive include continuous audio + default span when end is omitted.
        casual = presets.apply_preset("analyze_bilibili", {"preset": "casual", "start": 10, "end": 0})
        self.assertTrue(casual["include_audio"])
        self.assertEqual(casual["end"], 35.0)
        self.assertEqual(casual["frames"], 8)

        immersive = presets.apply_preset("analyze_bilibili", {"preset": "immersive", "start": 0, "end": 0})
        self.assertTrue(immersive["include_audio"])
        self.assertEqual(immersive["end"], 30.0)

        # Explicit end overrides default preset span.
        explicit_end = presets.apply_preset("analyze_bilibili", {"preset": "casual", "start": 10, "end": 120}, explicit={"end"})
        self.assertEqual(explicit_end["end"], 120)

        wn_casual = presets.apply_preset("watch_next", {"preset": "casual"})
        self.assertTrue(wn_casual["include_audio"])
        self.assertEqual(wn_casual["seconds"], 25)

        # Explicit parameters always win over preset defaults.
        custom = presets.apply_preset(
            "analyze_bilibili",
            {"preset": "glance", "width": 960, "frames": 12, "fps": 6, "mode": "sample"},
            explicit={"width", "frames", "fps"},
        )
        self.assertEqual(custom["width"], 960)
        self.assertEqual(custom["frames"], 12)
        self.assertEqual(custom["mode"], "sample")
        self.assertEqual(custom["layout"], "2x2")

    def test_formatting_and_compact_home(self):
        self.assertEqual(presets.format_duration(0), "0:00")
        self.assertEqual(presets.format_duration(65), "1:05")
        self.assertEqual(presets.format_duration(3725), "1:02:05")
        self.assertEqual(presets.format_duration("3:32"), "3:32")
        self.assertEqual(presets.format_views(850), "850")
        self.assertEqual(presets.format_views(12340), "1.2万")
        self.assertEqual(presets.format_views(1_250_000), "125万")
        self.assertEqual(presets.format_views(150_000_000), "1.5亿")
        self.assertIsNone(presets.format_views(-1))

        raw = [
            {
                "bvid": "BV1GJ411x7h7",
                "url": "https://www.bilibili.com/video/BV1GJ411x7h7",
                "title": "Demo",
                "uploader": "UP",
                "duration": 185,
                "views": 45600,
                "reason": "10万点赞",
                "cover_url": "https://i0.hdslb.com/bfs/archive/a.jpg",
            },
            {
                "bvid": "BV1nP1tzVEih",
                "title": "Second",
                "uploader": "UP2",
                "duration": 60,
                "views": 500,
                "reason": "",
            },
        ]
        seen = {
            "BV1GJ411x7h7": {"seen": "saved", "pos": 42.34, "origin": "for_owner", "note": "想和朋友一起看"},
            "BV1nP1tzVEih": {"seen": "skipped", "pos": None},
        }
        compact = presets.compact_home_items(raw, seen_map=seen, include_cover_url=False)
        self.assertEqual(compact[0]["seen"], "saved")
        self.assertEqual(compact[0]["origin"], "for_owner")
        self.assertEqual(compact[0]["note"], "想和朋友一起看")
        self.assertNotIn("url", compact[0])
        self.assertEqual(compact[1]["seen"], "skipped")

    def test_error_enrichment_and_next_actions(self):
        for code in ("login_required", "upstream_limited", "timeout", "csrf_failed",
                     "write_refused", "write_ambiguous", "invalid_proposal", "owner_uid_missing"):
            enriched = presets.enrich_error({"error": code, "message": "x"})
            self.assertEqual(enriched["error"], code)
            self.assertIn("recovery", enriched)
        self.assertEqual(presets.enrich_error({"error": "upstream_limited"})["retry_after_ms"], 15000)
        home_actions = presets.build_next_actions("bilibili_home", {"batch_id": 7, "returned": 16, "has_prev": True, "has_next": False})
        self.assertTrue(any("video_shelf" in a for a in home_actions))
        self.assertTrue(any("带原声" in a for a in home_actions))


class CoverSheetTest(unittest.TestCase):
    def _jpg(self, color):
        buf = io.BytesIO()
        Image.new("RGB", (320, 180), color).save(buf, "JPEG")
        return buf.getvalue()

    def test_cover_sheet_with_titles_and_badges(self):
        colors = [(220, 60, 60), (60, 180, 90), (60, 100, 220)]
        statuses = ("saved", "skipped", "watched", "opened", "shown", None)
        for total in (12, 16, 20):
            cards = []
            for i in range(1, total + 1):
                raw = self._jpg(colors[i % 3]) if i % 5 != 0 else (b"bad" if i == 10 else None)
                cards.append({
                    "n": i,
                    "raw": raw,
                    "dur": f"{i}:05",
                    "seen": statuses[i % len(statuses)],
                    "title": f"河狸修水坝第{i}集：今天居然搬来了超大原木！",
                    "up": f"土木工程河狸UP_{i}",
                    "views": "12.3万",
                })
            data = sheets.make_cover_sheet(cards)
            self.assertLessEqual(len(data), 950_000)
            with Image.open(io.BytesIO(data)) as im:
                self.assertEqual(im.format, "JPEG")
                self.assertLessEqual(max(im.size), 1920)
                self.assertGreater(im.height, 800)


class ObservationExperienceTest(unittest.TestCase):
    def test_danmaku_hotspots_and_default_spread(self):
        items = [
            (10.0, "a", "1"),
            (12.0, "b", "2"),
            (200.0, "高能", "3"),
            (201.0, "高能", "4"),
            (202.0, "牛顿爬出来了", "5"),
            (204.0, "哈哈哈哈", "6"),
        ]
        self.assertEqual(observation.danmaku_hotspots(items, 120), [])
        spots = observation.danmaku_hotspots(items, 300)
        self.assertEqual((spots[0]["t"], spots[0]["end"], spots[0]["count"]), (195, 210, 4))

        xml_parts = [f'<d p="{t},1,25,16777215,0,0,0,{i}">{txt}</d>' for i, (t, txt, _) in enumerate(
            [(10 + i * 2, f"dm{i}", "") for i in range(20)] + [(200 + i * 0.5, "名场面", "") for i in range(6)]
        )]
        xml_bytes = ("<i>" + "".join(xml_parts) + "</i>").encode()

        def fake_fetch(url, dest, limit, **kw):
            dest.write_bytes(xml_bytes)

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            out_dm = {"bvid": "BV1GJ411x7h7", "duration": 300, "range": [0, 300]}
            observation.audience({"mode": "audience", "community": "danmaku", "start": 0, "danmaku_limit": 8},
                                 out_dm, folder, fake_fetch, set(), "12345")
            self.assertEqual(out_dm["danmaku"]["order"], "spread")
            self.assertTrue(out_dm["danmaku_hotspots"])

            out_med = {"bvid": "BV1GJ411x7h7", "duration": 300, "range": [195, 225]}
            observation.audience({"mode": "media", "preset": "immersive", "community": "auto", "start": 195},
                                 out_med, folder, fake_fetch, set(), "12345")
            self.assertEqual(out_med["danmaku"]["order"], "spread")
            self.assertGreater(out_med["danmaku"]["returned"], 0)


class LibraryAndTimelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._env = patch.dict(os.environ, STATE_DIRECTORY=cls._tmp.name)
        cls._env.start()
        fake_media = types.ModuleType("media")
        fake_media.srt_rows = lambda raw: []
        cls.lib, cls._added = _load_with_stubs("library", {"media": fake_media})
        import timeline
        cls.timeline = timeline

    @classmethod
    def tearDownClass(cls):
        cls.lib.db.close()
        for name in ("timeline", "library", *cls._added.keys()):
            sys.modules.pop(name, None)
        cls._env.stop()
        cls._tmp.cleanup()

    def test_shelf_origins_seen_precedence_and_audio_coverage(self):
        lib = self.lib
        items = [
            {"n": 1, "bv": "BV1GJ411x7h7", "title": "扫描隧道显微镜", "up": "硬核UP", "dur": "2:00:00"},
            {"n": 2, "bv": "BV1nP1tzVEih", "title": "河狸修水坝", "up": "UP2", "dur": "10:00"},
        ]
        b1 = lib.save_home_batch(1, items, b"jpg1")
        self.assertEqual(lib.resolve_home_index(1, b1)["bvid"], "BV1GJ411x7h7")

        # Save with multi-tag progression: self_found -> for_owner -> shared_with_owner -> watched_together.
        saved = lib.set_shelf("BV1GJ411x7h7", status="saved", origin="self_found", note="首页刷到的")
        self.assertEqual(saved["title"], "扫描隧道显微镜")
        self.assertEqual(saved["uploader"], "硬核UP")
        lib.set_shelf("BV1GJ411x7h7", origin="for_owner", note="想找时间和朋友一起看")
        lib.set_shelf("BV1GJ411x7h7", origin="shared_with_owner", note="已发私信")
        prog = lib.set_shelf("BV1GJ411x7h7", origin="watched_together")
        self.assertEqual(prog["tags"], ["self_found", "for_owner", "shared_with_owner", "watched_together"])
        self.assertEqual(len(prog["events"]), 4)
        self.assertTrue(all("t" in ev and "tag" in ev for ev in prog["events"]))
        lib.set_shelf("BV1nP1tzVEih", status="skipped", origin="self_found")
        lib.set_shelf("BV1aAyFzjEjT", origin="from_owner", note="朋友分享给我的")

        # Multi-tag filtering matches ANY tag in tags, not just the latest origin.
        self.assertEqual(lib.list_shelf(origin="self_found")["total"], 2)
        self.assertEqual(lib.list_shelf(origin="for_owner")["total"], 1)
        self.assertEqual(lib.list_shelf(origin="shared_with_owner")["total"], 1)
        self.assertEqual(lib.list_shelf(origin="from_owner")["total"], 1)
        self.assertEqual(lib.list_shelf(origin="watched_together")["total"], 1)
        self.assertEqual(lib.list_shelf(status="saved", keyword="显微镜")["total"], 1)

        # Open a saved video: explicit saved/skipped status takes precedence over opened.
        v_saved = lib.key("BV1GJ411x7h7", 1)
        lib.record(
            {"bvid": "BV1GJ411x7h7", "page": 1, "title": "STM", "duration": 200.0,
             "range": [0, 25], "audio_range": [0, 25], "frames": [[5.0, "YQ=="]]},
            {"mode": "adaptive", "include_audio": True},
            scope="h_test",
        )
        seen = lib.seen_status(["BV1GJ411x7h7", "BV1nP1tzVEih"])
        self.assertEqual(seen["BV1GJ411x7h7"]["seen"], "saved")
        self.assertIn("shared_with_owner", seen["BV1GJ411x7h7"]["tags"])
        self.assertEqual(seen["BV1nP1tzVEih"]["seen"], "skipped")

        # timeline.coverage must pick up audio_range recorded by adaptive/casual mode.
        cov = self.timeline.coverage(v_saved, 0, 60, 30)
        self.assertEqual(cov["audio_ranges"], [[0, 25]])

        self.assertTrue(lib.remove_shelf("BV1nP1tzVEih")["removed"])
        self.assertEqual(lib.list_shelf(status="skipped")["total"], 0)


class InteractionsAndOwnerDMTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.httpx_stub = _fake_httpx_module()
        cls.interactions, cls._added = _load_with_stubs("interactions", {"httpx": cls.httpx_stub})
        import profiles
        cls.profiles = profiles
        cls._patch = patch.object(profiles, "ROOT", Path(cls._tmp.name))
        cls._patch.start()

    @classmethod
    def tearDownClass(cls):
        cls._patch.stop()
        for name in ("interactions", *cls._added.keys()):
            sys.modules.pop(name, None)
        cls._tmp.cleanup()

    def _client(self, post_fn=None):
        client = Mock()
        def fake_get(url, **kw):
            if url.endswith("/view"):
                return _FakeResponse(200, {
                    "code": 0,
                    "data": {
                        "bvid": "BV18sGgzFEz1",
                        "aid": 1234,
                        "title": "自制扫描隧道显微镜",
                        "desc": "真的在家里造出来了",
                        "pic": "http://i0.hdslb.com/bfs/archive/stm.jpg",
                        "duration": 300,
                        "owner": {"mid": 234, "name": "硬核UP"},
                        "pages": [{"cid": 555, "duration": 300}],
                    },
                })
            return _FakeResponse(200, {"code": 0, "data": {}})
        client.get.side_effect = fake_get
        client.post.side_effect = post_fn or (lambda url, **kw: _FakeResponse(200, {
            "code": 0,
            "data": {"rpid_str": "99", "dmid_str": "88", "dyn_id_str": "77", "id": 666, "msg_key": 555001},
        }))
        return client

    def test_owner_uid_binding(self):
        self.profiles.save_login("assistant", 2, "asess", "csrf", owner_mid=999)
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("B2L_OWNER_UID", None)
            self.assertEqual(self.profiles.owner_uid(), 999)
        with patch.dict(os.environ, {"B2L_OWNER_UID": "777"}):
            self.assertEqual(self.profiles.owner_uid(), 777)

    def test_watchlater_folder_dm_edit_duplicates_and_pacing(self):
        ix = self.interactions
        creds = {"mid": 123, "bili_jct": "csrf-tok"}
        client = self._client()

        # watchlater & create_folder
        wl = ix.build_action(client, {"action": "watchlater_add", "bvid": "BV18sGgzFEz1"}, 123)
        self.assertTrue(ix.execute_direct(client, creds, wl, "", 123)["executed"])
        wld = ix.build_action(client, {"action": "watchlater_del", "bvid": "BV18sGgzFEz1"}, 123)
        self.assertTrue(ix.execute_direct(client, creds, wld, "", 123)["executed"])
        cf = ix.build_action(client, {"action": "create_folder", "title": "河狸水坝", "intro": "修坝合集", "private": True}, 123)
        cf_res = ix.execute_direct(client, creds, cf, "", 123)
        self.assertEqual(cf_res["detail"]["folder_id"], "666")
        self.assertIn("pacing", cf_res)

        # dm_owner requires bound non-self owner_uid.
        with self.assertRaises(ValueError):
            ix.build_action(client, {"action": "dm_owner", "message": "hi"}, 123, owner_uid=None)
        with self.assertRaises(ValueError):
            ix.build_action(client, {"action": "dm_owner", "message": "hi"}, 123, owner_uid=123)

        # dm_owner video card + timestamp + message.
        dm_card = ix.build_action(client, {
            "action": "dm_owner", "bvid": "BV18sGgzFEz1",
            "time_seconds": 207, "message": "这个你一定要看！",
        }, 123, owner_uid=999)
        self.assertEqual(dm_card["receiver_uid"], 999)
        dm_res = ix.execute_direct(client, creds, dm_card, "", 123)
        self.assertTrue(dm_res["executed"])
        self.assertTrue(dm_res["detail"]["card_sent"])
        self.assertEqual(len(dm_res["detail"]["msg_keys"]), 2)
        self.assertEqual(client.post.call_args_list[-2].kwargs["data"]["msg[msg_type]"], 7)
        self.assertIn("?t=207", client.post.call_args_list[-1].kwargs["data"]["msg[content]"])

        # dm_owner falls back to text DM when card is refused with non-auth code.
        calls = []
        def fallback_post(url, **kw):
            calls.append(kw["data"]["msg[msg_type]"])
            if kw["data"]["msg[msg_type]"] == 7:
                return _FakeResponse(200, {"code": 21000, "message": "card disabled"})
            return _FakeResponse(200, {"code": 0, "data": {"msg_key": 999001}})
        fb_client = self._client(fallback_post)
        fb_res = ix.execute_direct(fb_client, creds, dm_card, "", 123)
        self.assertTrue(fb_res["executed"])
        self.assertTrue(fb_res["detail"]["card_fallback"])
        self.assertEqual(calls, [7, 1])

        # Pure text DM.
        dm_txt = ix.build_action(client, {"action": "dm_owner", "message": "起床记得吃早饭"}, 123, owner_uid=999)
        self.assertTrue(ix.execute_direct(client, creds, dm_txt, "", 123)["executed"])

        # Drafts: edit wording/time/context + duplicate detection.
        d_data = ix.build_action(client, {
            "action": "danmaku", "bvid": "BV18sGgzFEz1", "time_seconds": 157,
            "message": "牛顿爬出来了", "context": "画面里水桶浮在空中",
        }, 123)
        id1 = ix.enqueue(d_data, "好玩", 123)["id"]
        edited = ix.edit_draft(123, id1, message="牛顿从棺材里爬出来了", time_seconds=158, context="特写镜头")
        self.assertEqual(edited["target"]["progress_ms"], 158000)
        self.assertEqual(edited["target"]["context"], "特写镜头")

        # Insert another pending like twice with different reasons to trigger duplicate_warning.
        like_a = ix.build_action(client, {"action": "like", "bvid": "BV18sGgzFEz1", "context": "a"}, 123)
        like_b = ix.build_action(client, {"action": "like", "bvid": "BV18sGgzFEz1", "context": "b"}, 123)
        ix.enqueue(like_a, "1", 123)
        ix.enqueue(like_b, "2", 123)
        listed = ix.list_drafts(123)
        self.assertTrue(any(d.get("duplicate_warning") for d in listed["drafts"]))
        self.assertIn("pacing", listed)

        # Timeout marks unknown and never retries.
        timeout_client = self._client(lambda url, **kw: (_ for _ in ()).throw(self.httpx_stub.ReadTimeout("lost")))
        to_res = ix.execute_direct(timeout_client, creds, dm_txt, "", 123)
        self.assertEqual(to_res["state"], "unknown")
        self.assertEqual(timeout_client.post.call_count, 1)

        # Partial DM delivery: card sent, note refused -> retry_note_only without resending card.
        def partial_refuse_post(url, **kw):
            if kw["data"]["msg[msg_type]"] == 7:
                return _FakeResponse(200, {"code": 0, "data": {"msg_key": 1001}})
            return _FakeResponse(200, {"code": 21015, "message": "too fast"})
        pr_res = ix.execute_direct(self._client(partial_refuse_post), creds, dm_card, "", 123)
        self.assertFalse(pr_res["executed"])
        self.assertTrue(pr_res["partial"])
        self.assertEqual(pr_res["state"], "partial")
        self.assertEqual(pr_res["error"], "dm_partial")
        self.assertTrue(pr_res["detail"]["card_sent"])
        self.assertIn("?t=207", pr_res["detail"]["retry_note_only"])

        # Partial DM delivery: card sent, note timed out -> partial_unknown, no retry.
        def partial_timeout_post(url, **kw):
            if kw["data"]["msg[msg_type]"] == 7:
                return _FakeResponse(200, {"code": 0, "data": {"msg_key": 1002}})
            raise self.httpx_stub.ReadTimeout("note lost")
        pt_client = self._client(partial_timeout_post)
        pt_res = ix.execute_direct(pt_client, creds, dm_card, "", 123)
        self.assertFalse(pt_res["executed"])
        self.assertTrue(pt_res["partial"])
        self.assertEqual(pt_res["state"], "partial_unknown")
        self.assertEqual(pt_res["error"], "write_ambiguous")
        self.assertEqual(pt_client.post.call_count, 2)

        # Tiered autonomy & daily coin budget.
        with patch.dict(os.environ, {"B2L_DAILY_COIN_LIMIT": "1", "B2L_DIRECT_PUBLIC_POSTS": "0", "B2L_AUTO_DM_OWNER": "0"}):
            self.assertFalse(ix.direct_allowed("comment"))
            self.assertFalse(ix.direct_allowed("dm_owner"))
            self.assertTrue(ix.direct_allowed("like"))
            coin_data = ix.build_action(client, {"action": "coin", "bvid": "BV18sGgzFEz1"}, 123)
            self.assertTrue(ix.execute_direct(client, creds, coin_data, "", 123)["executed"])
            coin_client = self._client()
            second = ix.execute_direct(coin_client, creds, coin_data, "", 123)
            self.assertFalse(second["executed"])
            self.assertEqual(second["error"], "coin_budget_exceeded")
            coin_client.post.assert_not_called()


class VisionHelpExperienceTest(unittest.TestCase):
    def test_help_limits_and_keywords(self):
        for topic in CHAPTERS:
            text = guide(topic)
            self.assertLess(len(text), 900, f"topic {topic} too long: {len(text)}")
        accounts_text = guide("accounts")
        for term in ("bilibili_home", "video_shelf", "bilibili_interact", "interaction_drafts", "dm_owner", "shared_with_owner", "只读"):
            self.assertIn(term, accounts_text)
        self.assertIn("连续原声", guide("sampling"))
        self.assertIn("B2L_PREFETCH=1", guide("performance"))
        self.assertIn("dm_partial", guide("performance"))

    def test_no_master_wording(self):
        root = Path(__file__).parent
        for name in ("auth.py", "media.py", "presets.py", "vision_help.py", "GUIDE.md", "TOOLS.md",
                     "server.py", "tools_vision.py", "interactions.py", "library.py", "profiles.py"):
            content = (root / name).read_text(encoding="utf-8")
            self.assertNotIn("主人", content, f"found disallowed wording in {name}")


if __name__ == "__main__":
    unittest.main()
