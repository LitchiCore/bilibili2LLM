"""Bounded DASH range reads. FFmpeg only receives local fMP4 files."""
from bisect import bisect_right
from hashlib import sha256
import re
import struct
import time
from urllib.parse import urlsplit
import httpx

class RangeError(ValueError):
    pass

class BudgetExceeded(RangeError):
    pass

def index(buf,total):
    """Return init segment, fragment start times and byte offsets with an end sentinel."""
    pos=0
    while pos+8<=len(buf):
        size,tag=struct.unpack_from(">I4s",buf,pos)
        if size<8 or pos+size>len(buf):break
        if tag==b"sidx":
            if pos<8 or size<32:break
            version=buf[pos+8]
            scale=struct.unpack_from(">I",buf,pos+16)[0]
            if version not in (0,1) or not scale:break
            end=pos+size
            j=pos+(36 if version else 28)
            if j+4>end:break
            tick,skip=struct.unpack_from(">QQ" if version else ">II",buf,pos+20)
            count=struct.unpack_from(">H",buf,j+2)[0]
            j+=4
            if not count or j+12*count>end:break
            times,offsets=[tick/scale],[end+skip]
            for size,duration,_ in struct.iter_unpack(">III",buf[j:j+12*count]):
                if not 0<size<2**31 or not duration or offsets[-1]+size>total:
                    raise RangeError("invalid fragment")
                tick+=duration
                times.append(tick/scale)
                offsets.append(offsets[-1]+size)
            return buf[:pos],times,offsets
        pos+=size
    raise RangeError("missing or unsupported index")

class Track:
    def __init__(self,folder,name,urls,limit,start,stop,headers,hits,account_bytes):
        self.folder,self.name,self.urls=folder,name,list(urls)
        self.limit,self.start,self.stop=limit,start,stop
        self.headers,self.hits,self.account_bytes=headers,hits,account_bytes
        self.deadline=time.monotonic()+30
        self.indices={}
        self.windows={}

    def exists(self):
        return bool(self.urls)

    def read(self,url,lo,hi,total=None):
        remaining=self.deadline-time.monotonic()
        if remaining<=0:raise httpx.ReadTimeout("range timeout")
        headers=dict(self.headers,Range=f"bytes={lo}-{hi-1}",**{"Accept-Encoding":"identity"})
        with httpx.stream("GET",url,headers=headers,timeout=min(5,remaining),
                          trust_env=False,follow_redirects=False) as r:
            match=re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)",r.headers.get("content-range",""))
            if r.status_code!=206 or not match:raise RangeError("range unsupported")
            a,b,n=map(int,match.groups())
            if a!=lo or b+1!=min(hi,n) or (total is not None and n!=total):
                raise RangeError("range mismatch")
            data=bytearray()
            for chunk in r.iter_raw():
                self.limit-=len(chunk)
                self.account_bytes(len(chunk))
                if self.limit<0:raise BudgetExceeded()
                if len(data)+len(chunk)>hi-lo:raise RangeError("oversize")
                if time.monotonic()>self.deadline:raise httpx.ReadTimeout("range timeout")
                data.extend(chunk)
            if len(data)!=b-a+1:raise RangeError("short range")
            return data,n

    def local(self,t,span):
        if self.stop-self.start<=180:
            left,right=self.start,self.stop
        else:
            left,right=t,min(self.stop,t+max(.2,span))
        key=(left,right)
        if key in self.windows:
            path,origin=self.windows[key]
            return path,max(0,t-origin)
        for candidate,_ in list(self.urls):
            url=candidate.replace("http://","https://",1) if candidate.startswith("http://") else candidate
            try:
                if url not in self.indices:
                    head,total=self.read(url,0,262144)
                    self.indices[url]=(*index(head,total),total)
                init,times,offsets,total=self.indices[url]
                first=max(0,bisect_right(times,left)-2)
                last=min(len(times)-1,bisect_right(times,right)+1)
                if first>=last:raise RangeError("outside index")
                lo,hi=offsets[first],offsets[last]
                signature=sha256(init+str((urlsplit(url).path,total,lo,hi)).encode()).hexdigest()[:24]
                path=self.folder/f"{self.name}-{signature}.m4s"
                if path.exists() and path.stat().st_size==len(init)+hi-lo:
                    self.hits.add(self.name)
                else:
                    if hi-lo>self.limit:raise BudgetExceeded()
                    data,_=self.read(url,lo,hi,total)
                    tmp=path.with_suffix(".part")
                    with tmp.open("wb") as f:
                        f.write(init)
                        f.write(data)
                    tmp.replace(path)
                self.windows[key]=(path,times[first])
                return path,max(0,t-times[first])
            except BudgetExceeded:raise
            except (RangeError,httpx.HTTPError):
                self.urls.pop(0)
        raise RangeError("no usable representation")

def local(path,t,span):
    return path.local(t,span) if isinstance(path,Track) else (path,t)
