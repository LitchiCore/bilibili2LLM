"""Offline process launched by systemd; input is bounded JSON over a local socket."""
import base64,csv,io,json,os,sys,time
from pathlib import Path
import numpy as np
from PIL import Image,ImageDraw,ImageFont
ROOT=Path(__file__).resolve().parent/"sense-models"
RATE=16000

def ocr(data):
    import cv2
    from rapidocr import RapidOCR
    cv2.setNumThreads(1)
    engine=RapidOCR(params={"Global.use_cls":False,"EngineConfig.onnxruntime.use_cuda":True,
        "EngineConfig.onnxruntime.intra_op_num_threads":2,"EngineConfig.onnxruntime.inter_op_num_threads":1})
    rows=[]
    for stamp,encoded in data["frames"]:
        buf=np.frombuffer(base64.b64decode(encoded),dtype=np.uint8)
        img=cv2.imdecode(buf,cv2.IMREAD_COLOR)
        if img is None or img.size>12_000_000: raise ValueError("frame")
        height,width=img.shape[:2]
        r=engine(img)
        for text,box,conf in zip(r.txts or [],r.boxes if r.boxes is not None else [],r.scores or []):
            if not text.strip():continue
            rect=[float(box[:,0].min()/width),float(box[:,1].min()/height),
                  float(box[:,0].max()/width),float(box[:,1].max()/height)]
            rows.append(dict(t=stamp,text=text[:500],box=[round(max(0,min(1,x)),5) for x in rect],confidence=round(float(conf),4)))
    providers=engine.text_det.session.session.get_providers()
    return dict(rows=rows,providers=providers,engine="PP-OCRv6",frames=len(data["frames"]))

def speakers(x,offset):
    import sherpa_onnx as s
    cfg=s.OfflineSpeakerDiarizationConfig(
        segmentation=s.OfflineSpeakerSegmentationModelConfig(
            pyannote=s.OfflineSpeakerSegmentationPyannoteModelConfig(model=str(ROOT/"segmentation.onnx")),num_threads=2),
        embedding=s.SpeakerEmbeddingExtractorConfig(model=str(ROOT/"speaker.onnx"),num_threads=2),
        clustering=s.FastClusteringConfig(num_clusters=-1,threshold=.52),min_duration_on=.27,min_duration_off=.4)
    obj=s.OfflineSpeakerDiarization(cfg)
    return [dict(t=round(offset+a.start,3),end=round(offset+min(len(x)/RATE,a.end),3),speaker=f"S{a.speaker+1}")
            for a in obj.process(x).sort_by_start_time() if a.start<len(x)/RATE]

def events(x,offset):
    import onnxruntime as ort
    cfg=ort.SessionOptions()
    cfg.intra_op_num_threads=2
    cfg.inter_op_num_threads=1
    model=ort.InferenceSession(str(ROOT/"yamnet.onnx"),sess_options=cfg,providers=["CPUExecutionProvider"])
    with (ROOT/"yamnet_class_map.csv").open() as f:
        labels=[row["display_name"] for row in csv.DictReader(f)]
    rows={}
    for k in range(0,len(x),RATE*12):
        block=x[k:k+RATE*12]
        if len(block)<RATE:block=np.pad(block,(0,RATE-len(block)))
        scores=model.run(["output_0"],{"waveform":block})[0]
        for j,score in enumerate(scores):
            t=round(offset+k/RATE+.48*j,3)
            until=round(min(t+.96,offset+len(x)/RATE),3)
            if until<=t: continue
            for i in np.argsort(score)[-4:]:
                if score[i]<.12:continue
                name=labels[i]
                seen=rows.setdefault(name,[])
                val=round(float(score[i]),3)
                if seen and seen[-1]["end"]>=t:
                    seen[-1].update(end=until,score=max(val,seen[-1]["score"]))
                else:seen.append(dict(t=t,end=until,text=name,score=val))
    return sorted([e for group in rows.values() for e in group],key=lambda e:e["t"])

def chart(x,offset,f0,vol):
    from scipy.signal import stft
    # Bound the image width before color mapping.
    freq,t,z=stft(x,RATE,nperseg=512,noverlap=352)
    db=20*np.log10(np.maximum(np.abs(z),1e-6))
    img=Image.fromarray(np.uint8(np.clip((db[::-1]+85)*3.4,0,255))).resize((1100,260))
    a=np.array(img,dtype=float)/255
    color=np.stack((a**1.4,np.minimum(1,a**2*1.2),.16+.75*np.sin(a*2.7)),axis=2)
    canvas=Image.new("RGB",(1210,602),"#101927")
    canvas.paste(Image.fromarray(np.uint8(255*color)),(82,52))
    pen=ImageDraw.Draw(canvas)
    font=ImageFont.load_default(size=17)
    def label(x,y,text):pen.text((x,y),text,fill="#e0e7f3",font=font)
    label(80,15,"Spectrogram (0-8 kHz)   |   brighter = louder    |    time in video seconds")
    for i in range(5):label(12,42+65*i,f"{8-2*i} k")
    for seq,low,high,y,color,title in [(f0,60,500,355,"#f8bd55","F0 Hz"),(vol,-75,0,470,"#65dbbe","dBFS")]:
        label(8,y+30,title)
        prev=None
        for i,val in enumerate(seq):
            if not np.isfinite(val) or val<low:prev=None;continue
            pt=(82+i*1100/len(seq),y+85-85*min(1,(val-low)/(high-low)))
            if prev:pen.line([prev,pt],fill=color,width=2)
            prev=pt
        label(12,y-4,str(high));label(12,y+72,str(low))
    for i in range(11):
        px=82+110*i
        pen.line((px,314,px,323),fill="white")
        label(px-27,565,f"{offset+len(x)/RATE*i/10:.1f}")
    buf=io.BytesIO()
    canvas.save(buf,"PNG")
    return base64.b64encode(buf.getvalue()).decode()

def acoustics(data):
    import parselmouth
    x=np.frombuffer(base64.b64decode(data["pcm"]),dtype="<i2").astype("float32")/32768
    start=data["start"]
    if len(x)<1600 or len(x)>RATE*121: raise ValueError("sample count")
    pitch=parselmouth.Sound(x,sampling_frequency=RATE).to_pitch(time_step=.01,pitch_floor=60,pitch_ceiling=500)
    f=pitch.selected_array['frequency']
    ts=pitch.xs()
    vol=10*np.log10(np.maximum(1e-10,np.mean(x[:len(x)//320*320].reshape(-1,320)**2,axis=1)))
    series=[]
    for k in range(0,len(vol),25):
        t=k*.02
        hz=f[(ts>=t)&(ts<t+.5)&(f>0)]
        series.append(dict(t=round(start+t,3),f0_hz=round(float(np.median(hz)),1) if len(hz) else None,
                           dbfs=round(float(10*np.log10(np.mean(10**(vol[k:k+25]/10)))),1)))
    quiet=vol<min(-35,float(np.percentile(vol,85))-20)
    edges=np.flatnonzero(np.diff(np.r_[False,quiet,False])).reshape(-1,2)
    result=dict(features=series,low_energy_intervals=[[round(start+i*.02,3),round(start+j*.02,3)] for i,j in edges if j-i>=12],
        caution="F0 为混合音频估计，低能量不等于无人说话；事件和说话人是模型推测，编号只在本段有效，不推断情绪或身份。")
    if data.get("events"):result["events"]=events(x,start)
    if data.get("speakers"):result["speakers"]=speakers(x,start)
    if data.get("chart"):result["chart"]=chart(x,start,f,vol)
    return result

if __name__=="__main__":
    payload=json.loads(sys.stdin.buffer.read(32000001))
    now=time.monotonic()
    # Keep library diagnostics away from the socket.
    with os.fdopen(os.dup(1),"wb") as response:
        os.dup2(2,1)
        from gpu_usage import monitor
        import threading
        done=threading.Event()
        usage=[]
        if payload["op"] in ("ocr","music"):threading.Thread(target=monitor,args=(done,usage),daemon=True).start()
        if payload["op"]=="music":
            import music
            result=music.analyze(payload)
        else:result=ocr(payload) if payload["op"]=="ocr" else acoustics(payload)
        done.set()
        if payload["op"] in ("ocr","music"):result["gpu_peak_mib"]=max(usage,default=None)
        result["compute_seconds"]=round(time.monotonic()-now,3)
        response.write(json.dumps(result,ensure_ascii=False,allow_nan=False).encode())

