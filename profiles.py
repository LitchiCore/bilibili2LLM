# SPDX-FileCopyrightText: 2026 LitchiCore
# SPDX-License-Identifier: LicenseRef-MITNC-1.0 OR GPL-3.0-only
"""Two local identities. Only the media process opens Bilibili sessions."""
from contextvars import ContextVar
from pathlib import Path
import json, os, tempfile

ROOT=Path("/var/lib/vision-media")
PROFILES=("owner","assistant")
active=ContextVar("account",default="owner")

def path(account=None):
    if account is None:account=active.get()
    if account not in PROFILES:raise ValueError("invalid account")
    return ROOT/("session" if account=="owner" else "session-assistant.json")

def credentials(account=None):
    dest=path(account)
    try:raw=dest.read_text().strip()
    except FileNotFoundError:return {}
    if dest.name=="session":return {"SESSDATA":raw} if raw else {}
    return json.loads(raw)

def session():
    return credentials().get("SESSDATA","")

def owner_uid():
    env_uid=os.environ.get("B2L_OWNER_UID","").strip()
    if env_uid.isdigit() and int(env_uid)>0:
        return int(env_uid)
    saved=credentials("assistant").get("owner_mid")
    if isinstance(saved,int) and saved>0:
        return saved
    return None

def save_login(account,mid,sess,csrf,owner_mid=None):
    dest=path(account)
    mid=int(mid)
    if not sess or mid<=0:raise ValueError("invalid session")
    bound=credentials("assistant").get("mid")
    if account=="assistant":
        if not csrf or not owner_mid:raise ValueError("cannot verify accounts")
        if mid==int(owner_mid):raise ValueError("same account")
        if bound and mid!=bound:raise ValueError("different assistant")
        raw=json.dumps(dict(mid=mid,SESSDATA=sess,bili_jct=csrf,owner_mid=int(owner_mid)))
    else:
        if mid==bound:raise ValueError("same account")
        raw=sess
    with tempfile.NamedTemporaryFile("w",dir=dest.parent,delete=False) as f:
        f.write(raw)
    os.replace(f.name,dest)
