const $=id=>document.getElementById(id);
let latest=null;
function fmt(sec){
 const t=Math.max(0,Math.floor(sec||0)),h=Math.floor(t/3600),m=Math.floor((t%3600)/60),s=t%60;
 return (h?h+":"+String(m).padStart(2,"0"):m)+":"+String(s).padStart(2,"0");
}
async function refresh(){
 const s=await chrome.runtime.sendMessage({type:"status"});
 latest=s;
 $("setup").hidden=s.paired;$("actions").hidden=!s.paired;
 $("state").textContent=!s.paired?"未配对":!s.tab?"已配对 · 暂停同步":(s.last && Date.now()-s.last>12000?"等待视频或网络恢复":s.status||"连接中");
 const active=s.tab && s.bv;
 $("detail").hidden=!active;
 $("copy").hidden=!active;
 if(active){
  const where=s.tab===s.activeTabId?"当前页":"其他标签页";
  $("detail").textContent=`[${where}] ${s.title||s.bv} · ${fmt(s.position)}${s.paused?" (已暂停)":""}`;
 }
}
$("copy").onclick=async()=>{
 if(!latest?.bv)return;
 const t=Math.max(0,Math.floor(latest.position||0));
 const part=latest.page>1?`p=${latest.page}&`:"";
 await navigator.clipboard.writeText(`https://www.bilibili.com/video/${latest.bv}?${part}t=${t}`);
 $("msg").textContent=`已复制 ${fmt(t)} 链接，可直接发给 ChatGPT`;
};
for(const b of document.querySelectorAll("button"))if(b.id!=="copy")b.onclick=async()=>{
 b.disabled=true;
 try{
 const r=await chrome.runtime.sendMessage({type:b.id,code:$("code").value});
 $("code").value="";
 $("msg").textContent=r.error||(b.id==="frame"?"已分享一帧（5 分钟内有效）":b.id==="start"?"同步已启用":"操作成功");
 await refresh();
 }finally{b.disabled=false}
};
refresh();
