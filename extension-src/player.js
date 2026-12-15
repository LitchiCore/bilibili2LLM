(() => {
  let player, timer, lastKey, enabled=false;
  const events=["play","pause","seeking","seeked","ratechange","ended","waiting","playing"];
  function find() {
    return [...document.querySelectorAll('#bilibili-player video, .bpx-player-container video, video')]
      .filter(v=>v.isConnected && v.clientWidth>100 && v.readyState>0)
      .sort((a,b)=>b.clientWidth*b.clientHeight-a.clientWidth*a.clientHeight)[0];
  }
  function parseVideo() {
    const u=new URL(location.href);
    const m=u.pathname.match(/^\/video\/(BV[a-zA-Z0-9]{10})\/?$/);
    if(m) return {bv:m[1],page:Number(u.searchParams.get("p")||1)};
    if(/^\/list\/[^/]+\/?$/.test(u.pathname)){
      const bv=u.searchParams.get("bvid")||"";
      if(/^BV[a-zA-Z0-9]{10}$/.test(bv)) return {bv,page:Number(u.searchParams.get("p")||1)};
    }
    return null;
  }
  function toast(text) {
    let el=document.getElementById("bilibili2LLM-toast");
    if(el) el.remove();
    el=document.createElement("div");
    el.id="bilibili2LLM-toast";
    el.textContent=text;
    Object.assign(el.style,{position:"fixed",right:"20px",bottom:"24px",zIndex:2147483647,
      padding:"9px 14px",borderRadius:"8px",background:"rgba(17,25,38,.92)",color:"#82e8cc",
      font:"600 13px/1.4 system-ui",boxShadow:"0 4px 16px rgba(0,0,0,.35)",pointerEvents:"none"});
    (document.body||document.documentElement).appendChild(el);
    setTimeout(()=>el.remove(),2200);
  }
  function encodeFrame() {
    const canvas=document.createElement("canvas");
    for(const maxEdge of [1280,960]){
      const scale=Math.min(1,maxEdge/player.videoWidth,(maxEdge===1280?1080:540)/player.videoHeight);
      canvas.width=Math.max(1,Math.round(player.videoWidth*scale));
      canvas.height=Math.max(1,Math.round(player.videoHeight*scale));
      canvas.getContext("2d").drawImage(player,0,0,canvas.width,canvas.height);
      for(const q of maxEdge===1280?[0.75,0.58,0.42]:[0.55,0.4]){
        const jpeg=canvas.toDataURL("image/jpeg",q).split(",")[1];
        if(jpeg && jpeg.length<=480000) return jpeg;
      }
    }
    throw Error("画面过大或暂不可读");
  }
  function snapshot(event) {
    const info=parseVideo();
    if(!info || !player || !Number.isFinite(player.currentTime)) return null;
    const {bv,page}=info;
    const key=bv+"-"+page;
    if(lastKey && key!==lastKey && event!=="frame") event="switch";
    lastKey=key;
    const result={bv,page,title:(document.querySelector("h1.video-title,h1")?.textContent||document.title).trim().slice(0,220),
      position:+player.currentTime.toFixed(3),paused:player.paused,rate:player.playbackRate,event};
    if(event==="frame") result.jpeg=encodeFrame();
    return result;
  }
  document.addEventListener("visibilitychange",()=>{if(enabled)send("progress")});
  window.addEventListener("online",()=>{if(enabled)send("progress")});
  function eventHandler(e){ send(e.type); }
  function scan(){
    const v=find();
    if(player!==v){
      events.forEach(k=>player?.removeEventListener(k,eventHandler));
      player=v;
      events.forEach(k=>player?.addEventListener(k,eventHandler));
    }
  }
  async function send(event){
    if(!enabled) return;
    scan();
    const data=snapshot(event);
    if(!data)return;
    try {const res=await chrome.runtime.sendMessage({type:"tick",data});
      if(res?.stop) stop();
    } catch { stop(); }
  }
  function stop(){enabled=false;clearInterval(timer);events.forEach(k=>player?.removeEventListener(k,eventHandler));player=null;}
  function start(){stop();enabled=true;scan();timer=setInterval(()=>send("progress"),2000);}
  chrome.runtime.onMessage.addListener((msg,_,respond)=>{
    if(msg.type==="toast"){toast(msg.text||"");respond(true);return}
    if(msg.type==="stop"){stop();respond(true);return}
    if(msg.type==="start")start();
    if(!enabled){respond(null);return}
    scan();
    try{respond(snapshot(msg.type==="frame"?"frame":"progress"))}
    catch{respond({error:"播放器禁止读取画面或尚未加载。未上传截图。"})}
  });
  chrome.runtime.sendMessage({type:"resume"}).then(r=>{if(r?.enabled){start();send("progress")}}).catch(()=>{});
})();
