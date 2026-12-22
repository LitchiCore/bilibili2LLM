import tkinter as tk
import base64, io
from PIL import Image, ImageTk
import threading, subprocess, re, queue, sys
from tkinter import simpledialog
root=tk.Tk()
root.title("bilibili2LLM · B站登录")
root.attributes("-topmost",True)
status=tk.Label(root,text="正在通过 SSH 获取 B 站登录码…",font=("Microsoft YaHei",13),padx=20,pady=16)
status.pack()
label=tk.Label(root)
label.pack()
events=queue.Queue()
account=sys.argv[2] if len(sys.argv)==3 else "owner"
if account not in ("owner","assistant","assistant-card"):raise SystemExit("Invalid account")
root.title(f"bilibili2LLM · {account}")
target=sys.argv[1] if len(sys.argv)>=2 else simpledialog.askstring("SSH","SSH host alias",parent=root)
if not target or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*",target):
    root.destroy()
    raise SystemExit("An SSH host alias is required")
def login(pw):
    command="sudo -Skp '' -u vision-media "
    if account=="assistant-card":
        command+="env PYTHONPATH=/opt/bilibili2LLM/.card-login-libs /opt/bilibili2LLM/.venv/bin/python -B /opt/bilibili2LLM/card_login.py"
    else:
        command+="/opt/bilibili2LLM/.venv/bin/python /opt/bilibili2LLM/bili_login.py --account "+account
    p=subprocess.Popen(["ssh","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes",target,command],stdin=subprocess.PIPE,stdout=subprocess.PIPE,creationflags=subprocess.CREATE_NO_WINDOW)
    p.stdin.write((pw+"\n").encode())
    p.stdin.close()
    del pw
    for line in p.stdout: events.put(line.strip().decode())
    if p.wait(): events.put("failed")
def tick():
    while not events.empty():
        s=events.get()
        if s=="rejected":s="failed"
        if s=="Assistant app login OK":s="ok"
        if s in ("ok","failed","confirm"):
            status.config(text={"ok":"已登录，服务端会话已保存","failed":"未完成，请重新打开登录程序","confirm":f"请在手机上确认登录 {target}"}[s])
            if s!="confirm":
                label.config(image="")
                if s=="ok": root.after(4000,root.destroy)
        else:
            img=Image.open(io.BytesIO(base64.b64decode(s))).convert("RGB")
            label.image=ImageTk.PhotoImage(img.resize((img.width*2,img.height*2),Image.Resampling.NEAREST))
            root.title(f"bilibili2LLM · {account} · 新二维码")
            label.config(image=label.image)
            status.config(text="请用助手账号扫码确认 TV 端登录，仅用于视频卡片" if account=="assistant-card" else f"用哔哩哔哩 App 扫码登录 {target} · {account}")
    root.after(300,tick)
def safe_login(password):
    try: login(password)
    except Exception: events.put("failed")
password=simpledialog.askstring("sudo",f"{target} 的 sudo 密码（免密时留空）",parent=root,show="*")
if password is None:
    root.destroy()
    raise SystemExit
threading.Thread(target=safe_login,args=(password,),daemon=True).start()
del password
tick()
root.mainloop()
