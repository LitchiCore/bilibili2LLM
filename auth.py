"""OAuthLib public clients with pinned, client-specific callbacks and grants."""
import os, re, secrets
import inbox, history_sync
from grants import DB, get, put
from types import SimpleNamespace
from urllib.parse import urlencode
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from oauthlib.oauth2 import WebApplicationServer, RequestValidator, OAuth2Error
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.concurrency import run_in_threadpool

from site_config import settings

HOST, OWNER = settings(os.environ)
ISS = "https://" + HOST
AUD = ISS + "/mcp"
CLIENT = "https://chatgpt.com/oauth/client.json"
REDIR = "https://chatgpt.com/connector_platform_oauth_redirect"
GEMINI_CLIENT="bilibili2LLM-gemini-cli"
GEMINI_REDIRECT="http://localhost:18766/oauth/callback"
CLIENTS={CLIENT:REDIR}
if os.getenv("BILIBILI2LLM_GEMINI_CLI")=="1":
    CLIENTS[GEMINI_CLIENT]=GEMINI_REDIRECT
SCOPE = "video:read"
WRITE="memory:write"
def allowed(scope,cid=CLIENT):
    if cid not in CLIENTS:return False
    if cid==GEMINI_CLIENT:return scope.split()==[SCOPE]
    return scope.split() in ([SCOPE],[SCOPE,WRITE],[WRITE,SCOPE])
META = "/.well-known/oauth-protected-resource"

def client(cid, req):
    if cid not in CLIENTS:
        return False
    req.client = SimpleNamespace(client_id=cid)
    return True

class Validator(RequestValidator):
    def validate_client_id(self, client_id, request, *a, **kw):
        return client(client_id,request)
    authenticate_client_id = validate_client_id
    def client_authentication_required(self,*a,**kw): return False
    def validate_redirect_uri(self,client_id,redirect_uri,request,*a,**kw):
        return client_id in CLIENTS and redirect_uri == CLIENTS[client_id]
    def confirm_redirect_uri(self,client_id,code,redirect_uri,client,request,*a,**kw):
        return client_id in CLIENTS and redirect_uri == CLIENTS[client_id]
    def validate_response_type(self,client_id,response_type,*a,**kw): return response_type == "code"
    def validate_grant_type(self,client_id,grant_type,*a,**kw):
        return client_id in CLIENTS and grant_type in ("authorization_code","refresh_token")
    def get_default_scopes(self,*a,**kw): return [SCOPE]
    def get_original_scopes(self,refresh_token,request,*a,**kw): return request.granted
    def validate_scopes(self,client_id,scopes,*a,**kw): return allowed(' '.join(scopes),client_id)
    def is_pkce_required(self,*a,**kw): return True
    def save_authorization_code(self,client_id,code,request,*a,**kw):
        put("code",code["code"],90,cid=client_id,scopes=request.scopes,challenge=request.code_challenge,social=bool(getattr(request,"social",False)))
    def validate_code(self,client_id,code,client,request,*a,**kw):
        record=get("code",code,True)
        if not record or record.get("cid",CLIENT)!=client_id: return False
        request.social=record.get("social",False)
        request.challenge=record["challenge"]
        request.user=OWNER
        request.scopes=record.get("scopes",[SCOPE])
        return True
    def get_code_challenge(self,code,request): return request.challenge
    def get_code_challenge_method(self,*a,**kw): return "S256"
    def invalidate_authorization_code(self,*a,**kw): pass  # atomic DELETE RETURNING above
    def validate_refresh_token(self,refresh_token,client,request,*a,**kw):
        request.user=OWNER
        claims=get("refresh",refresh_token)
        if not valid_grant(claims) or claims["client_id"]!=client.client_id:return False
        # Invalid client/scope requests must not burn another client's grant.
        if not get("refresh",refresh_token,True):return False
        request.social=claims==SOCIAL
        request.granted=claims["scope"].split()
        return True
    def rotate_refresh_token(self,request): return True
    def save_bearer_token(self,token,request,*a,**kw):
        claims=(FULL if WRITE in request.scopes else CLAIMS)|dict(client_id=request.client.client_id)
        if claims==FULL and getattr(request,"social",False):claims=SOCIAL
        put("access",token["access_token"],900,**claims)
        put("refresh",token["refresh_token"],2592000,**claims)

CLAIMS=dict(iss=ISS,aud=AUD,sub=OWNER,scope=SCOPE,client_id=CLIENT)
oauth=WebApplicationServer(Validator(),token_expires_in=900)
bad=lambda: JSONResponse({"error":"invalid_request","iss":ISS},400)

FULL=CLAIMS|dict(scope=SCOPE+" "+WRITE)
SOCIAL=FULL|dict(social=True)
def valid_grant(claims):
    return claims in (CLAIMS,FULL,SOCIAL) or (GEMINI_CLIENT in CLIENTS and claims==dict(CLAIMS,client_id=GEMINI_CLIENT))

async def metadata(r):
    if r.url.path.startswith(META):
        return JSONResponse(dict(resource=AUD,authorization_servers=[ISS],
            scopes_supported=[SCOPE,WRITE],bearer_methods_supported=["header"]))
    return JSONResponse(dict(issuer=ISS,authorization_endpoint=ISS+"/authorize",
        token_endpoint=ISS+"/token",response_types_supported=["code"],
        grant_types_supported=["authorization_code","refresh_token"],
        token_endpoint_auth_methods_supported=["none"],scopes_supported=[SCOPE,WRITE],
        code_challenge_methods_supported=["S256"],client_id_metadata_document_supported=True,
        authorization_response_iss_parameter_supported=True))

async def authorize(r):
    p=r.query_params
    cid=p.get("client_id")
    if (len(p)!=len(p.multi_items()) or cid not in CLIENTS or p.get("redirect_uri")!=CLIENTS[cid]
        or p.get("response_type")!="code" or p.get("resource")!=AUD or not allowed(p.get("scope",SCOPE),cid)
        or p.get("code_challenge_method")!="S256" or not re.fullmatch(r"[\w-]{43}",p.get("code_challenge",""),re.ASCII)
        or p.get("response_mode","query")!="query" or not p.get("state")):
        return bad()
    uri=ISS+"/authorize?"+urlencode(dict(p))
    try: oauth.validate_authorization_request(uri)
    except OAuth2Error: return bad()
    nonce=secrets.token_urlsafe(32)
    put("login",nonce,300,uri=uri,social=cid==CLIENT and WRITE in p.get("scope","").split())
    label="ChatGPT" if cid==CLIENT else "Gemini CLI"
    boxes="、".join(label_cn for profile,label_cn in (("assistant","助手账号"),("owner","主账号")) if inbox.enabled(profile))
    res=HTMLResponse(f"""<!doctype html><html lang=zh><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
    <title>授权 {label} · bilibili2LLM</title><main style="font:17px/1.7 system-ui;max-width:440px;margin:10vh auto;padding:24px">
    <small>bilibili2LLM · 个人服务</small><h1>授权 {label} 读取视频</h1>
    <p>读取指定的 B 站视频、音轨、字幕和社区内容。分析过的视频会保存观察记录和索引。可持续刷新授权。</p>
    {"<p>也可读取各已配置账号的推荐、关注动态、个人列表、观察笔记和本地进度。</p>" if cid==CLIENT else "<p>仅限 Gemini CLI 的指定视频读取和站内搜索。授权码将返回本机端口 18766。</p>"}
    {"<p>还允许增改笔记、建索引、删除记录、维护稍后再看/关系标记，并允许独立助手账号直接发评论、回复、弹幕和动态，点赞、关注、投币（消耗硬币）、收藏、管理收藏夹、稍后再看和草稿，以及私信给绑定的账号持有人。无需逐条审核。主账号在 B 站保持只读。</p>" if WRITE in p.get("scope","").split() else ""}
    {f"<p>可按需读取{boxes}的消息通知和所有单聊记录，包括收到及发出的私信。查询不会发送私信。</p>" if boxes and cid==CLIENT and WRITE in p.get("scope","").split() else ""}
    {"<p>助手账号会把已交付原声片段的结束位置及确认播放的 MP4 位置保存到 B 站观看历史。不发送播放时长。</p>" if history_sync.enabled() and cid==CLIENT and WRITE in p.get("scope","").split() else ""}
    <form method=post action=/consent><input type=hidden name=csrf value="{nonce}">
    <label>账号 <input name=user autocomplete=username required></label><p><label>密码 <input type=password name=password autocomplete=current-password required></label></p>
    <button style="font:inherit;padding:8px 18px">登录并授权</button></form><p>取消请关闭本页。</p></main></html>""")
    res.set_cookie("__Host-vision",nonce,secure=True,httponly=True,samesite="lax",max_age=300)
    return res

async def consent(r):
    if r.headers.get("origin")!=ISS:
        return Response("Origin check failed. Reopen the login page.",403)
    f=await r.form()
    nonce=r.cookies.get("__Host-vision","")
    if not nonce or nonce!=f.get("csrf"): return Response("Cookie check failed. Reopen login.",403)
    data=get("login",nonce,True)
    if not data: return Response("Login expired. Reopen login.",403)
    try: await run_in_threadpool(PasswordHasher().verify,os.environ["VISION_HASH"],f.get("password",""))
    except (VerificationError,TypeError): return Response("Login failed. Restart authorization.",403)
    if f.get("user")!=OWNER: return Response(status_code=403)
    scopes,creds=oauth.validate_authorization_request(data["uri"])
    creds["user"]=OWNER
    creds["social"]=data.get("social",False)
    h,_,_=oauth.create_authorization_response(data["uri"],scopes=scopes,credentials=creds)
    res=RedirectResponse(h["Location"]+"&"+urlencode({"iss":ISS}),303)
    res.delete_cookie("__Host-vision",secure=True)
    return res

async def token(r):
    if r.headers.get("content-type","").split(";")[0]!="application/x-www-form-urlencoded": return bad()
    f=await r.form()
    cid=f.get("client_id")
    if (len(f)!=len(f.multi_items()) or cid not in CLIENTS or f.get("resource",AUD)!=AUD
        or not allowed(f.get("scope",SCOPE),cid) or "authorization" in r.headers or "client_secret" in f
        or f.get("grant_type") not in ("authorization_code","refresh_token")): return bad()
    if f["grant_type"]=="authorization_code" and (f.get("resource")!=AUD or f.get("redirect_uri")!=CLIENTS[cid]
        or not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}",f.get("code_verifier",""))): return bad()
    # OAuthLib validates scope after the validator consumes the token.
    # Commit the rotation only when both replacement grants were saved.
    rotating=f["grant_type"]=="refresh_token"
    if rotating:DB.execute("BEGIN IMMEDIATE")
    try:
        h,b,s=oauth.create_token_response(ISS+"/token",http_method="POST",body=urlencode(dict(f)))
        if rotating and s==200:DB.commit()
    finally:
        if rotating and DB.in_transaction:DB.rollback()
    return Response(b,s,headers=h)

routes=[Route(path,metadata) for path in (META,META+"/mcp","/.well-known/oauth-authorization-server")]
routes += [Route("/authorize",authorize),Route("/consent",consent,methods=["POST"]),Route("/token",token,methods=["POST"])]

