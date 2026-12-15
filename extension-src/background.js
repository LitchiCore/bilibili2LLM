const base="https://mcp.example.invalid/watch/";
const current=()=>chrome.storage.session.get(null);
const set=v=>chrome.storage.session.set(v);
chrome.storage.local.setAccessLevel({accessLevel:"TRUSTED_CONTEXTS"});
async function request(action,obj={}){
  const {token}=await chrome.storage.local.get("token");
  const res=await fetch(base+action,{method:"POST",credentials:"omit",redirect:"error",
    headers:{"Content-Type":"application/json",...(token?{Authorization:"Bearer "+token}:{})},
    body:JSON.stringify(obj),signal:AbortSignal.timeout(5500)});
  if(!res.ok) throw Error("HTTP "+res.status);
  return res.status===204?{}:res.json();
}
async function badge(s){await chrome.action.setBadgeText({text:s})}
async function halt(){
  const {tab}=await current();
  await chrome.storage.session.clear();
  await badge("");
  if(tab) await chrome.tabs.sendMessage(tab,{type:"stop"}).catch(()=>{});
}
function isBiliUrl(raw){
  try{
    const u=new URL(raw);
    if(u.origin!=="https://www.bilibili.com") return false;
    if(/^\/video\/BV[a-zA-Z0-9]{10}\/?$/.test(u.pathname)) return true;
    return /^\/list\/[^/]+\/?$/.test(u.pathname) && /^BV[a-zA-Z0-9]{10}$/.test(u.searchParams.get("bvid")||"");
  }catch{return false}
}
async function push(s,data){
  if(!data || data.error) throw Error(data?.error||"请先打开并播放 B 站视频，再刷新视频页。");
  const seq=s.seq+1;
  await set({seq});
  try{
    await request("tick",{...data,event:seq===1?"join":data.event,stream:s.stream,seq});
    await set({status:"已同步",last:Date.now(),bv:data.bv,page:data.page,title:data.title,position:data.position,paused:data.paused});await badge("ON");
    return {ok:true};
  }catch(e){
    if(/401|409/.test(e.message)){await halt();throw Error("授权失效或其他设备接管，请重新连接")}
    await set({status:"暂时离线，自动重试"});await badge("…");throw e;
  }
}
async function handle(m,sender){
  const s=await current();
  if(sender.tab && sender.url!==chrome.runtime.getURL("popup.html")){
    const valid=s.tab===sender.tab.id && sender.frameId===0 && isBiliUrl(sender.url||"");
    if(m.type==="resume")return {enabled:valid};
    if(!valid || m.type!=="tick" || m.data?.jpeg || m.data?.event==="frame")return {stop:true};
    return push(s,m.data);
  }
  if(sender.url!==chrome.runtime.getURL("popup.html"))return {error:"来源不允许"};
  if(m.type==="status"){
    const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
    return {...s,activeTabId:tab?.id,paired:!!(await chrome.storage.local.get("token")).token};
  }
  if(m.type==="pair"){
    const {token}=await request("pair",{code:m.code.trim()});
    await chrome.storage.local.set({token});return {ok:true};
  }
  if(m.type==="pause" || m.type==="disconnect"){
    await halt();
    try{await request(m.type)}
    finally{if(m.type==="disconnect")await chrome.storage.local.remove("token")}
    return {ok:true};
  }
  const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
  if(!isBiliUrl(tab?.url||""))throw Error("请先打开 B 站视频页或播放列表页");
  if(m.type==="start"){
    if(s.tab){await halt();await request("pause").catch(()=>{})}
    const state={tab:tab.id,stream:crypto.randomUUID(),seq:0};
    const data=await chrome.tabs.sendMessage(tab.id,{type:"start"}).catch(()=>null);
    if(!data)throw Error("请刷新 B 站页面，等播放器加载后再试");
    await set(state);return push(state,data);
  }
  if(m.type==="frame" && s.tab===tab.id)return push(s,await chrome.tabs.sendMessage(s.tab,{type:"frame"}));
  throw Error("请先同步当前标签页");
}
let chain=Promise.resolve(), generation=0, queued=0;
chrome.runtime.onMessage.addListener((m,sender,reply)=>{
  const tick=!!sender.tab && m.type==="tick";
  if(tick && queued>=(m.data?.event==="progress"?1:8)){reply({skipped:true});return false;}
  if(sender.url===chrome.runtime.getURL("popup.html") && ["pause","disconnect","start"].includes(m.type))generation++;
  const version=generation, created=Date.now();
  if(tick)queued++;
  chain=chain.then(()=>tick && (version!==generation || Date.now()-created>5000)
    ?{skipped:true}:handle(m,sender)).then(reply,e=>reply({error:e.message})).catch(()=>{})
    .finally(()=>{if(tick)queued--});
  return true;
});
chrome.tabs.onRemoved.addListener(id=>{
  chain=chain.then(async()=>{if((await current()).tab===id){await halt();await request("pause")}}).catch(()=>{});
});
chrome.tabs.onUpdated.addListener((id,info)=>{
  if(!info.url)return;
  chain=chain.then(async()=>{if((await current()).tab===id && !isBiliUrl(info.url)){await halt();await request("pause")}}).catch(()=>{});
});
chrome.commands.onCommand.addListener(cmd=>{
  if(cmd!=="share-frame")return;
  chain=chain.then(async()=>{
    const s=await current();
    const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
    if(!s.tab || s.tab!==tab?.id){
      if(tab?.id && isBiliUrl(tab.url||""))
        await chrome.tabs.sendMessage(tab.id,{type:"toast",text:"bilibili2LLM · 请先在扩展弹窗开启当前页同步"}).catch(()=>{});
      return;
    }
    try{
      const data=await chrome.tabs.sendMessage(s.tab,{type:"frame"});
      await push(s,data);
      await chrome.tabs.sendMessage(s.tab,{type:"toast",text:"bilibili2LLM · 已分享当前画面（5分钟有效）"}).catch(()=>{});
    }catch(e){
      await chrome.tabs.sendMessage(s.tab,{type:"toast",text:"bilibili2LLM · "+(e.message||"分享失败")}).catch(()=>{});
    }
  }).catch(()=>{});
});

