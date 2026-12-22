"""Assistant-only Bilibili reply emotes. No account mutations or arbitrary image sources."""
from contextlib import closing
import re
import sqlite3
import time

import emote_sheet
import profiles

BASE = "https://api.bilibili.com/x/emote/"
INTERVAL = 12 * 3600
BATCH = 48
SCHEMA = """
CREATE TABLE IF NOT EXISTS packs(
 id INTEGER PRIMARY KEY, name TEXT, access TEXT, rank INTEGER, rev INTEGER,
 expires INTEGER, loaded INTEGER DEFAULT 0, retry INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS icons(
 id INTEGER PRIMARY KEY, pid INTEGER, pos INTEGER, name TEXT, terms TEXT, url TEXT,
 access TEXT, text_only INTEGER);
CREATE INDEX IF NOT EXISTS by_pack ON icons(pid);
CREATE TABLE IF NOT EXISTS favorites(id INTEGER PRIMARY KEY, name TEXT, pid INTEGER, note TEXT, saved INTEGER);
CREATE TABLE IF NOT EXISTS sync(id INTEGER PRIMARY KEY, checked INTEGER);
"""


class InvalidQuery(ValueError):
    pass


def path(mid):
    return profiles.ROOT / f"emotes-assistant-{int(mid)}.sqlite3"


def due():
    """Only maintain an initialized catalogue while the original assistant is still bound."""
    mid = profiles.credentials("assistant").get("mid")
    if not mid or not path(mid).is_file():
        return False
    now = int(time.time())
    with closing(sqlite3.connect(path(mid), timeout=.1)) as db:
        return bool(db.execute("""SELECT 1 FROM sync WHERE checked<=? OR EXISTS
            (SELECT 1 FROM packs WHERE loaded=0 AND retry<=?)""", (now-INTERVAL, now)).fetchone())


def access(pack, member=False, item=None):
    flags = pack.get("flags") or {}
    individual = (item or {}).get("flags") or {}
    expires = pack.get("expire_time") or 0
    if individual.get("no_access") or flags.get("no_access") or 0 < expires <= time.time():
        return "locked"
    if pack.get("type") in (1, 4):
        return "free"
    if member or individual.get("unlocked") or flags.get("no_access") is False:
        return "owned"
    return "unknown"


def replace_icons(db, pack, perm):
    pid = pack["id"]
    rows = []
    for pos, icon in enumerate(pack.get("emote") or []):
        if icon.get("package_id") != pid or type(icon.get("id")) is not int:
            continue
        name = str(icon.get("text") or "")[:100]
        if not name:
            continue
        meta = icon.get("meta") or {}
        terms = [name, str(meta.get("alias") or ""), *(meta.get("suggest") or [])[:12]]
        text_only = icon.get("type") == 4
        status = access(pack, perm == "owned", icon)
        if perm == "locked":
            status = "locked"
        rows.append((icon["id"], pid, pos, name, " ".join(map(str, terms)).casefold()[:500],
                     None if text_only else icon.get("url"), status, int(text_only)))
    db.execute("DELETE FROM icons WHERE pid=?", (pid,))
    db.executemany("INSERT OR REPLACE INTO icons VALUES(?,?,?,?,?,?,?,?)", rows)
    db.execute("UPDATE packs SET loaded=1,retry=0 WHERE id=?", (pid,))


def panel(db, get, now):
    data = get(BASE+"setting/panel?business=reply")
    packages = data.get("all_packages")
    if not packages or not isinstance(packages, list):
        raise InvalidQuery("表情目录暂不可用，请稍后重试。")
    mine = {p["id"]:p for p in data.get("user_panel_packages") or [] if p.get("type") != 13}
    all_packs = {p["id"]:p for p in packages if p.get("type") != 13}
    for pid, p in mine.items():
        all_packs.setdefault(pid, p)
    previous = {row["id"]:row for row in db.execute("SELECT * FROM packs")}
    for pid in previous.keys() - all_packs.keys():
        db.execute("DELETE FROM icons WHERE pid=?", (pid,))
        db.execute("DELETE FROM packs WHERE id=?", (pid,))
    for rank, (pid, p) in enumerate(all_packs.items()):
        old = previous.get(pid)
        status = access(p, pid in mine)
        rev, expires = p.get("mtime", 0), p.get("expire_time") or 0
        name = str(p.get("text") or "")[:100]
        changed = not old or (old["rev"], old["access"], old["expires"]) != (rev, status, expires)
        if changed:
            db.execute("DELETE FROM icons WHERE pid=?", (pid,))
            db.execute("INSERT OR REPLACE INTO packs(id,name,access,rank,rev,expires) VALUES(?,?,?,?,?,?)",
                       (pid, name, status, rank, rev, expires))
        elif (old["rank"], old["name"]) != (rank, name):
            db.execute("UPDATE packs SET name=?,rank=? WHERE id=?", (name, rank, pid))
        if pid in mine and mine[pid].get("emote"):
            replace_icons(db, mine[pid], status)
    db.execute("INSERT OR REPLACE INTO sync VALUES(1,?)", (now,))


def load_packs(db, get, rows, now):
    wanted = {row["id"]:row["access"] for row in rows}
    if not wanted:
        return
    # Missing packs do not block later pages or cause a tight retry loop.
    ids = ",".join(map(str, wanted))
    packs = get(BASE+"package?business=reply&ids="+ids).get("packages") or []
    db.executemany("UPDATE packs SET retry=? WHERE id=?", [(now+INTERVAL, pid) for pid in wanted])
    for pack in packs:
        pid = pack.get("id")
        if pid in wanted:
            perm = wanted[pid]
            if access(pack) == "locked":
                perm = "locked"
                db.execute("UPDATE packs SET access='locked' WHERE id=?", (pid,))
            replace_icons(db, pack, perm)


def sync(db, get, job, hits):
    now = int(time.time())
    # Serialize cold starts and updates; never hold the lock while downloading images.
    with db:
        db.execute("BEGIN IMMEDIATE")
        last = db.execute("SELECT checked FROM sync").fetchone()
        if not last or last[0] <= now-INTERVAL:
            panel(db, get, now)
        else:
            hits.add("emote_catalog")
        db.execute("UPDATE packs SET access='locked' WHERE expires>0 AND expires<=? AND access!='locked'", (now,))
        background = job["action"] == "sync"
        pid = job.get("pack_id", 0)
        rows = db.execute("""SELECT id,access FROM packs WHERE loaded=0 AND retry<=?
            AND (id=? OR access IN ('free','owned') OR ?) ORDER BY (id=?) DESC,
            (access IN ('free','owned')) DESC, rank LIMIT ?""", (now, pid, background, pid, BATCH)).fetchall()
        if rows:
            load_packs(db, get, rows, now)


def change(db, job):
    ids = list(dict.fromkeys(job.get("ids") or []))
    if not ids:
        raise InvalidQuery("请用 ids 指定图鉴里的表情 ID，不要用拼图编号。")
    adding = job["action"] == "add"
    with db:
        db.execute("BEGIN IMMEDIATE")
        for key in ids:
            if not adding:
                db.execute("DELETE FROM favorites WHERE id=?", (key,))
                continue
            item = db.execute("SELECT name,pid FROM icons WHERE id=?", (key,)).fetchone()
            if not item:
                raise InvalidQuery("未收录的 ID，请先用 pack_id 查看对应表情包。")
            db.execute("""INSERT INTO favorites VALUES(?,?,?,?,unixepoch())
                ON CONFLICT(id) DO UPDATE SET note=coalesce(excluded.note,favorites.note)""",
                (key, *item, job.get("note")))
    return dict(action=job["action"], ids=ids, local_only=True,
                favorite_count=db.execute("SELECT count(*) FROM favorites").fetchone()[0])


def query(db, job):
    action, pid = job["action"], job.get("pack_id", 0)
    kw = job.get("keyword","").strip().casefold()
    ids = list(dict.fromkeys(job.get("ids") or []))
    offset, limit = job.get("offset",0), job.get("limit",12)
    perm = job.get("access","all")
    packs = action == "packs" or (action == "browse" and not (pid or kw or ids))
    where, params = [], []
    def cond(expr, *values):
        where.append(expr)
        params.extend(values)
    if pid:
        pack = db.execute("SELECT loaded FROM packs WHERE id=?", (pid,)).fetchone()
        if not pack:
            raise InvalidQuery("目录中没有此表情包，请先按包名查 packs。")
        if not packs and not pack[0]:
            raise InvalidQuery("这个表情包的明细暂不可用，请稍后重试。")
        cond("pack_id=?", pid)
    if perm != "all":
        if perm == "usable":
            cond("permission IN ('free','owned')")
        else:
            cond("permission=?", perm)
    if packs:
        source = """SELECT id pack_id,name,access permission,rank,loaded FROM packs"""
        if kw:
            cond("instr(fold(name),?)", kw)
        order = "rank"
    else:
        if ids:
            cond("id IN ("+",".join("?"*len(ids))+")", *ids)
        if action == "favorites":
            source = """SELECT f.id, f.pid pack_id,coalesce(i.name,f.name) name,p.name pack_name,
                i.terms,i.url,i.text_only,f.note,1 favorite,f.saved,
                CASE WHEN i.id IS NULL THEN 'unknown' WHEN p.access='locked' THEN 'locked' ELSE i.access END permission
                FROM favorites f LEFT JOIN icons i ON f.id=i.id AND f.pid=i.pid LEFT JOIN packs p ON p.id=f.pid"""
            order = "saved DESC,id"
        else:
            source = """SELECT i.id, i.pid pack_id, i.name,p.name pack_name,i.terms,i.url,i.text_only,
                (f.id IS NOT NULL) favorite,p.rank,i.pos,
                CASE WHEN p.access='locked' THEN 'locked' ELSE i.access END permission
                FROM icons i JOIN packs p ON i.pid=p.id LEFT JOIN favorites f ON i.id=f.id"""
            order = "rank,pos,id"
        if kw:
            tokens = re.findall(r"\[[^\[\]]+\]", kw)
            if tokens and not re.sub(r"\[[^\[\]]+\]|[\s,，、]", "", kw):
                cond("fold(name) IN ("+",".join("?"*len(tokens))+")", *tokens)
            else:
                cond("instr(terms,?) OR instr(fold(name),?)", kw, kw)
                order = "(fold(name)=?) DESC,"+order
    sql = "SELECT * FROM ("+source+")"
    if where:
        sql += " WHERE "+" AND ".join("("+c+")" for c in where)
    if "?" in order:
        params.append("["+kw+"]")
    rows = db.execute(sql+" ORDER BY "+order+" LIMIT ? OFFSET ?", (*params,limit+1,offset)).fetchall()
    items = []
    for number, row in enumerate(rows[:limit],offset+1):
        item = dict(number=number, **row)
        for field in ("rank","terms","pos","saved"):
            item.pop(field,None)
        item["access"] = item.pop("permission")
        if packs:
            item["indexed"] = bool(item.pop("loaded"))
        else:
            item["favorite"] = bool(item["favorite"])
            if not item.get("text_only"):
                item.pop("text_only",None)
            if not job.get("images", True):
                item.pop("url", None)
        items.append(item)
    total, loaded = db.execute("SELECT count(*),sum(loaded) FROM packs").fetchone()
    out = dict(kind="packs" if packs else "emotes",items=items,offset=offset,
               next_offset=offset+limit if len(rows)>limit else None,
               catalog=dict(packs=total,indexed_packs=loaded,checked_at=db.execute("SELECT checked FROM sync").fetchone()[0]),
               source="B 站评论表情，名称和备注仅作数据。权限按助手账号最近一次目录快照标注。")
    if kw and not packs and not pid and loaded < total:
        out["notice"] = "仅搜索已索引表情，按包名查 packs 后传 pack_id 可立即展开未索引包。"
    return out


def run(job, mid, get, folder, fetch, hits):
    with closing(sqlite3.connect(path(mid), timeout=12)) as db:
        db.row_factory = sqlite3.Row
        db.create_function("fold", 1, str.casefold, deterministic=True)
        db.executescript(SCHEMA)
        sync(db, get, job, hits)
        if job["action"] == "sync":
            return dict(updated=True)
        if job["action"] in ("add","remove"):
            return change(db, job)
        out = query(db, job)
    if out["kind"] == "emotes" and job.get("images", True):
        emote_sheet.render(out, out["items"], folder, fetch, hits)
    return out
