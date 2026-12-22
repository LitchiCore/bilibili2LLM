"""Assistant-only Bilibili history bookmarks. Never send playback duration or heartbeats."""
import asyncio
import logging
import math
import os
import re
import time

import httpx
import profiles

TOOLS = {"analyze_bilibili", "read_bilibili_media", "watch_next"}
log = logging.getLogger("bilibili2LLM.history")
API = "https://api.bilibili.com"
SCHEMA = """
CREATE TABLE IF NOT EXISTS progress_sync(
 v TEXT PRIMARY KEY REFERENCES videos(v) ON DELETE CASCADE,
 position REAL NOT NULL, target INTEGER NOT NULL, state TEXT NOT NULL,
 remote INTEGER, error TEXT, updated INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sync_log(
 id INTEGER PRIMARY KEY, v TEXT REFERENCES videos(v) ON DELETE CASCADE,
 target INTEGER, error TEXT, updated INTEGER);
CREATE TABLE IF NOT EXISTS clip_receipt(
 token TEXT PRIMARY KEY, v TEXT REFERENCES videos(v) ON DELETE CASCADE,
 start REAL, end REAL, expires INTEGER, rewatch INTEGER NOT NULL DEFAULT 0);
"""


def enabled():
    return os.environ.get("B2L_SYNC_HISTORY") == "1"


def eligible(name, account, scope, opt_in):
    return (enabled() and account == "assistant" and name in TOOLS
            and scope.get("social_write") and opt_in is not False)


def candidate(data, job, wav, mp4):
    if job.get("playback") == "review":
        return None
    if data.get("account") != "assistant" or job.get("gemini") or data.get("index_error"):
        return None
    if job.get("mode") not in ("adaptive", "sample", "keyframes", "media"):
        return None
    if wav and not data.get("audio_error") and data.get("audio_range"):
        start, end = data["audio_range"]
        kind = "audio"
    elif mp4 and data.get("media") == "mp4":
        start, end = data["range"]
        kind = "mp4"
    else:
        return None
    # A request's end, frame timestamps and analysis interval are not playback evidence.
    end = min(float(end), data["range"][1], data["duration"])
    if not (0 <= start < end <= 864000 and end - start <= 30.001):
        return None
    if kind == "audio" and data["range"][1] >= data["duration"] and data["duration"] - end <= .05:
        # Only tolerate encoder rounding for clips that actually requested the tail.
        end = data["duration"]
    return dict(v=f"{data['bvid']}:{data['page']}", start=start, end=end, kind=kind, rewatch=job.get("playback") == "rewatch")


def delivered(db, item):
    """Called after the successful final HTTP body, using the assistant database."""
    if not enabled() or profiles.active.get() != "assistant":
        return
    with db:
        if item["kind"] == "mp4":
            db.execute("DELETE FROM clip_receipt WHERE expires<=unixepoch()")
            db.execute("INSERT INTO clip_receipt VALUES(?,?,?,?,unixepoch()+1800,?)",
                       (item["token"], item["v"], item["start"], item["end"], item.get("rewatch", False)))
        else:
            queue(db, item["v"], item["end"], rewatch=item.get("rewatch", False))


def confirm_clip(db, v, position, receipt):
    row = db.execute("DELETE FROM clip_receipt WHERE token=? AND v=? AND expires>unixepoch() "
                     "AND start<? AND end>=? RETURNING rewatch", (receipt, v, position, position)).fetchone()
    if not row:
        raise ValueError("片段凭据无效、已过期或位置不在收到的 MP4 内。")
    queue(db, v, position, rewatch=bool(row[0]))


wake = asyncio.Event()


def queue(db, v, position, *, rewatch=False):
    if not enabled() or profiles.active.get() != "assistant":
        raise ValueError("仅已启用同步的助手账号可上报")
    row = db.execute("SELECT duration FROM videos WHERE v=?", (v,)).fetchone()
    if not row or not 0 < position <= row["duration"]:
        return
    finished = position >= row["duration"]
    target = -1 if finished else math.floor(position)
    if target == 0:
        return
    # Only an intentional new viewing may replace a completed remote bookmark.
    state = "rewatch_queued" if rewatch and not finished else "queued"
    changed = db.execute("""INSERT INTO progress_sync VALUES(?,?,?,?,NULL,NULL,unixepoch())
        ON CONFLICT(v) DO UPDATE SET position=excluded.position,target=excluded.target,
        state=CASE WHEN progress_sync.state='rewatch_queued' AND excluded.target>0
                   THEN 'rewatch_queued' ELSE excluded.state END,error=NULL,updated=unixepoch()
        WHERE (progress_sync.target!=-1 AND (excluded.target=-1 OR excluded.target>progress_sync.target))
           OR (excluded.state='rewatch_queued' AND
               (progress_sync.target=-1 OR (progress_sync.remote=-1 AND progress_sync.state='ahead')))""",
        (v, position, target, state)).rowcount
    if changed:
        wake.set()


def status(db, v):
    row = db.execute("SELECT * FROM progress_sync WHERE v=?", (v,)).fetchone()
    if not row:
        return {"state": "local_only"}
    data = dict(row)
    data.pop("v")
    data["recent_failures"] = [dict(x) for x in db.execute(
        "SELECT target,error,updated FROM sync_log WHERE v=? ORDER BY id DESC LIMIT 3", (v,))]
    return data


def settle(db, v, target, state, remote=None, error=None):
    with db:
        db.execute("UPDATE progress_sync SET state=?,remote=?,error=?,updated=unixepoch() WHERE v=? AND target=?",
                   (state, remote, error, v, target))
        if error and db.execute("SELECT 1 FROM videos WHERE v=?", (v,)).fetchone():
            log.warning("history sync failed: %s", error)
            db.execute("INSERT INTO sync_log(v,target,error,updated) VALUES(?,?,?,unixepoch())", (v, target, error))
            db.execute("DELETE FROM sync_log WHERE id IN (SELECT id FROM sync_log ORDER BY id DESC LIMIT -1 OFFSET 200)")


async def run(fetch):
    """One writer. After an interrupted POST only reconcile, never blindly replay."""
    import library
    db = library.db
    token = profiles.active.set("assistant")
    try:
        while True:
            wake.clear()
            row = db.execute("""SELECT * FROM progress_sync WHERE state IN ('queued','rewatch_queued','sending')
                              ORDER BY updated,rowid LIMIT 1""").fetchone()
            if not row:
                await wake.wait()
                continue
            v, target = row["v"], row["target"]
            bv, part = v.split(":")
            with db:
                db.execute("UPDATE progress_sync SET state='sending' WHERE v=?", (v,))
            try:
                result = await fetch(dict(mode="my_bili", kind="sync_progress", bv=bv, page=int(part),
                                          target=target, check_only=row["state"] == "sending",
                                          rewatch=row["state"] == "rewatch_queued"))
                data = result.json()
                if result.status_code != 200 or data.get("state") not in ("verified", "ahead", "unverified", "failed"):
                    settle(db, v, target, "failed", error=data.get("error") or "worker_error")
                else:
                    settle(db, v, target, data["state"], data.get("remote"), data.get("sync_error"))
            except Exception as exc:
                settle(db, v, target, "unverified", error=type(exc).__name__)
    finally:
        profiles.active.reset(token)


def publish(client, creds, job, get_json):
    """Runs inside the media process after nav verified the assistant identity."""
    bv, page, target = job["bv"], job["page"], job["target"]
    if (profiles.active.get() != "assistant" or job.get("account") != "assistant"
            or not creds.get("bili_jct") or not re.fullmatch(r"BV[A-Za-z0-9]{10}", bv)
            or type(page) is not int or type(target) is not int or (target != -1 and target < 1)):
        return dict(state="failed", sync_error="invalid_history_request")
    result = get_json(API + "/x/web-interface/view?bvid=" + bv)
    info = result.get("data") or {}
    pages = info.get("pages") or []
    if result.get("code") != 0 or not 1 <= page <= len(pages) or info.get("bvid") != bv:
        return dict(state="failed", sync_error="video_unavailable")
    part = pages[page - 1]
    if part.get("page") != page or not part.get("cid") or target > part["duration"]:
        return dict(state="failed", sync_error="invalid_history_part")

    def readback():
        response = get_json(API + "/x/web-interface/history/cursor?type=archive&ps=30")
        if response.get("code") != 0 or not isinstance(response.get("data"), dict):
            raise ValueError("history_unavailable")
        for row in response["data"].get("list") or []:
            h = row.get("history") or {}
            if (h.get("bvid") == bv and h.get("cid") == part["cid"]
                    and (h.get("page") or 1) == page and type(row.get("progress")) is int):
                return row["progress"]
        return None

    def match(value):
        if value == target:
            return dict(state="verified", remote=value)
        if value == -1 and job.get("rewatch") and target > 0:
            return None
        if value == -1 or (target != -1 and value is not None and value > target):
            return dict(state="ahead", remote=value)

    last = readback()
    if found := match(last):
        return found
    error = "not_visible"
    if not job.get("check_only"):
        try:
            response = client.post(API + "/x/v2/history/report",
                data=dict(aid=info["aid"], cid=part["cid"], progress=target, csrf=creds["bili_jct"]),
                headers={"Origin": "https://www.bilibili.com",
                         "Referer": f"https://www.bilibili.com/video/{bv}?p={page}"}, timeout=6)
            response.raise_for_status()
            code = response.json().get("code")
            if type(code) is int and code != 0:
                return dict(state="failed", sync_error=f"platform_{code}")
        except (httpx.HTTPError, ValueError):
            error = "post_unknown"
    for delay in (.25, 1, 2):
        time.sleep(delay)
        try:
            last = readback()
        except (httpx.HTTPError, ValueError):
            error = "readback_failed"
            continue
        if found := match(last):
            return found
    return dict(state="unverified", remote=last, sync_error=error)
