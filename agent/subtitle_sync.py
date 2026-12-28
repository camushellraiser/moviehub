"""Local, conservative SRT timing analysis. Never changes dialogue text."""
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

STEP = .1
MAX_SECONDS = 6 * 3600
STAMP = r"[0-9]{2,}:[0-9]{2}:[0-9]{2}[,.][0-9]{3}"
TIMING = re.compile(r"(?m)^(?P<start>"+STAMP+r")(?P<arrow>[ \t]+-->[ \t]+)(?P<end>"+STAMP+r")(?P<tail>[^\r\n]*)(?=\r?$)")

def seconds(s):
    h,m,v=s.replace(',','.').split(':')
    if int(m)>=60 or float(v)>=60: raise ValueError("Marca de tiempo inválida")
    return int(h)*3600+int(m)*60+float(v)

def stamp(t, separator=','):
    n=round(t*1000)
    if n<0: raise ValueError("Marca de tiempo negativa")
    h,n=divmod(n,3600000); m,n=divmod(n,60000); s,ms=divmod(n,1000)
    return f'{h:02}:{m:02}:{s:02}{separator}{ms:03}'

def decode(raw):
    if raw.startswith((b'\xff\xfe',b'\xfe\xff')): return raw.decode('utf-16'), 'utf-16'
    if raw.startswith(b'\xef\xbb\xbf'): return raw.decode('utf-8-sig'), 'utf-8-sig'
    try: return raw.decode('utf-8'), 'utf-8'
    except UnicodeDecodeError: return raw.decode('cp1252'), 'cp1252'

def cues(raw):
    text,_=decode(raw)
    intervals=[(seconds(m['start']),seconds(m['end'])) for m in TIMING.finditer(text)]
    # Do not silently leave malformed cues unmodified.
    if len(intervals)!=text.count('-->') or len(intervals)<10 or any(b<=a for a,b in intervals):
        raise ValueError("SRT incompleto o marcas de tiempo no válidas")
    if any(intervals[i][0]<intervals[i-1][0] for i in range(1,len(intervals))):
        raise ValueError("SRT con diálogos fuera de orden")
    return intervals

def retime(raw, offset, slope, duration):
    text,encoding=decode(raw)
    old=cues(raw)
    def change(m):
        a=seconds(m['start']); b=seconds(m['end'])
        x=a*(1+slope)+offset; y=b*(1+slope)+offset
        if x<0 or y>duration+.1 or y<=x: raise ValueError("La corrección excede la duración del video")
        return stamp(x,m['start'][-4])+m['arrow']+stamp(y,m['end'][-4])+m['tail']
    # Use span replacement (without normalizing line endings or dialogue).
    result=TIMING.sub(change,text).encode(encoding)
    if len(cues(result))!=len(old): raise ValueError("No se conservaron todos los diálogos")
    def dialogue(data): return TIMING.sub('<TIMING>',decode(data)[0])
    if dialogue(result)!=dialogue(raw): raise ValueError("El texto del subtítulo cambió")
    return result

def voice_activity(video, timeout=1800):
    """Read the primary audio only; no upload, no video decoding, no audio saved."""
    import numpy as np
    import webrtcvad
    ffmpeg=shutil.which('ffmpeg')
    if not ffmpeg:
        from imageio_ffmpeg import get_ffmpeg_exe
        ffmpeg=get_ffmpeg_exe()
    cmd=[ffmpeg,'-nostdin','-hide_banner','-loglevel','error','-i',str(video),
         '-vn','-sn','-dn','-ac','1','-ar','16000','-f','s16le','pipe:1']
    p=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    timer=threading.Timer(timeout,p.kill); timer.daemon=True;timer.start()
    vad=webrtcvad.Vad(2); values=[]; n=0; total=0
    try:
        while True:
            frame=p.stdout.read(640) # 20ms, signed 16-bit mono
            if len(frame)!=640: break
            n+=1;total+=bool(vad.is_speech(frame,16000))
            if n==5:
                values.append(total/5); n=total=0
                if len(values)>MAX_SECONDS/STEP: raise ValueError('Video excede límite de análisis')
        if p.wait()!=0: raise ValueError('No se pudo analizar el audio de la película')
    finally:
        timer.cancel()
        if p.poll() is None: p.kill()
        p.wait();p.stdout.close()
    if len(values)<600/STEP: raise ValueError('Audio insuficiente para verificar')
    return np.asarray(values,dtype=float)

def mask(intervals,n):
    import numpy as np
    bits=np.zeros(n)
    for a,b in intervals:
        lo=max(0,round(a/STEP));hi=min(n,round(b/STEP))
        if hi>lo: bits[lo:hi]=1
    return bits

def window_score(activity, sub, start, end, lag):
    import numpy as np
    x=sub[start:end]
    y=activity[start-lag:end+lag]
    if len(x)<1000 or len(y)!=len(x)+2*lag or not .04<x.mean()<.85:
        return None
    x=x-x.mean()
    norm=np.sqrt(np.sum(x*x))
    # Sliding Pearson correlation: avoid interpreting high speech occupancy as a match.
    raw=np.correlate(y,x,mode='valid')
    cs=np.r_[0,np.cumsum(y)]; cs2=np.r_[0,np.cumsum(y*y)]
    ss=cs[len(x):]-cs[:-len(x)]
    var=np.maximum(0,cs2[len(x):]-cs2[:-len(x)]-ss**2/len(x))
    scores=raw/np.maximum(1e-9,norm*np.sqrt(var))
    k=int(np.argmax(scores));best=float(scores[k])
    remote=scores.copy(); remote[max(0,k-15):k+16]=-1
    gap=best-float(remote.max())
    if best<.16 or gap<.025 or k in (0,len(scores)-1): return None
    return ((start+end)*STEP/2,(k-lag)*STEP,best,gap)

@dataclass(frozen=True)
class Assessment:
    status: str
    detail: str
    offset: float=0.
    slope: float=0.
    windows: int=0

def assess(activity,intervals):
    import numpy as np
    n=len(activity); lag=600 # ±60 seconds, no extrapolated repairs
    first=max(lag,round(intervals[0][0]/STEP))
    last=min(n-lag,round(max(b for _,b in intervals)/STEP))
    if last-first<2400: return Assessment('inconclusive','Diálogos insuficientes para comparar')
    sub=mask(intervals,n)
    hits=[]
    # Compare independent windows across the movie (not just one offset near the start).
    for a,b in zip(np.linspace(first,last,8,dtype=int)[:-1],np.linspace(first,last,8,dtype=int)[1:]):
        # Keep each correlation bounded, including long movies.
        c=(a+b)//2; half=min((b-a)//2,3000)
        hit=window_score(activity,sub,c-half,c+half,lag)
        if hit: hits.append(hit)
    if len(hits)<4 or hits[-1][0]-hits[0][0]<(last-first)*STEP*.45:
        return Assessment('inconclusive','Audio y subtítulos sin coincidencia suficientemente clara',windows=len(hits))
    t=np.array([x[0] for x in hits]); offsets=np.array([x[1] for x in hits])
    slope,offset=np.polyfit(t,offsets,1)
    err=np.abs(offsets-(t*slope+offset))
    extent=max(abs(offset+slope*first*STEP),abs(offset+slope*last*STEP))
    if np.max(err)>.9 or abs(slope)>.04:
        return Assessment('review','Desfase irregular o edición diferente; no se modifica',windows=len(hits))
    if extent<=.8 and np.max(abs(offsets))<=1.2:
        return Assessment('aligned','Sin desfase significativo detectado',windows=len(hits))
    return Assessment('shift',f'Desfase estimado {offset:+.1f} s; deriva {slope*3600:+.1f} s/h',float(offset),float(slope),len(hits))

def analyze(video,raw,repair=False):
    activity=voice_activity(video)
    result=assess(activity,cues(raw))
    if not repair or result.status!='shift': return result,None
    try:
        corrected=retime(raw,result.offset,result.slope,len(activity)*STEP)
        check=assess(activity,cues(corrected))
        if check.status!='aligned':
            return Assessment('review','La corrección propuesta no superó la segunda comprobación'),None
    except ValueError as e:
        return Assessment('review',str(e)),None
    return Assessment('corrected',result.detail+' · segunda comprobación superada',windows=check.windows),corrected

def atomic_bytes(path,raw):
    path=Path(path)
    fd,tmp=tempfile.mkstemp(prefix='.'+path.name+'.',suffix='.tmp',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as out: out.write(raw);out.flush();os.fsync(out.fileno())
        os.replace(tmp,path)
    finally: Path(tmp).unlink(missing_ok=True)

def replace_verified(path,original,corrected,backup_dir):
    path=Path(path);backup_dir=Path(backup_dir)
    if path.is_symlink() or not path.is_file() or path.read_bytes()!=original:
        raise ValueError('El SRT cambió durante el análisis')
    backup_dir.mkdir(parents=True,exist_ok=True)
    backup=backup_dir/(hashlib.sha256(original).hexdigest()+'.srt')
    if not backup.exists(): atomic_bytes(backup,original)
    if backup.read_bytes()!=original: raise ValueError('Respaldo no verificado')
    if path.read_bytes()!=original: raise ValueError('El SRT cambió antes de aplicar la corrección')
    atomic_bytes(path,corrected)
    if path.read_bytes()!=corrected: raise ValueError('No se confirmó la corrección')
    return backup
