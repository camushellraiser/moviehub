"""Independent timing jobs for completed MovieHub history. Local media only."""
import hashlib
import json
import logging
import re
import sqlite3
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime,timezone,timedelta
from pathlib import Path

from subtitle_sync import analyze,atomic_bytes,replace_verified,Assessment
from subtitle_integrity import inspect as inspect_integrity
POOL=ThreadPoolExecutor(max_workers=1,thread_name_prefix='moviehub-timing')
_future=None
_last=0.
FINAL={'spanish','replaced'}
def digest(raw): return hashlib.sha256(raw).hexdigest()
def now(): return datetime.now(timezone.utc).isoformat()
def state_dir(state): return Path(state).parent/'subtitle-sync'
def read_json(p): return json.loads(p.read_text(encoding='utf-8'))
def safe_id(rid):
    if not re.fullmatch(r'[a-f0-9]{64}',str(rid)): raise ValueError('Historial no identificado')
    return rid
def receipt_digest(state,rid,old):
    """Recognize a separately recorded correction, not an arbitrary changed SRT."""
    try:
        record=read_json(state_dir(state)/'corrections'/f'{safe_id(rid)}.json')
        if record['original']==old and re.fullmatch(r'[a-f0-9]{64}',record['corrected']):
            return record['corrected']
    except (OSError,ValueError,KeyError,TypeError): pass
    return old

def exact_pair(state,rid,root,nas):
    from moviehub_plex_backup import contained,read_srt
    from subtitle_worker import subtitle_language
    from subtitle_job import decode_srt
    rid=safe_id(rid);base=Path(state).parent
    with closing(sqlite3.connect(base/'history'/'history.sqlite3',timeout=5)) as db:
        h=db.execute('select payload,receipt,task_id,infohash from records where id=?',(rid,)).fetchone()
    if not h: raise ValueError('Historial no identificado')
    subtitle_status=json.loads(h[0]).get('subtitle_status')
    if subtitle_status not in FINAL: raise ValueError('Película sin SRT en español confirmado')
    with closing(sqlite3.connect(base/'synology.sqlite3',timeout=5)) as db:
        row=db.execute('select payload from media where id=? and task_id=?',(rid,h[2])).fetchone()
    if not row: raise ValueError('Synology todavía no tiene un registro exacto')
    manifest=json.loads(row[0])
    videos=[x for x in manifest if x.get('video')]
    if len(videos)!=1: raise ValueError('Identidad del video no confirmada')
    v=videos[0];video_n=contained(nas,v['path']);video_h=contained(root,v['path'])
    subs=[x for x in manifest if not x.get('video') and not x.get('english_archive') and x.get('digest') and Path(x['path']).suffix.lower()=='.srt']
    english_digest=None
    if h[1]:
        if not re.fullmatch(r'[a-f0-9]{64}',h[1]): raise ValueError('Comprobante no válido')
        info=read_json(Path(state)/'retire'/h[1]/'complete.json')
        if str(info['task'])!=str(h[2]) or info['infohash'].lower()!=h[3].lower() or info['video_size']!=v['size']: raise ValueError('Comprobante no coincide')
        if Path(info['video']).resolve()!=video_h.resolve(): raise ValueError('Video distinto al comprobante')
        subs=[x for x in subs if contained(root,x['path']).resolve()==Path(info['source']).resolve()]
        expected=info['translated']
        english_digest=info.get('english_digest')
    else:
        # Older completed originals: only an unambiguous exact media sidecar.
        subs=[x for x in subs if Path(x['path']).with_suffix('').name.casefold().startswith(video_h.stem.casefold())]
        if len(subs)!=1: raise ValueError('Subtítulo histórico no inequívoco')
        expected=subs[0]['digest']
    if len(subs)!=1: raise ValueError('Subtítulo histórico no identificado')
    s=subs[0];sub_n=contained(nas,s['path']);sub_h=contained(root,s['path'])
    if not video_n.is_file() or video_n.stat().st_size!=v['size'] or abs(video_n.stat().st_mtime-v['mtime'])>2:
        raise ValueError('Video exacto aún no confirmado en Synology')
    raw=read_srt(sub_n)
    known={expected,receipt_digest(state,rid,expected)}
    if digest(raw) not in known or subtitle_language(decode_srt(raw))!='es':
        raise ValueError('El SRT del NAS cambió o no es español confirmado')
    if video_h.exists():
        if not video_h.is_file() or video_h.stat().st_size!=v['size'] or abs(video_h.stat().st_mtime-v['mtime'])>2 or read_srt(sub_h)!=raw:
            raise ValueError('HP y Synology todavía no coinciden')
        video,target=video_h,sub_h
    else:
        if sub_h.exists(): raise ValueError('Copia de HP incompleta; se conserva intacta')
        video,target=video_n,sub_n
    return dict(video=video,target=target,raw=raw,manifest=manifest,item=s,original=expected,task=str(h[2]),video_h=video_h,video_n=video_n,sub_n=sub_n,video_rel=v['path'],english_digest=english_digest,subtitle_status=subtitle_status)

def repair_safe(local,password,pair):
    from bitcomet_details import task_inventory,task_folder
    # A media folder still used by BitComet must never be modified.
    inventory=task_inventory(local,password)
    folder=pair['video_h'].parent.resolve()
    if pair['task'] in inventory: raise ValueError('Tarea todavía activa en BitComet')
    for task in inventory:
        f=task_folder(local,password,task).resolve()
        if folder.is_relative_to(f) or f.is_relative_to(folder):
            raise ValueError('Carpeta todavía usada por BitComet')

def verified_english(pair,nas):
    """Read only an exact, checksum-verified archived original for this movie."""
    from moviehub_plex_backup import archive_path,archived,MAX_SRT
    rel=pair.get('video_rel')
    if not rel:return None
    expected=pair.get('english_digest')
    candidates=[]
    for item in pair.get('manifest',[]):
        sha=item.get('digest');size=item.get('size')
        labelled=str(item.get('path','')).casefold().endswith(('.eng.srt','.en.srt','.english.srt','.eng.srt.backup'))
        if item.get('video') or (not item.get('english_archive') and not labelled):continue
        if not isinstance(sha,str) or not re.fullmatch(r'[a-f0-9]{64}',sha) or not isinstance(size,int) or not 0<size<=MAX_SRT:continue
        if expected and sha!=expected:continue
        if (sha,size) not in candidates and archived(nas,rel,sha,size):candidates.append((sha,size))
    if not candidates and isinstance(expected,str) and re.fullmatch(r'[a-f0-9]{64}',expected):
        # The receipt can prove the archive even if its manifest entry was lost.
        try:
            with zipfile.ZipFile(archive_path(nas,rel,expected)) as z:
                size=z.getinfo('original.eng.srt').file_size
            if 0<size<=MAX_SRT and archived(nas,rel,expected,size):candidates.append((expected,size))
        except (OSError,KeyError,ValueError,zipfile.BadZipFile):pass
    if len(candidates)!=1:return None
    sha,size=candidates[0]
    with zipfile.ZipFile(archive_path(nas,rel,sha)) as z:
        info=z.getinfo('original.eng.srt')
        if info.file_size!=size or info.file_size>MAX_SRT:raise ValueError('Tamaño del respaldo inglés cambió')
        raw=z.read(info)
    if len(raw)!=size or digest(raw)!=sha:raise ValueError('Respaldo inglés cambió durante lectura')
    return raw

def regenerate(state,rid,pair,english,root,nas,report):
    """Use MovieHub's existing translator, preserving every cue and time."""
    from subtitle_job import process as translate_file,decode_srt
    from subtitle_quality import validate_pairs
    folder=state_dir(state)/'retranslation'/safe_id(rid)
    source_dir=folder/'verified-english';source_dir.mkdir(parents=True,exist_ok=True)
    checksum=digest(english)
    source=source_dir/(checksum+'.eng.srt')
    if source.exists():
        if source.is_symlink() or source.read_bytes()!=english:raise ValueError('Copia privada inglesa cambió')
    else:atomic_bytes(source,english)
    target=folder/'staged'/(checksum+'.spa.srt')
    media_root=Path(root) if pair['target']!=pair['sub_n'] else Path(nas)
    translate_file(Path(pair['video']),source,folder,False,report,allowed_root=media_root,output_path=target,archive_digest=checksum)
    if not target.is_file() or target.is_symlink():raise ValueError('Traducción completa no disponible')
    raw=target.read_bytes()
    orig=decode_srt(english);generated=decode_srt(raw)
    if [b[:2] for b in generated]!=[b[:2] for b in orig] or source.read_bytes()!=english:
        raise ValueError('Traducción no conserva todos los tiempos originales')
    validate_pairs(orig,generated)
    return raw,len(generated)

def update_history(state,rid,count):
    # Update the actual completed record, not the archived immutable receipt.
    with closing(sqlite3.connect(Path(state).parent/'history'/'history.sqlite3',timeout=5)) as db,db:
        row=db.execute('select payload from records where id=?',(rid,)).fetchone()
        if not row:return
        rec=json.loads(row[0]);stamp=now()
        rec.update(subtitle_status='replaced',subtitle_done=count,subtitle_total=count,processed_at=stamp,updated_at=stamp)
        db.execute('update records set payload=?,dirty=1 where id=? and payload=?',(json.dumps(rec,ensure_ascii=False,sort_keys=True),rid,row[0]))

def process(state,rid,mode,local,password,root,nas,report=lambda status,done,total:None):
    from subtitle_job import decode_srt
    pair=exact_pair(state,rid,root,nas)
    english=verified_english(pair,nas)
    if english is None and (pair.get('english_digest') or any(x.get('english_archive') for x in pair.get('manifest',[]))):
        return 'review','V3 · Respaldo inglés registrado, pero no se pudo verificar de forma inequívoca. No se modificó el SRT.'
    es=decode_srt(pair['raw'])
    structural=inspect_integrity(es,decode_srt(english) if english else None)
    rebuilt=None
    if structural.status=='corrupt':
        if mode!='repair':
            return 'review',structural.detail+' · Regenerar desde respaldo inglés'
        repair_safe(local,password,pair)
        corrected,rebuilt=regenerate(state,rid,pair,english,root,nas,report)
        status=Assessment('corrected',f'V3 · Regenerado desde inglés: {rebuilt} bloques y tiempos originales verificados')
    elif (pair.get('subtitle_status')=='spanish' and
          structural.status=='different' and structural.severe==0):
        # Native localization can use a different cue segmentation or omit SDH.
        # This proves neither corruption nor audio alignment. Preserve the SRT,
        # even for an explicit repair, and report the comparison as inconclusive.
        return 'inconclusive',structural.detail+' · Español original conservado; sincronización con el audio no comprobada'
    elif structural.status in ('suspect','different'):
        return 'review',structural.detail+' · No se modificó el SRT'
    else:
        status,corrected=analyze(pair['video'],pair['raw'],repair=mode=='repair')
    if corrected is None:
        return status.status,status.detail
    repair_safe(local,password,pair)
    fresh=exact_pair(state,rid,root,nas)
    if (fresh['raw'],fresh['target'],fresh['video'],fresh['manifest'])!=(pair['raw'],pair['target'],pair['video'],pair['manifest']):
        raise ValueError('Archivos cambiaron durante la comprobación')
    if rebuilt is not None and verified_english(fresh,nas)!=english:
        raise ValueError('El respaldo inglés cambió durante la traducción')
    # Record provenance before writing. Retain the original receipt untouched.
    folder=state_dir(state)/'corrections';folder.mkdir(parents=True,exist_ok=True)
    ledger=folder/f'{rid}.json'
    previous=read_json(ledger) if ledger.exists() else None
    candidate=dict(original=pair['original'],corrected=digest(corrected),previous=digest(pair['raw']))
    if previous and previous['original']!=pair['original']: raise ValueError('Existe una corrección con origen distinto')
    # Avoid replacing an earlier valid receipt on a second correction attempt.
    if previous and previous['corrected']!=candidate['corrected']: raise ValueError('Ya existe una corrección; revisar antes de repetir')
    atomic_bytes(ledger,json.dumps(candidate).encode())
    replace_verified(pair['target'],pair['raw'],corrected,state_dir(state)/'backups'/rid)
    # Update only the exact sidecar in the local Synology manifest.
    with closing(sqlite3.connect(Path(state).parent/'synology.sqlite3',timeout=5)) as db,db:
        current=db.execute('select payload from media where id=? and task_id=?',(rid,pair['task'])).fetchone()
        if current:
            items=json.loads(current[0])
            item=next((x for x in items if x['path']==pair['item']['path']),None)
            if item and item['digest'] in (pair['item']['digest'],candidate['corrected']):
                item.update(digest=candidate['corrected'],size=len(corrected),mtime=pair['target'].stat().st_mtime)
                db.execute('update media set payload=?,verified=0,checked_at=null where id=?',(json.dumps(items,ensure_ascii=False,sort_keys=True),rid))
    if rebuilt is not None:
        try:update_history(state,rid,rebuilt)
        except (OSError,ValueError,sqlite3.Error):logging.warning('History count update deferred')
    return 'corrected',status.detail+(' · HP: esperando copia de Synology' if pair['target']!=pair['sub_n'] else ' · NAS actualizado')

def cycle(state,password,token,url,key,owner,device):
    import requests
    from bitcomet_details import ROOT
    from moviehub_synology import read_config
    state=Path(state);base=state_dir(state);base.mkdir(parents=True,exist_ok=True)
    enabled=base/'enabled.json'
    if not enabled.exists(): atomic_bytes(enabled,json.dumps({'since':now()}).encode())
    endpoint=url+'/rest/v1/moviehub_subsync'
    headers={'apikey':key,'Authorization':'Bearer '+token,'Prefer':'return=representation'}
    scope={'owner_id':'eq.'+owner,'device_id':'eq.'+device}
    with requests.Session() as remote, requests.Session() as local:
        local.trust_env=False
        r=remote.get(endpoint,headers=headers,params={**scope,'status':'eq.pending','order':'created_at.asc','limit':1},timeout=10)
        if r.status_code in (400,401,403,404): return
        r.raise_for_status(); jobs=r.json()
        out=base/'outbox';out.mkdir(exist_ok=True)
        for pending in sorted(out.glob('*.json')):
            data=read_json(pending)
            r=remote.patch(endpoint,headers=headers,params={**scope,'id':'eq.'+data['id'],'status':'eq.processing'},json=data['report'],timeout=10)
            r.raise_for_status();pending.unlink()
        # Interrupted jobs are not blindly replayed, especially a repair.
        remote.patch(endpoint,headers=headers,params={**scope,'status':'eq.processing','started_at':'lt.'+(datetime.now(timezone.utc)-timedelta(minutes=40)).isoformat()},json={'status':'review','detail':'Comprobación interrumpida; vuelve a verificar','checked_at':now()},timeout=10).raise_for_status()
        if not jobs:
            # Automatic checks are read-only and only for future, verified media.
            history=Path(state).parent/'history'/'history.sqlite3'
            cache=Path(state).parent/'synology.sqlite3'
            if not history.is_file() or not cache.is_file(): return
            with closing(sqlite3.connect(history,timeout=5)) as db:
                records=db.execute('select id,payload from records').fetchall()
            with closing(sqlite3.connect(cache,timeout=5)) as db:
                verified={x[0] for x in db.execute('select id from media where verified=1')}
            since=read_json(enabled)['since']
            for rid,raw in reversed(records):
                record=json.loads(raw)
                if rid not in verified or record.get('subtitle_status') not in FINAL or (record.get('processed_at') or '')<since: continue
                r=remote.get(endpoint,headers=headers,params={**scope,'history_id':'eq.'+rid,'select':'id','limit':1},timeout=10);r.raise_for_status()
                if r.json(): continue
                r=remote.post(endpoint,headers=headers,json={'owner_id':owner,'device_id':device,'history_id':rid,'mode':'auto'},timeout=10)
                if r.status_code==409: continue
                r.raise_for_status(); jobs=r.json();break
        if not jobs:return
        job=jobs[0];jid=job['id']
        if not re.fullmatch(r'[0-9a-f-]{36}',jid): raise ValueError('Job ID no válido')
        claim=remote.patch(endpoint,headers=headers,params={**scope,'id':'eq.'+jid,'status':'eq.pending'},json={'status':'processing','started_at':now()},timeout=10)
        claim.raise_for_status()
        if not claim.json():return
        last_report=0.
        def report(stage,done,total):
            nonlocal last_report
            if done!=total and time.monotonic()-last_report<10:return
            last_report=time.monotonic()
            try:
                remote.patch(endpoint,headers=headers,params={**scope,'id':'eq.'+jid,'status':'eq.processing'},
                             json={'detail':f'V3 · Regenerando desde inglés: {done}/{total} bloques','started_at':now()},timeout=10).raise_for_status()
            except requests.RequestException: pass  # never discard a local translation checkpoint
        try: status,detail=process(state,job['history_id'],job['mode'],local,password,ROOT,read_config(state),report=report)
        except Exception as exc:
            logging.warning('Subtitle timing unavailable: %s',type(exc).__name__)
            status='review';detail=str(exc) if isinstance(exc,ValueError) else 'No se pudo completar la comprobación en HP'
        body={'status':status,'detail':detail[:300],'checked_at':now()}
        path=out/f'{jid}.json';atomic_bytes(path,json.dumps({'id':jid,'report':body}).encode())
        r=remote.patch(endpoint,headers=headers,params={**scope,'id':'eq.'+jid,'status':'eq.processing'},json=body,timeout=10)
        r.raise_for_status();path.unlink()

def schedule(state,password,token,url,key,owner,device):
    global _future,_last
    if _future and not _future.done():return
    if _future:
        try: _future.result()
        except Exception as exc: logging.warning('Subtitle timing service deferred: %s',type(exc).__name__)
    if time.monotonic()-_last<20:return
    _last=time.monotonic();_future=POOL.submit(cycle,state,password,token,url,key,owner,device)
