"""Local HTDemucs and RMVPE inference on bounded audio. No stem leaves the job."""
import base64,time
from pathlib import Path
import numpy as np
from scipy import signal,ndimage,fft
ROOT=Path(__file__).resolve().parent/"sense-models"
SR=44100
LEN=343980
def model(name):
    import onnxruntime as ort
    cfg=ort.SessionOptions()
    cfg.intra_op_num_threads=2
    cfg.inter_op_num_threads=1
    return ort.InferenceSession(str(ROOT/(name+".onnx")),sess_options=cfg,
        providers=[("CUDAExecutionProvider",{"arena_extend_strategy":"kSameAsRequested","cudnn_conv_algo_search":"HEURISTIC"}),"CPUExecutionProvider"])

def windows(x,n,hop):
    return np.lib.stride_tricks.sliding_window_view(x,n,axis=-1)[...,::hop,:]

def demix(x,session):
    # Complex stereo channels in L-real,L-imag,R-real,R-imag order.
    win=signal.windows.hann(4096,sym=False).astype("f")
    padded=np.pad(x,((0,0),(1536,1536+336*1024-LEN)),mode="reflect")
    z=fft.rfft(windows(padded,4096,1024)*win,axis=-1,norm="ortho")[...,:2048].swapaxes(-1,-2)
    mag=np.stack([z.real,z.imag],axis=1).reshape(1,4,2048,336)
    xt,xs=session.run(["xt","xs"],{"mix":x[None],"mag":np.ascontiguousarray(mag)})
    # Only drums and vocal stems are needed. Invert the frequency branch by overlap-add.
    xs=xs[0,[0,3]]
    z=(xs[:,::2]+1j*xs[:,1::2]).swapaxes(-1,-2)
    frames=fft.irfft(z,n=4096,norm="ortho")*win
    wave=np.zeros((2,2,padded.shape[-1]),dtype="f")
    norm=np.zeros(padded.shape[-1],dtype="f")
    for j in range(336):
        sl=slice(j*1024,j*1024+4096)
        wave[...,sl]+=frames[:,:,j,:]
        norm[sl]+=win**2
    wave=wave[...,1536:1536+LEN]/norm[1536:1536+LEN]
    return (xt[0,[0,3]]+wave).mean(axis=1)

def stems(x):
    net=model("demucs")
    n=x.shape[-1]
    accum=np.zeros((2,n),dtype="f")
    weight=np.zeros(n,dtype="f")
    window=np.maximum(.001,signal.windows.tukey(LEN,.35)).astype("f")
    for k in range(0,n,int(LEN*.75)):
        size=min(n-k,LEN)
        part=np.pad(x[:,k:k+size],((0,0),(0,LEN-size)))
        accum[:,k:k+size]+=demix(part,net)[:,:size]*window[:size]
        weight[k:k+size]+=window[:size]
        if k+size>=n:break
    return accum/weight,net.get_providers()[0]

def melody(vocal):
    x=signal.resample_poly(vocal,160,441)
    w=signal.windows.hann(1024,sym=False).astype("f")
    spectrum=np.abs(fft.rfft(windows(np.pad(x,512,mode="reflect"),1024,160)*w))
    edges=700*(np.geomspace(1+30/700,1+8000/700,130)-1)
    freq=fft.rfftfreq(1024,1/16000)
    slopes=(freq[None,:]-edges[:,None])
    steps=np.diff(edges)[:,None]
    filters=np.maximum(0,np.minimum(slopes[:-2]/steps[:-1],-slopes[2:]/steps[1:]))
    filters*=2/(edges[2:]-edges[:-2])[:,None]
    mel=np.log(np.maximum(1e-5,filters.astype("f")@spectrum.T))
    n=mel.shape[1]
    net=model("rmvpe")
    pred=net.run(None,{"input":np.pad(mel,((0,0),(0,(-n)%32)))[None]})[0][0,:n]
    peak=pred.max(axis=1)
    indices=pred.argmax(axis=1)[:,None]+np.arange(-4,5)
    local=np.take_along_axis(pred,indices.clip(0,359),axis=1)*((indices>=0)&(indices<360))
    cents=1997.3794084376191+20*(indices*local).sum(axis=1)/np.maximum(local.sum(axis=1),1e-8)
    hz=10*2**(cents/1200)
    rms=np.sqrt(np.mean(windows(np.pad(x,256),512,160)**2,axis=1))
    hz[(peak<.05)|(rms<max(.0008,np.percentile(rms,90)*.035))]=0
    return hz,peak,net.get_providers()[0]

def notes(hz,peak,offset,duration):
    pitch=np.where(hz>0,69+12*np.log2(np.maximum(hz,1)/440),0)
    pitch=ndimage.median_filter(pitch,7)
    labels=np.rint(pitch).astype(int)
    names="C C# D D# E F F# G G# A A# B".split()
    edges=np.r_[0,1+np.flatnonzero(np.diff(labels)),len(labels)]
    out=[]
    for i,j in zip(edges,edges[1:]):
        key=int(labels[i])
        if key<=0 or j-i<8:continue
        a=round(offset+i/100,3)
        b=round(offset+min(duration,j/100),3)
        if b<=a:continue
        if out and key==out[-1]["midi"] and a-out[-1]["end"]<=.061:
            out[-1]["end"]=b
            continue
        out.append(dict(t=a,end=b,midi=key,note=names[key%12]+str(key//12-1),
            hz=round(float(440*2**((np.median(pitch[i:j])-69)/12)),2),salience=round(float(np.median(peak[i:j])),3)))
    return out

def beats(x,offset):
    # 10 ms positive spectral flux, autocorrelation tempo, locally aligned pulse grid.
    if len(x)<SR*3 or np.std(x)<.0001:return None,[]
    spec=np.log1p(np.abs(fft.rfft(windows(x,2048,441)*signal.windows.hann(2048)))*10)
    flux=np.maximum(0,np.diff(spec,axis=0)).mean(axis=1)
    flux=np.maximum(0,flux-ndimage.median_filter(flux,21))
    if flux.max()<1e-5:return None,[]
    ac=signal.correlate(flux,flux,mode="full",method="fft")[len(flux)-1:]
    lags=np.arange(30,101)
    values=ac[lags]/ac[0]*np.exp(-.5*(np.log2(50/lags)/.75)**2)
    if values.max()<.085:return None,[]
    lag=int(lags[values.argmax()])
    phase=int(np.argmax([flux[i::lag].sum() for i in range(lag)]))
    locs=[]
    for center in range(phase,len(flux),lag):
        a=max(0,center-6)
        b=min(len(flux),center+7)
        j=a+int(flux[a:b].argmax())
        if flux[j]>=.06*flux.max():locs.append(j)
    if len(locs)<4:return None,[]
    return round(6000/lag,2),[round(offset+i*.01+1024/SR,3) for i in locs]

def analyze(data):
    x=np.frombuffer(base64.b64decode(data["pcm"]),dtype="<i2").reshape(-1,2).T.astype("f")/32768
    if not SR//2<=x.shape[1]<=SR*31:raise ValueError("music duration")
    start=data["start"]
    duration=x.shape[1]/SR
    (drums,vocal),demucs=stems(x)
    hz,peak,rmvpe=melody(vocal)
    bpm,times=beats(drums,start)
    source="drums"
    if not times:
        bpm,times=beats(x.mean(axis=0),start)
        source="mix"
    return dict(engines={"HTDemucs":demucs,"RMVPE":rmvpe},bpm=bpm,beats=times,beat_source=source,
        notes=notes(hz,peak,start,duration),vocal_dbfs=round(float(20*np.log10(max(1e-7,np.std(vocal)))),1),
        caution="音符为分离人声的单音估计，A4=440Hz；salience 为模型响应。说话、伴奏泄漏、颤音可能误检，节拍有半倍/倍速歧义。不代表完整乐谱、和弦或小节重拍。")

