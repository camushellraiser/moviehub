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

def window_score(activity, sub, start, end, lag, *, min_bins=1000, min_score=.16, min_gap=.025, exclusion=15):
    import numpy as np
    x=sub[start:end]
    y=activity[start-lag:end+lag]
    if len(x)<min_bins or len(y)!=len(x)+2*lag or not .04<x.mean()<.85:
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
    remote=scores.copy(); remote[max(0,k-exclusion):k+exclusion+1]=-1
    gap=best-float(remote.max())
    if best<min_score or gap<min_gap or k in (0,len(scores)-1): return None
    return ((start+end)*STEP/2,(k-lag)*STEP,best,gap)

@dataclass(frozen=True)
class Assessment:
    status: str
    detail: str
    offset: float=0.
    slope: float=0.
    windows: int=0
    local_offsets: tuple=()

def assess_global(activity,intervals):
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
    if extent<=.30 and np.max(abs(offsets))<=.55:
        return Assessment('aligned','Sin desfase significativo detectado',windows=len(hits))
    return Assessment('shift',f'Desfase estimado {offset:+.1f} s; deriva {slope*3600:+.1f} s/h',float(offset),float(slope),len(hits))

# Detailed analysis uses the same single pass of decoded audio. No model or network.
# Voice timing is evidence, not a transcript; never claim textual correctness.
LOCAL_LAG=120       # +/-12 seconds, 100 ms resolution
LOCAL_WIDTH=300     # 30-second windows
LOCAL_STRIDE=150    # overlap by half
LOCAL_THRESHOLD=.45

@dataclass(frozen=True)
class LocalAudit:
    windows: int
    attempted: int
    measured: int
    total: int
    weak: tuple
    displaced: tuple
    gaps: tuple
    hits: tuple
    suspect: tuple

def short_time(t):
    t=max(0,int(t))
    return f'{t//3600:02}:{t%3600//60:02}:{t%60:02}'

def local_audit(activity, intervals):
    import numpy as np
    n=len(activity);sub=mask(intervals,n);lag=LOCAL_LAG
    first=max(lag,round(intervals[0][0]/STEP));last=min(n-lag,round(max(b for _,b in intervals)/STEP))
    hits=[];attempted=0
    for start in range(first,last-180+1,LOCAL_STRIDE):
        end=min(start+LOCAL_WIDTH,last)
        # Silence-only windows are not evidence of a timing match.
        if not .05<sub[start:end].mean()<.85: continue
        attempted+=1
        hit=window_score(activity,sub,start,end,lag,min_bins=180,min_score=.24,min_gap=.045,exclusion=7)
        if hit: hits.append(hit)
    # Evidence per subtitle block, including isolated errors which a global fit averages away.
    cs=np.r_[0.,np.cumsum(activity)]
    arr=np.asarray(intervals,dtype=float)
    lo=np.clip(np.rint(arr[:,0]/STEP).astype(int),0,n)
    hi=np.clip(np.rint(arr[:,1]/STEP).astype(int),0,n)
    width=hi-lo;eligible=(width>=6)&(width<=120)&(lo>=0)&(hi<=n)
    ids=np.flatnonzero(eligible);l=lo[ids];h=hi[ids];w=width[ids]
    if len(ids):
        baseline=(cs[h]-cs[l])/w
        moves=np.arange(-40,41,2)
        L=l[:,None]+moves;H=h[:,None]+moves
        valid=(L>=0)&(H<=n)
        nearby=(cs[np.clip(H,0,n)]-cs[np.clip(L,0,n)])/w[:,None]
        nearby=np.where(valid,nearby,-1)
        best=nearby.max(axis=1);offset=moves[np.argmax(nearby,axis=1)]*STEP
        displaced=tuple((float(arr[i,0]),float(d),float(x),float(y)) for i,d,x,y in zip(ids,offset,baseline,best)
                        if x<.28 and y>=.60 and y-x>=.35 and abs(d)>=.6)
        weak=tuple(float(arr[i,0]) for i,x,y in zip(ids,baseline,best) if x<.15 and y<.40)
    else: displaced=();weak=()
    # Speech in longer unsubtitled interior intervals: possible omissions, not proof.
    gaps=[]
    end=intervals[0][1]
    for a,b in intervals[1:]:
        if a-end>=3.2:
            l=max(0,round((end+.7)/STEP));h=min(n,round((a-.7)/STEP))
            if h-l>=12:
                words=cs[l+12:h+1]-cs[l:h-11]
                if len(words) and float(words.max())>=10.8:
                    k=int(words.argmax());gaps.append((l+k)*STEP)
        end=max(end,b)
    # A repeated offset in overlapping short windows is stronger than an isolated peak.
    suspect=[]
    for j,hit in enumerate(hits):
        t,d,score,gap=hit
        if abs(d)<LOCAL_THRESHOLD: continue
        neighbors=[v for v in hits[max(0,j-2):j+3] if v is not hit and abs(v[0]-t)<=32 and abs(v[1]-d)<=.35]
        if neighbors or (abs(d)>=.8 and score>=.48 and gap>=.07):
            suspect.append(hit)
    return LocalAudit(len(hits),attempted,len(ids),len(intervals),weak,displaced,tuple(gaps),tuple(hits),tuple(suspect))

def audit_detail(audit):
    # Keep all evidence compact enough for the existing dashboard's 300-character detail.
    portions=[f'V2 · {audit.measured}/{audit.total} bloques medidos; {audit.windows}/{audit.attempted} tramos fiables']
    if audit.suspect:
        times=', '.join(f'{short_time(x[0])} {x[1]:+.1f}s' for x in audit.suspect[:2])
        portions.append(f'{len(audit.suspect)} tramos sospechosos ({times})')
    if audit.displaced:
        portions.append(f'{len(audit.displaced)} bloques con posible desfase ({short_time(audit.displaced[0][0])})')
    if audit.weak:
        portions.append(f'{len(audit.weak)} con poca voz ({short_time(audit.weak[0])})')
    if audit.gaps:
        portions.append(f'{len(audit.gaps)} huecos con posible voz ({short_time(audit.gaps[0])})')
    return ' · '.join(portions)

def audit_has_issues(audit):
    # Even a single clearly displaced block or a speech gap needs review, not a green badge.
    return bool(audit.suspect or audit.displaced or audit.weak or audit.gaps)

def assess(activity,intervals):
    import numpy as np
    if len(activity)<600 or float(np.std(activity))<.025 or float(np.mean(activity))<.015:
        return Assessment('inconclusive','V2 · Audio sin evidencia de voz suficiente')
    if intervals[-1][0]>=len(activity)*STEP or max(b for _,b in intervals)>len(activity)*STEP+.1:
        return Assessment('review','V2 · Bloques fuera de la duración del video')
    global_result=assess_global(activity,intervals)
    # Check the actual candidate after global retiming, not merely the affine fit.
    candidate=intervals
    if global_result.status=='shift':
        candidate=[(a*(1+global_result.slope)+global_result.offset,b*(1+global_result.slope)+global_result.offset) for a,b in intervals]
        if candidate[0][0]<0 or max(b for _,b in candidate)>len(activity)*STEP+.1:
            return Assessment('review','V2 · La corrección excede la duración del video.')
    audit=local_audit(activity,candidate)
    detail=audit_detail(audit)
    reliable=audit.measured>=10 and audit.windows>=4 and audit.windows>=.60*audit.attempted and audit.measured>=.80*len(intervals)
    if global_result.status=='shift' and reliable and not audit_has_issues(audit):
        return Assessment('shift',f'{detail} · {global_result.detail}',global_result.offset,global_result.slope,audit.windows)
    if global_result.status=='aligned' and reliable and not audit_has_issues(audit):
        return Assessment('aligned',detail+' · Sin anomalías claras de voz; texto no comprobado',windows=audit.windows)
    if global_result.status=='inconclusive' and not audit_has_issues(audit):
        return Assessment('inconclusive',detail+' · Evidencia insuficiente',windows=audit.windows)
    # A candidate that passed a coarse test may still be irregular. Keep the original
    # if its individual blocks or local windows lack solid agreement.
    return Assessment('review',detail+(' · Tras ajuste global propuesto aún hay dudas' if global_result.status=='shift' else ' · Revisar; no se confirmó alineación completa'),windows=audit.windows,
                      local_offsets=audit.suspect if global_result.status!='shift' else ())

def retime_local(raw, intervals, offsets, activity):
    # Alter only cues supported by at least two nearby, agreeing short windows.
    # No extrapolation, no individually guessed shifts, no text replacement.
    import numpy as np
    text,encoding=decode(raw);deltas=[];duration=len(activity)*STEP
    cs=np.r_[0.,np.cumsum(activity)]
    def speech(a,b):
        lo=max(0,round(a/STEP));hi=min(len(activity),round(b/STEP))
        return float((cs[hi]-cs[lo])/(hi-lo)) if hi>lo else 0.
    for a,b in intervals:
        center=(a+b)/2
        near=[x for x in offsets if abs(x[0]-center)<=16]
        broad=[x for x in offsets if abs(x[0]-center)<=32]
        d=0.
        # The neighborhood must contain multiple agreeing observations.
        if near and len(broad)>=2 and max(x[1] for x in broad)-min(x[1] for x in broad)<=.3:
            proposed=float(np.median([x[1] for x in broad]))
            before=speech(a,b);after=speech(a+proposed,b+proposed)
            # At boundaries require direct evidence; within a stable run avoid worsening cue coverage.
            if after>=.45 and ((len(near)>=2 and after-before>=.04) or after-before>=.25):
                d=proposed
        deltas.append(d)
    if sum(abs(d)>=LOCAL_THRESHOLD for d in deltas)<3: return None
    transformed=[(a+d,b+d) for (a,b),d in zip(intervals,deltas)]
    for i,(a,b) in enumerate(transformed):
        if a<0 or b>duration+.1 or b<=a: return None
        if i:
            # Preserve cue order and do not create a new overlap between adjacent blocks.
            old_overlap=max(0,intervals[i-1][1]-intervals[i][0])
            if a<transformed[i-1][0] or transformed[i-1][1]-a>old_overlap+.002: return None
    it=iter(transformed)
    def change(m):
        a,b=next(it)
        return stamp(a,m['start'][-4])+m['arrow']+stamp(b,m['end'][-4])+m['tail']
    result=TIMING.sub(change,text).encode(encoding)
    if len(cues(result))!=len(intervals) or TIMING.sub('<TIMING>',decode(result)[0])!=TIMING.sub('<TIMING>',text):
        return None
    return result

def analyze(video,raw,repair=False):
    activity=voice_activity(video);intervals=cues(raw)
    result=assess(activity,intervals)
    if not repair: return result,None
    try:
        if result.status=='shift':
            corrected=retime(raw,result.offset,result.slope,len(activity)*STEP)
        elif result.status=='review' and result.local_offsets:
            corrected=retime_local(raw,intervals,result.local_offsets,activity)
        else: return result,None
        if corrected is None: return result,None
        check=assess(activity,cues(corrected))
        if check.status!='aligned':
            return Assessment('review',result.detail+' · Corrección no superó la comprobación detallada',windows=result.windows),None
    except ValueError as e:
        return Assessment('review','V2 · '+str(e)),None
    return Assessment('corrected',check.detail+' · Corrección verificada',windows=check.windows),corrected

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
