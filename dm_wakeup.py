"""Opt-in Linux sidecar for bilibili2LLM. One invocation = at most one signal."""
import argparse
from contextlib import closing
from email.message import EmailMessage
from email.utils import formatdate
import hashlib
import json
import os
from pathlib import Path
import re
import smtplib
import sqlite3
import ssl
import subprocess
import sys
import time

import inbox
import profiles

ROOT = Path(__file__).resolve().parent
SUBJECT = "[Baiyu-Wakeup] dm-v1"


def identity():
    if not inbox.enabled("assistant"):
        raise ValueError("assistant inbox disabled")
    cred = profiles.credentials("assistant")
    mid, peer = cred.get("mid"), cred.get("owner_mid")
    # Older assistant sessions have no owner_mid. Never consult the owner's
    # session from the timer. The installer can pin a separately verified pair.
    pinned = os.getenv("B2L_WAKE_PAIR", "")
    if pinned:
        match = re.fullmatch(r"([1-9][0-9]{0,18}):([1-9][0-9]{0,18})", pinned)
        if not match or int(match[1]) != mid or (peer is not None and peer != int(match[2])):
            raise ValueError("binding mismatch")
        peer = int(match[2])
    if not cred.get("SESSDATA") or not all(type(n) is int and n > 0 for n in (mid, peer)):
        raise ValueError("missing binding")
    if mid == peer or profiles.owner_uid() not in (None, peer):
        raise ValueError("binding mismatch")
    return mid, peer


def page(peer, cursor):
    job = dict(account="assistant", mode="my_bili", kind="inbox", section="thread",
               peer_uid=str(peer), cursor=cursor, limit=20)
    # Same guarded entrypoint as worker.py. Don't pass SMTP configuration to media.py.
    env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG", "TMPDIR") if k in os.environ}
    proc = subprocess.run([sys.executable, "-B", "media.py"], cwd=ROOT, env=env,
                          input=json.dumps(job), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          encoding="utf-8", timeout=32)
    if proc.returncode:
        raise RuntimeError("media read failed")
    data = json.loads(proc.stdout)
    if (data.get("account"), data.get("section"), data.get("peer_uid")) != (
            "assistant", "thread", str(peer)):
        raise ValueError("unexpected thread")
    # The inbox RPC also serves interactive clients. Discard text, cards and titles here.
    return dict(items=[{k: item[k] for k in ("seq", "direction", "kind")}
                       for item in data["items"]], next_cursor=data["next_cursor"])


def scan(peer, last, read):
    cursor, highest, incoming = "", last or 0, None
    seen = set()
    for _ in range(6):
        data = read(peer, cursor)
        numbers = []
        for item in data["items"]:
            if not re.fullmatch(r"[1-9][0-9]{0,21}", item["seq"]):
                raise ValueError("invalid sequence")
            if item["direction"] not in ("in", "out") or not item["kind"]:
                raise ValueError("invalid message metadata")
            seq = int(item["seq"])
            numbers.append(seq)
            highest = max(highest, seq)
            if (last is not None and seq > last and item["direction"] == "in"
                    and item["kind"] not in ("notification", "unavailable")):
                incoming = max(incoming or 0, seq)
        nxt = data["next_cursor"]
        if last is None or incoming or not nxt or (numbers and min(numbers) <= last):
            return highest, incoming
        if nxt in seen:
            raise ValueError("repeated cursor")
        seen.add(nxt)
        cursor = nxt
    raise RuntimeError("pagination limit")


def signal(event):
    sender, recipient = (os.environ["B2L_WAKE_" + k] for k in ("FROM", "TO"))
    for addr in (sender, recipient):
        if not re.fullmatch(r"[A-Za-z0-9_.+%-]+@[A-Za-z0-9.-]+", addr):
            raise ValueError("invalid address")
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, recipient, SUBJECT
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = f"<b2l-{event}@{sender.split('@')[1]}>"
    msg.set_content("event=" + event)
    key = Path(os.environ["CREDENTIALS_DIRECTORY"], "smtp_key").read_text().strip()
    if not key or len(key.splitlines()) != 1:
        raise ValueError("missing or invalid credential")
    host = os.environ["B2L_WAKE_HOST"]
    if not re.fullmatch(r"[A-Za-z0-9.-]+", host):
        raise ValueError("invalid SMTP host")
    with smtplib.SMTP_SSL(host, 465, timeout=12,
                           context=ssl.create_default_context()) as smtp:
        smtp.login(os.environ.get("B2L_WAKE_USER") or sender, key)
        if smtp.send_message(msg):
            raise RuntimeError("recipient refused")


def limits():
    def value(name, default):
        raw = os.environ.get(name, str(default))
        if not re.fullmatch(r"[0-9]{1,6}", raw):
            raise ValueError("invalid mail limit")
        return int(raw)
    return value("B2L_WAKE_HOURLY_LIMIT", 12), value("B2L_WAKE_DAILY_LIMIT", 60)


def cooldown_seconds():
    raw = os.environ.get("B2L_WAKE_COOLDOWN_SECONDS", "60")
    if not re.fullmatch(r"[1-9][0-9]{0,5}", raw):
        raise ValueError("invalid mail cooldown")
    return int(raw)


def reserve_attempt(db, now, hourly, daily):
    """Count SMTP attempts across the service, including retries with uncertain delivery."""
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS send_attempts (at INTEGER NOT NULL)")
        # The first write serializes the rolling-window check and reservation.
        db.execute("DELETE FROM send_attempts WHERE at<=?", (now - 86400,))
        hour, day = db.execute("SELECT count(CASE WHEN at>? THEN 1 END), count(*) "
                               "FROM send_attempts", (now - 3600,)).fetchone()
        if hour >= hourly or day >= daily:
            return False
        # Commit before handing anything to SMTP. A crash cannot free this slot.
        db.execute("INSERT INTO send_attempts(at) VALUES(?)", (now,))
    return True


def tick(db, pair, now=None, read=page, send=signal):
    # Serialize across invocations using the process lock in main(). State contains no DM text.
    db.execute("CREATE TABLE IF NOT EXISTS state (pair TEXT PRIMARY KEY, seq TEXT, "
               "sent INTEGER, failures INTEGER, retry INTEGER)")
    key = "%s/%s" % pair
    row = db.execute("SELECT seq,sent,failures,retry FROM state WHERE pair=?", (key,)).fetchone()
    seq, sent, failures, retry = row or (None, 0, 0, 0)
    hourly, daily = limits()
    cooldown = cooldown_seconds()

    def clock():
        return int(time.time()) if now is None else now

    started = clock()
    if started < retry or (sent and started < sent + cooldown):
        return "waiting"

    def save(value, timestamp, errors, due):
        with db:
            db.execute("INSERT OR REPLACE INTO state VALUES (?,?,?,?,?)",
                       (key, str(value) if value is not None else None, timestamp, errors, due))
    try:
        high, incoming = scan(pair[1], int(seq) if seq is not None else None, read)
        if incoming:
            if not reserve_attempt(db, clock(), hourly, daily):
                # Keep the previous cursor. Re-scan and coalesce once capacity returns.
                return "rate_limited"
            # A newer outbound reply must not change the retry identifier.
            event = hashlib.sha256(f"dm-v1/{key}/{incoming}".encode()).hexdigest()[:32]
            send(event)
    except Exception:
        errors = min(6, failures + 1)
        save(seq, sent, errors, clock() + min(3600, 60 * 2**errors))
        raise
    save(high, clock() if incoming else sent, 0, 0)
    return "baseline" if seq is None else ("signalled" if incoming else "quiet")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="read only, no state or SMTP")
    args = parser.parse_args()
    if not args.check and os.getenv("B2L_WAKE_ENABLED") != "1":
        print("disabled")
        return
    if sys.platform != "linux":
        raise RuntimeError("Linux service required")
    import fcntl
    os.umask(0o077)
    pair = identity()
    if args.check:
        limits()
        cooldown_seconds()
        scan(pair[1], None, page)
        print("assistant thread OK")
        return
    root = Path(os.environ["STATE_DIRECTORY"])
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(sqlite3.connect(root / "state.sqlite")) as db:
            def send(event):
                if identity() != pair:
                    raise ValueError("binding changed during scan")
                signal(event)
            print(tick(db, pair, send=send))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("dm-wakeup failed:", type(exc).__name__, file=sys.stderr)
        sys.exit(1)
