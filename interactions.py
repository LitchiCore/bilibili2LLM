"""Assistant-only platform actions, editable drafts and legacy local review."""
import argparse
from contextlib import closing
import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import time
import unicodedata
import httpx
import profiles, card_im

ACTIONS=("like","coin","favorite","follow")
ALL_ACTIONS=("like","coin","favorite","follow","comment","reply","danmaku","dynamic",
             "watchlater_add","watchlater_del","create_folder","dm_owner")
DANMAKU_MODES={"scroll":1,"bottom":4,"top":5}
BASE="https://api.bilibili.com"
IM_BASE="https://api.vc.bilibili.com"
TTL=86400

def daily_coin_limit():
    raw=os.environ.get("B2L_DAILY_COIN_LIMIT","2").strip()
    try:return max(0,int(raw))
    except ValueError:return 2

def direct_allowed(action):
    if action=="dm_owner":
        return os.environ.get("B2L_AUTO_DM_OWNER","1")!="0"
    if action in ("like","favorite","follow","watchlater_add","watchlater_del","create_folder"):
        return os.environ.get("B2L_DIRECT_LIGHT_ACTIONS","1")!="0"
    if action in ("comment","reply","danmaku","dynamic"):
        return os.environ.get("B2L_DIRECT_PUBLIC_POSTS","1")!="0"
    if action=="coin":
        return daily_coin_limit()>0
    return False

def _today_coins(db,mid):
    now=int(time.time())
    used=0
    for row in db.execute("SELECT data FROM requests WHERE mid=? AND state IN ('sending','unknown','sent') AND created>?",(int(mid),now-86400)):
        try:
            d=json.loads(row["data"])
            if d.get("action")=="coin":
                used+=int(d.get("coins") or 1)
        except (TypeError,ValueError):
            pass
    return used

def _dev_id(mid):
    h=hashlib.sha256(f"bilibili2llm-im-{mid}".encode()).hexdigest().upper()
    return f"{h[:8]}-{h[8:12]}-4{h[13:16]}-8{h[17:20]}-{h[20:32]}"

def _format_ts(seconds):
    total=max(0,int(round(float(seconds))))
    h,rem=divmod(total,3600)
    m,s=divmod(rem,60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"

def _draft_sig(data):
    act=data.get("action","")
    if act in ("like","coin","favorite","follow","watchlater_add","watchlater_del"):
        return (act,data.get("bv",""),str(data.get("uid","")),str(data.get("folder_id","")))
    if act in ("comment","reply","danmaku","dm_owner"):
        return (act,data.get("bv",""),data.get("message",""))
    if act=="dynamic":
        return (act,data.get("text",""))
    if act=="create_folder":
        return (act,data.get("title",""))
    return (act,json.dumps(data,sort_keys=True,ensure_ascii=False))

def pacing_stats(db,mid,bv=None):
    now=int(time.time())
    hour=0
    day=0
    same_bv=0
    for row in db.execute("SELECT created,data FROM requests WHERE mid=? AND state IN ('sending','unknown','sent') AND created>?",(int(mid),now-86400)):
        day+=1
        if row["created"]>now-3600:
            hour+=1
            if bv:
                try:
                    if json.loads(row["data"]).get("bv")==bv:
                        same_bv+=1
                except (TypeError,ValueError):
                    pass
    out=dict(sent_last_hour=hour,sent_today=day)
    if bv:out["same_video_last_hour"]=same_bv
    warnings=[]
    if hour>=15:
        warnings.append(f"近 1 小时已发送 {hour} 次，注意放缓节奏避免触发风控。")
    if bv and same_bv>=5:
        warnings.append(f"该视频近 1 小时已互动 {same_bv} 次，建议间隔发送。")
    if warnings:
        out["warning"]=" ".join(warnings)
    return out

def clean(s):
    return "".join(c for c in str(s) if not unicodedata.category(c).startswith("C"))[:180]

def clean_text(s,limit,allow_newlines=False):
    kept=[]
    for c in str(s or ""):
        if c=="\n" and allow_newlines:
            kept.append(c)
        elif not unicodedata.category(c).startswith("C"):
            kept.append(c)
    return "".join(kept).strip()[:limit]

def connect():
    db=sqlite3.connect(profiles.ROOT/"review.sqlite",isolation_level=None)
    db.row_factory=sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS requests(
        id TEXT PRIMARY KEY, created INTEGER, state TEXT, mid INTEGER, data TEXT, reason TEXT)""")
    now=int(time.time())
    db.execute("UPDATE requests SET state='expired' WHERE state='pending' AND created<=?",(now-TTL,))
    db.execute("DELETE FROM requests WHERE created<?",(now-30*TTL,))
    return db

def proposal(client,job,mid):
    action=job["action"]
    bv=job["bvid"]
    if action not in ACTIONS or not re.fullmatch(r"BV[a-zA-Z0-9]{10}",bv):
        raise ValueError("invalid interaction")
    d=client.get(BASE+"/x/web-interface/view",params={"bvid":bv}).json()
    item=d.get("data") or {}
    if d.get("code")!=0 or item.get("bvid")!=bv:raise ValueError("invalid target")
    owner=item["owner"]
    data=dict(action=action,bv=bv,aid=int(item["aid"]),title=clean(item["title"]),
              uploader=clean(owner["name"]),uid=int(owner["mid"]))
    if action=="coin":data["coins"]=1
    if action=="follow" and data["uid"]==mid:raise ValueError("self follow")
    if action=="favorite":
        folder=str(job.get("folder_id",""))
        if not re.fullmatch("[1-9][0-9]{0,19}",folder):raise ValueError("invalid folder")
        folders=client.get(BASE+"/x/v3/fav/folder/created/list-all",params={"up_mid":mid}).json()
        match=next((f for f in (folders.get("data") or {}).get("list",[]) if str(f["id"])==folder),None)
        if not match:raise ValueError("invalid folder")
        data.update(folder_id=folder,folder_name=clean(match["title"]))
    return data

def enqueue(data,reason,mid):
    with closing(connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        encoded=json.dumps(data,ensure_ascii=False)
        row=db.execute("SELECT id FROM requests WHERE state='pending' AND data=? AND mid=?",(encoded,mid)).fetchone()
        if row:ident=row["id"]
        else:
            if db.execute("SELECT count(*) FROM requests WHERE state='pending'").fetchone()[0]>=30:
                raise ValueError("queue full")
            ident=secrets.token_hex(8)
            db.execute("INSERT INTO requests VALUES(?,?,'pending',?,?,?)",
                       (ident,int(time.time()),mid,encoded,clean(reason)))
        db.commit()
    return dict(id=ident,state="pending",target=data,executed=False,expires_in_hours=24)

def pending(mid):
    with closing(connect()) as db:
        return [dict(id=r["id"],created=r["created"],state=r["state"],target=json.loads(r["data"]),reason=r["reason"])
                for r in db.execute("SELECT * FROM requests WHERE mid=? ORDER BY rowid DESC LIMIT 30",(mid,))]

def payload(data):
    action=data["action"]
    if action=="like":return "/x/web-interface/archive/like",dict(aid=data["aid"],like=1)
    if action=="coin":return "/x/web-interface/coin/add",dict(aid=data["aid"],multiply=1,select_like=0)
    if action=="favorite":return "/x/v3/fav/resource/deal",dict(rid=data["aid"],type=2,add_media_ids=data["folder_id"])
    if action=="follow":return "/x/relation/modify",dict(fid=data["uid"],act=1,re_src=11)
    raise ValueError("unsupported action")

def build_action(client,job,mid,*,owner_uid=None):
    action=job["action"]
    if action not in ALL_ACTIONS:
        raise ValueError("invalid action")
    ctx=clean_text(job.get("context",""),120,allow_newlines=False)
    def finish(data):
        if ctx:data["context"]=ctx
        return data
    if action in ("like","coin","favorite"):
        return finish(proposal(client,job,mid))
    if action=="follow":
        if job.get("bvid"):
            return finish(proposal(client,job,mid))
        uid=str(job.get("uid") or "").strip()
        if not re.fullmatch(r"[1-9][0-9]{0,19}",uid):
            raise ValueError("invalid follow target")
        if int(uid)==int(mid):
            raise ValueError("self follow")
        name=""
        try:
            card=client.get(BASE+"/x/web-interface/card",params={"mid":uid}).json()
            name=clean(((card.get("data") or {}).get("card") or {}).get("name",""))
        except Exception:
            name=""
        return finish(dict(action="follow",uid=int(uid),uploader=name))
    if action in ("watchlater_add","watchlater_del"):
        bv=job.get("bvid","")
        if not re.fullmatch(r"BV[a-zA-Z0-9]{10}",bv):
            raise ValueError("invalid bv")
        d=client.get(BASE+"/x/web-interface/view",params={"bvid":bv}).json()
        item=d.get("data") or {}
        if d.get("code")!=0 or item.get("bvid")!=bv:
            raise ValueError("invalid target")
        return finish(dict(action=action,bv=bv,aid=int(item["aid"]),title=clean(item["title"])))
    if action=="create_folder":
        title=clean_text(job.get("title",""),40,allow_newlines=False)
        if not title:
            raise ValueError("empty folder title")
        intro=clean_text(job.get("intro",""),200,allow_newlines=False)
        privacy=1 if job.get("private") else 0
        return finish(dict(action="create_folder",title=title,intro=intro,privacy=privacy))
    if action=="dm_owner":
        if not owner_uid or int(owner_uid)<=0 or int(owner_uid)==int(mid):
            raise ValueError("owner_uid_missing")
        message=clean_text(job.get("message",""),500,allow_newlines=True)
        bv=str(job.get("bvid") or "").strip()
        if not bv and not message:
            raise ValueError("empty dm")
        fmt=job.get("dm_format","auto")
        if fmt not in ("auto","card","link") or (fmt!="auto" and not bv):
            raise ValueError("dm_format requires video")
        out=dict(action="dm_owner",receiver_uid=int(owner_uid),message=message,dm_format=fmt)
        if bv:
            if not re.fullmatch(r"BV[a-zA-Z0-9]{10}",bv):
                raise ValueError("invalid bv")
            d=client.get(BASE+"/x/web-interface/view",params={"bvid":bv}).json()
            item=d.get("data") or {}
            if d.get("code")!=0 or item.get("bvid")!=bv:
                raise ValueError("invalid target")
            pic=str(item.get("pic") or "")
            if pic.startswith("//"):pic="https:"+pic
            elif pic.startswith("http://"):pic="https://"+pic[7:]
            out.update(bv=bv,aid=int(item["aid"]),title=clean(item["title"]),
                       uploader=clean((item.get("owner") or {}).get("name","")),
                       author_id=int(item["owner"]["mid"]),cover_url=pic,desc=clean(item.get("desc",""))[:120])
            pages=item.get("pages") or []
            page=int(job.get("page",1))
            if page<1 or (page>1 and page>len(pages)):raise ValueError("invalid part")
            out["page"]=page
            out["duration"]=(pages[page-1] if pages else item).get("duration") or 0
            ts=job.get("time_seconds")
            if ts is not None:
                t=float(ts)
                dur=float(out["duration"])
                if t<0 or (dur>0 and t>dur):
                    raise ValueError("invalid time")
                out["time_seconds"]=round(t,3)
        elif job.get("time_seconds") is not None:
            raise ValueError("time_seconds requires bv")
        return finish(out)
    if action in ("comment","reply"):
        bv=job.get("bvid","")
        if not re.fullmatch(r"BV[a-zA-Z0-9]{10}",bv):
            raise ValueError("invalid bv")
        d=client.get(BASE+"/x/web-interface/view",params={"bvid":bv}).json()
        item=d.get("data") or {}
        if d.get("code")!=0 or item.get("bvid")!=bv:
            raise ValueError("invalid target")
        message=clean_text(job.get("message",""),1000,allow_newlines=True)
        if not message:
            raise ValueError("empty message")
        out=dict(action=action,bv=bv,aid=int(item["aid"]),title=clean(item["title"]),message=message)
        if action=="reply":
            root=str(job.get("root") or "").strip()
            parent=str(job.get("parent") or root).strip()
            if not re.fullmatch(r"[1-9][0-9]{0,22}",root) or not re.fullmatch(r"[1-9][0-9]{0,22}",parent):
                raise ValueError("invalid reply id")
            out.update(root=root,parent=parent)
        return finish(out)
    if action=="danmaku":
        bv=job.get("bvid","")
        if not re.fullmatch(r"BV[a-zA-Z0-9]{10}",bv):
            raise ValueError("invalid bv")
        page=int(job.get("page") or 1)
        d=client.get(BASE+"/x/web-interface/view",params={"bvid":bv}).json()
        item=d.get("data") or {}
        if d.get("code")!=0 or item.get("bvid")!=bv:
            raise ValueError("invalid target")
        pages=item.get("pages") or []
        if not 1<=page<=len(pages):
            raise ValueError("invalid page")
        pinfo=pages[page-1]
        t=float(job["time_seconds"])
        if not 0<=t<=float(pinfo["duration"]):
            raise ValueError("invalid time")
        message=clean_text(job.get("message",""),100,allow_newlines=False)
        if not message:
            raise ValueError("empty message")
        dm_mode=DANMAKU_MODES.get(job.get("dm_mode","scroll"))
        if dm_mode is None:
            raise ValueError("invalid danmaku mode")
        color=int(job.get("color",16777215))
        if not 0<=color<=0xFFFFFF:
            raise ValueError("invalid color")
        font_size=int(job.get("font_size",25))
        if font_size not in (18,25,36):
            raise ValueError("invalid font size")
        return finish(dict(action="danmaku",bv=bv,page=page,aid=int(item["aid"]),cid=int(pinfo["cid"]),
                    title=clean(item["title"]),time_seconds=round(t,3),progress_ms=int(round(t*1000)),
                    message=message,dm_mode=dm_mode,color=color,font_size=font_size))
    if action=="dynamic":
        text=clean_text(job.get("text",""),2000,allow_newlines=True)
        if not text:
            raise ValueError("empty dynamic text")
        return finish(dict(action="dynamic",text=text))
    raise ValueError("unsupported action")

def _extract_receipt(action,resp_data):
    if not isinstance(resp_data,dict):return {}
    if action in ("comment","reply"):
        rpid=resp_data.get("rpid_str") or resp_data.get("rpid")
        return {"rpid":str(rpid)} if rpid else {}
    if action=="danmaku":
        dmid=resp_data.get("dmid_str") or resp_data.get("dmid")
        return {"dmid":str(dmid)} if dmid else {}
    if action=="dynamic":
        dyn_id=resp_data.get("dyn_id_str") or resp_data.get("dyn_id")
        return {"dyn_id":str(dyn_id)} if dyn_id else {}
    if action=="create_folder":
        fid=resp_data.get("id")
        return {"folder_id":str(fid)} if fid else {}
    if action=="dm_owner":
        mk=resp_data.get("msg_key")
        return {"msg_key":str(mk)} if mk else {}
    return {}

def _post_dm(client,creds,receiver_uid,msg_type,content_obj):
    csrf=creds["bili_jct"]
    r=client.post(
        IM_BASE+"/web_im/v1/web_im/send_msg",
        data={
            "msg[sender_uid]":int(creds["mid"]),
            "msg[receiver_id]":int(receiver_uid),
            "msg[receiver_type]":1,
            "msg[msg_type]":int(msg_type),
            "msg[msg_status]":0,
            "msg[dev_id]":_dev_id(creds["mid"]),
            "msg[timestamp]":int(time.time()),
            "msg[new_face_version]":0,
            "msg[content]":json.dumps(content_obj,ensure_ascii=False),
            "from_firework":0,
            "build":0,
            "mobi_app":"web",
            "csrf_token":csrf,
            "csrf":csrf,
        },
        headers={"Origin":"https://message.bilibili.com","Referer":"https://message.bilibili.com/","x-csrf-token":csrf},
    )
    r.raise_for_status()
    return r.json()

def _dm_share_text(data,include_card_link=False):
    parts=[]
    bv=data.get("bv")
    ts=data.get("time_seconds")
    page=data.get("page",1)
    if bv and (include_card_link or ts is not None or page>1):
        params=[f"p={page}"] if page>1 else []
        if ts is not None:params.append(f"t={int(round(ts))}")
        link=f"https://www.bilibili.com/video/{bv}"+("?"+"&".join(params) if params else "")
        if include_card_link:
            parts.append(f"{data.get('title') or bv}\n{link}")
        else:
            label=f"P{page} " if page>1 else ""
            if ts is not None:label+="空降 "+_format_ts(ts)
            parts.append(f"{label.strip()}：{link}")
    if data.get("message"):
        parts.append(data["message"])
    return "\n".join(parts).strip()

def send_action(client,creds,data):
    csrf=creds.get("bili_jct","")
    if not csrf:
        raise ValueError("missing csrf")
    action=data["action"]
    if action=="dm_owner":
        rid=int(data["receiver_uid"])
        if data.get("bv"):
            fmt=data.get("dm_format","auto")
            access=card_im.session(creds["mid"]) if fmt!="link" else None
            if access and data.get("author_id"):
                resp=card_im.send(creds["mid"],data,access)
            else:
                resp=dict(code="card_unavailable",message="需助手账号的客户端扫码授权和完整视频信息。")
            code=resp.get("code")
            if code==0:
                keys=[]
                mk=(resp.get("data") or {}).get("msg_key")
                if mk:keys.append(str(mk))
                receipt={"msg_keys":keys,"card_sent":True,"format":"card"}
                note_txt=_dm_share_text(data,include_card_link=False)
                if note_txt:
                    try:
                        r2=_post_dm(client,creds,rid,1,{"content":note_txt})
                        if r2.get("code")==0:
                            mk2=(r2.get("data") or {}).get("msg_key")
                            if mk2:keys.append(str(mk2))
                            receipt["note_sent"]=True
                        else:
                            receipt.update(note_state="refused",note_error=clean(r2.get("message","")),retry_note_only=note_txt)
                            return "partial",receipt
                    except Exception:
                        receipt.update(note_state="unknown",note_error="附言发送超时，结果未知，请先核实私信，勿重发视频卡片。")
                        return "partial_unknown",receipt
                return "sent",receipt
            if fmt=="card" or code not in ("card_unavailable",-400):
                return "refused",dict(card_sent=False,platform_code=code,platform_message=clean(resp.get("message","")))
            fallback_txt=_dm_share_text(data,include_card_link=True)
            r_fb=_post_dm(client,creds,rid,1,{"content":fallback_txt})
            if r_fb.get("code")==0:
                mk_fb=(r_fb.get("data") or {}).get("msg_key")
                return "sent",dict(msg_keys=[str(mk_fb)] if mk_fb else [],format="link",card_sent=False,
                                   card_fallback=fmt!="link",card_error=code if fmt!="link" else None)
            return "refused",dict(platform_code=r_fb.get("code"),platform_message=clean(r_fb.get("message","")))
        resp=_post_dm(client,creds,rid,1,{"content":data["message"]})
        code=resp.get("code")
        if code==0:
            return "sent",_extract_receipt(action,resp.get("data"))
        return "refused",dict(platform_code=code,platform_message=clean(resp.get("message","")))
    if action in ACTIONS:
        endpoint,body=payload(data)
        r=client.post(BASE+endpoint,data=dict(body,csrf=csrf),
                      headers={"Origin":"https://www.bilibili.com","Referer":"https://www.bilibili.com/","x-csrf-token":csrf})
    elif action=="watchlater_add":
        r=client.post(BASE+"/x/v2/history/toview/add",data=dict(bvid=data["bv"],csrf=csrf),
                      headers={"Origin":"https://www.bilibili.com","Referer":"https://www.bilibili.com/","x-csrf-token":csrf})
    elif action=="watchlater_del":
        r=client.post(BASE+"/x/v2/history/toview/del",data=dict(aid=data["aid"],csrf=csrf),
                      headers={"Origin":"https://www.bilibili.com","Referer":"https://www.bilibili.com/","x-csrf-token":csrf})
    elif action=="create_folder":
        r=client.post(BASE+"/x/v3/fav/folder/add",
                      data=dict(title=data["title"],intro=data["intro"],privacy=data["privacy"],csrf=csrf),
                      headers={"Origin":"https://www.bilibili.com","Referer":"https://www.bilibili.com/","x-csrf-token":csrf})
    elif action=="comment":
        r=client.post(BASE+"/x/v2/reply/add",
                      data=dict(type=1,oid=data["aid"],message=data["message"],plat=1,csrf=csrf),
                      headers={"Origin":"https://www.bilibili.com","Referer":"https://www.bilibili.com/","x-csrf-token":csrf})
    elif action=="reply":
        r=client.post(BASE+"/x/v2/reply/add",
                      data=dict(type=1,oid=data["aid"],root=int(data["root"]),parent=int(data["parent"]),
                                message=data["message"],plat=1,csrf=csrf),
                      headers={"Origin":"https://www.bilibili.com","Referer":"https://www.bilibili.com/","x-csrf-token":csrf})
    elif action=="danmaku":
        r=client.post(BASE+"/x/v2/dm/post",
                      data=dict(type=1,oid=data["cid"],msg=data["message"],progress=data["progress_ms"],
                                mode=data["dm_mode"],fontsize=data["font_size"],color=data["color"],
                                pool=0,rnd=int(time.time()*1_000_000),csrf=csrf),
                      headers={"Origin":"https://www.bilibili.com","Referer":"https://www.bilibili.com/","x-csrf-token":csrf})
    elif action=="dynamic":
        r=client.post(BASE+"/x/dynamic/feed/create/dyn",
                      params={"csrf":csrf},
                      json={"dyn_req":{"content":{"contents":[{"raw_text":data["text"],"type":1,"biz_id":""}]},"scene":1}},
                      headers={"Origin":"https://t.bilibili.com","Referer":"https://t.bilibili.com/","x-csrf-token":csrf})
    else:
        raise ValueError("unsupported action")
    r.raise_for_status()
    resp=r.json()
    code=resp.get("code")
    if code==0:
        return "sent",_extract_receipt(action,resp.get("data"))
    return "refused",dict(platform_code=code,platform_message=clean(resp.get("message","")))

def _refused_error(detail):
    code=detail.get("platform_code")
    if code in ("card_unavailable",-663) or (code in (-101,-111) and detail.get("card_sent") is False):
        return "dm_card_unavailable","客户端分享授权无效或视频信息不全。请核对助手扫码状态和视频。未发送链接。"
    if code==-111:
        return "csrf_failed","CSRF 校验失败，请重新扫码登录助手账号。"
    if code==-101:
        return "login_required","助手账号登录已失效，请重新扫码。"
    return "write_refused",detail.get("platform_message") or "B 站拒绝了此次写入操作。"

def execute_direct(client,creds,data,reason,mid):
    if int(creds.get("mid") or 0)!=int(mid) or not creds.get("bili_jct"):
        raise ValueError("account mismatch")
    ident=secrets.token_hex(8)
    encoded=json.dumps(data,ensure_ascii=False)
    with closing(connect()) as db:
        # Count in-flight/ambiguous charges until the rolling window expires.
        db.execute("BEGIN IMMEDIATE")
        if data.get("action")=="coin":
            limit=daily_coin_limit()
            if _today_coins(db,mid)>=limit:
                return dict(state="refused",executed=False,target=data,error="coin_budget_exceeded",
                            message=f"今日助手账号投币预算已达上限（{limit} 枚/天）。",
                            pacing=pacing_stats(db,mid,data.get("bv")))
        db.execute("INSERT INTO requests VALUES(?,?,'sending',?,?,?)",
                   (ident,int(time.time()),int(mid),encoded,clean(reason)))
        db.commit()
        state="unknown"
        detail={}
        error=None
        msg=None
        try:
            state,detail=send_action(client,creds,data)
            if state=="refused":
                error,msg=_refused_error(detail)
            elif state=="partial":
                error="dm_partial"
                msg="视频卡片已发出，但附言发送失败。请仅补发文字附言（不要传 bv），避免重复发送卡片。"
            elif state=="partial_unknown":
                error="write_ambiguous"
                msg="视频卡片已发出，但附言超时结果未知。请先在 B 站私信核实，勿重发视频卡片。"
        except Exception:
            state="unknown"
            error="write_ambiguous"
            msg="请求超时或连接中断，结果未知，请先在 B 站核实是否已发送，勿盲目重试。"
        finally:
            db.execute("UPDATE requests SET state=? WHERE id=?",(state,ident))
        pacing=pacing_stats(db,mid,data.get("bv"))
    out=dict(id=ident,state=state,executed=(state=="sent"),target=data,detail=detail,pacing=pacing)
    if state in ("partial","partial_unknown"):
        out["partial"]=True
    if error:
        out.update(error=error,message=msg)
    return out

def edit_draft(mid,draft_id,*,message=None,text=None,time_seconds=None,reason=None,context=None):
    ident=str(draft_id or "").strip()
    if not re.fullmatch(r"[a-f0-9]{16}",ident):
        raise ValueError("invalid draft id")
    with closing(connect()) as db:
        row=db.execute("SELECT * FROM requests WHERE id=? AND mid=? AND state='pending' AND created>?",
                       (ident,int(mid),int(time.time())-TTL)).fetchone()
        if not row:
            raise ValueError("draft not pending")
        data=json.loads(row["data"])
        act=data.get("action","")
        new_reason=row["reason"]
        if reason is not None:
            new_reason=clean(reason)
        if context is not None:
            ctx=clean_text(context,120,allow_newlines=False)
            if ctx:data["context"]=ctx
            else:data.pop("context",None)
        if message is not None:
            if act in ("comment","reply"):
                cleaned=clean_text(message,1000,allow_newlines=True)
                if not cleaned:raise ValueError("empty message")
                data["message"]=cleaned
            elif act=="danmaku":
                cleaned=clean_text(message,100,allow_newlines=False)
                if not cleaned:raise ValueError("empty message")
                data["message"]=cleaned
            elif act=="dm_owner":
                cleaned=clean_text(message,500,allow_newlines=True)
                if not cleaned and not data.get("bv"):raise ValueError("empty dm")
                data["message"]=cleaned
            else:
                raise ValueError("message not editable for this action")
        if text is not None:
            if act!="dynamic":raise ValueError("text not editable for this action")
            cleaned=clean_text(text,2000,allow_newlines=True)
            if not cleaned:raise ValueError("empty dynamic text")
            data["text"]=cleaned
        if time_seconds is not None:
            if act not in ("danmaku","dm_owner"):
                raise ValueError("time_seconds not editable for this action")
            t=float(time_seconds)
            if t<0 or (act=="dm_owner" and (not data.get("bv") or (data.get("duration") and t>data["duration"]))):
                raise ValueError("invalid time")
            data["time_seconds"]=round(t,3)
            if act=="danmaku":
                data["progress_ms"]=int(round(t*1000))
        db.execute("UPDATE requests SET data=?,reason=? WHERE id=? AND mid=? AND state='pending'",
                   (json.dumps(data,ensure_ascii=False),new_reason,ident,int(mid)))
    return dict(id=ident,state="pending",action=act,target=data,reason=new_reason,edited=True)

def list_drafts(mid,include_history=False):
    with closing(connect()) as db:
        if include_history:
            rows=db.execute("SELECT * FROM requests WHERE mid=? ORDER BY rowid DESC LIMIT 30",(int(mid),)).fetchall()
        else:
            rows=db.execute("SELECT * FROM requests WHERE mid=? AND state='pending' ORDER BY rowid DESC LIMIT 30",(int(mid),)).fetchall()
        counts={}
        items=[]
        seen_sigs=set()
        for r in rows:
            data=json.loads(r["data"])
            act=data.get("action","unknown")
            entry=dict(id=r["id"],created=r["created"],state=r["state"],
                       action=act,target=data,reason=r["reason"])
            if r["state"]=="pending":
                counts[act]=counts.get(act,0)+1
                sig=_draft_sig(data)
                if sig in seen_sigs:
                    entry["duplicate_warning"]=True
                else:
                    seen_sigs.add(sig)
            items.append(entry)
        if include_history:
            counts={}
            for r in db.execute("SELECT data FROM requests WHERE mid=? AND state='pending'",(int(mid),)):
                act=json.loads(r["data"]).get("action","unknown")
                counts[act]=counts.get(act,0)+1
        pacing=pacing_stats(db,mid)
        return dict(pending_counts=counts,pending_total=sum(counts.values()),returned=len(items),pacing=pacing,drafts=items)

def send_drafts(client,creds,mid,draft_ids,*,resolve_owner=None):
    if int(creds.get("mid") or 0)!=int(mid) or not creds.get("bili_jct"):
        raise ValueError("account mismatch")
    ids=[str(x).strip() for x in draft_ids if re.fullmatch(r"[a-f0-9]{16}",str(x).strip())][:10]
    if not ids:
        raise ValueError("invalid draft ids")
    results=[]
    now=int(time.time())
    with closing(connect()) as db:
        for ident in ids:
            row=db.execute("SELECT * FROM requests WHERE id=? AND mid=? AND state='pending' AND created>?",
                           (ident,int(mid),now-TTL)).fetchone()
            if not row:
                results.append(dict(id=ident,state="skipped",executed=False,message="草稿不存在、已过期或已处理"))
                continue
            data=json.loads(row["data"])
            action=data.get("action")
            if not direct_allowed(action):
                results.append(dict(id=ident,state="pending",executed=False,error="disabled_action"))
                continue
            if action=="dm_owner" and (not resolve_owner or resolve_owner()!=data.get("receiver_uid")):
                results.append(dict(id=ident,state="pending",executed=False,error="owner_mismatch"))
                continue
            db.execute("BEGIN IMMEDIATE")
            if action=="coin":
                limit=daily_coin_limit()
                if _today_coins(db,mid)>=limit:
                    db.rollback()
                    results.append(dict(id=ident,state="pending",executed=False,target=data,
                                        error="coin_budget_exceeded",
                                        message=f"今日助手账号投币预算已达上限（{limit} 枚/天），草稿已保留。"))
                    continue
            if not db.execute("UPDATE requests SET state='sending',created=? WHERE id=? AND mid=? AND state='pending' AND created>? AND data=?",
                              (int(time.time()),ident,int(mid),int(time.time())-TTL,row["data"])).rowcount:
                db.rollback()
                results.append(dict(id=ident,state="skipped",executed=False,message="草稿状态已变更"))
                continue
            db.commit()
            state="unknown"
            detail={}
            error=None
            msg=None
            try:
                state,detail=send_action(client,creds,data)
                if state=="refused":
                    error,msg=_refused_error(detail)
                elif state=="partial":
                    error="dm_partial"
                    msg="视频卡片已发出，但附言发送失败。请仅补发文字附言（不要传 bv），避免重复发送卡片。"
                elif state=="partial_unknown":
                    error="write_ambiguous"
                    msg="视频卡片已发出，但附言超时结果未知。请先在 B 站私信核实，勿重发视频卡片。"
            except Exception:
                state="unknown"
                error="write_ambiguous"
                msg="请求超时或连接中断，结果未知，请先在 B 站核实是否已发送，勿盲目重试。"
            finally:
                db.execute("UPDATE requests SET state=? WHERE id=?",(state,ident))
            item=dict(id=ident,state=state,executed=(state=="sent"),target=data,detail=detail)
            if state in ("partial","partial_unknown"):
                item["partial"]=True
            if error:
                item.update(error=error,message=msg)
            results.append(item)
        pacing=pacing_stats(db,mid)
    return dict(processed=len(results),pacing=pacing,results=results)

def discard_drafts(mid,draft_ids):
    ids=[str(x).strip() for x in draft_ids if re.fullmatch(r"[a-f0-9]{16}",str(x).strip())][:10]
    if not ids:
        raise ValueError("invalid draft ids")
    discarded=[]
    with closing(connect()) as db:
        for ident in ids:
            if db.execute("UPDATE requests SET state='rejected' WHERE id=? AND mid=? AND state='pending'",
                          (ident,int(mid))).rowcount:
                discarded.append(ident)
    return dict(discarded=len(discarded),ids=discarded)

def review(ident,client,creds,confirm):
    # Never retry ambiguous requests. A lost reply can mean the write succeeded.
    with closing(connect()) as db:
        row=db.execute("SELECT * FROM requests WHERE id=? AND state='pending'",(ident,)).fetchone()
        if not row:raise ValueError("not pending")
        mid=row["mid"]
        nav=client.get(BASE+"/x/web-interface/nav").json().get("data") or {}
        if not nav.get("isLogin") or nav.get("mid")!=mid or creds["mid"]!=mid:
            raise ValueError("account mismatch")
        data=json.loads(row["data"])
        if proposal(client,dict(data,bvid=data["bv"]),mid)!=data:raise ValueError("target changed")
        endpoint,body=payload(data)
        answer=confirm(dict(id=ident,account=clean(nav["uname"]),uid=mid,request=data,reason=row["reason"]))
        if answer not in ("approve "+ident,"reject "+ident):return "unchanged"
        state="sending" if answer.startswith("approve ") else "rejected"
        db.execute("BEGIN IMMEDIATE")
        if state=="sending" and data["action"]=="coin" and _today_coins(db,mid)>=daily_coin_limit():
            raise ValueError("coin budget exceeded")
        if not db.execute("UPDATE requests SET state=?,created=? WHERE state='pending' AND id=? AND created>? AND data=?",
                          (state,int(time.time()),ident,int(time.time())-TTL,row["data"])).rowcount:
            raise ValueError("expired, changed or already handled")
        db.commit()
        if state=="rejected":return state
        csrf=creds["bili_jct"]
        state="unknown"
        try:
            r=client.post(BASE+endpoint,data=dict(body,csrf=csrf),headers={"Origin":"https://www.bilibili.com","x-csrf-token":csrf})
            r.raise_for_status()
            code=r.json()["code"]
            state="sent" if code==0 else "refused"
        finally:
            db.execute("UPDATE requests SET state=? WHERE id=?",(state,ident))
        return state

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("id",nargs="?")
    args=parser.parse_args()
    c=profiles.credentials("assistant")
    if not c:raise SystemExit("Assistant login required")
    if not args.id:
        print(json.dumps(pending(c["mid"]),ensure_ascii=False,indent=2))
        return
    if not sys.stdin.isatty():raise SystemExit("Interactive terminal required")
    def ask(row):
        print(json.dumps(row,ensure_ascii=False,indent=2))
        print("Only approve if the platform permits it. A coin request spends one coin.")
        return input("Type approve <id> or reject <id>, Enter to leave pending: ").strip()
    with httpx.Client(headers={"User-Agent":"Mozilla/5.0","Referer":"https://www.bilibili.com/"},
                      cookies={"SESSDATA":c["SESSDATA"],"bili_jct":c["bili_jct"]},
                      trust_env=False,follow_redirects=False,timeout=10) as client:
        print(review(args.id,client,c,ask))

if __name__=="__main__":
    try:main()
    except (ValueError,KeyError,httpx.HTTPError,sqlite3.Error) as error:
        raise SystemExit("Review stopped: "+type(error).__name__+". Check status and Bilibili before trying again.")
