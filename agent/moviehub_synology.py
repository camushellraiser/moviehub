"""NAS verification plus verified English subtitle archiving for MovieHub records."""
import hashlib
import json
import logging
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

from bitcomet_details import ROOT, completed_details, completed_files, task_inventory, task_folder

from moviehub_plex_backup import migrate, archived, contained, spanish_file
from subtitle_job import decode_srt
from subtitle_worker import subtitle_language

POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='moviehub-nas')
_future = None
_last = 0.0
VIDEO = {'.mp4', '.mkv', '.avi', '.mov', '.m4v', '.webm', '.ts', '.mpg', '.mpeg'}
FINAL = {'spanish', 'replaced', 'no_subtitles', 'no_supported_language'}
MAX_SRT = 8 * 1024 * 1024

def now():
    return datetime.now(timezone.utc).isoformat()

def relative(path, root):
    p = Path(path).resolve()
    r = Path(root).resolve()
    if p == r or not p.is_relative_to(r):
        raise ValueError('Path outside monitored source')
    return str(p.relative_to(r))

def media_manifest(paths, root=ROOT):
    items = []
    for p in sorted(set(map(Path, paths))):
        ext = p.suffix.lower()
        if ext not in VIDEO | {'.srt'} or not p.is_file():
            continue
        name = relative(p, root)
        stat = p.stat()
        if stat.st_size <= 0:
            continue
        digest = None
        if ext == '.srt':
            if stat.st_size > MAX_SRT:
                raise ValueError('SRT exceeds verification limit')
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
            if p.stat().st_mtime_ns != stat.st_mtime_ns:
                raise ValueError('Local subtitle is changing')
        items.append(dict(path=name, size=stat.st_size, mtime=stat.st_mtime,
                          digest=digest, video=ext in VIDEO))
    if not any(x['video'] for x in items):
        raise ValueError('No completed video')
    return items

def result_for(items, nas, subtitle_status):
    """Measure files confirmed on NAS, never infer network bytes from file size."""
    total = sum(x['size'] for x in items)
    arrived = 0
    verified = 0
    count = len(items)
    if not nas.is_dir():
        return dict(sync_status='nas_unavailable', files_total=count, files_verified=0,
                    bytes_total=total, bytes_verified=0)
    video_items=[x for x in items if x['video']]
    for item in items:
        if item.get('english_archive'):
            if len(video_items)==1 and archived(nas,video_items[0]['path'],item['digest'],item['size']):
                # A verified backup counts even when the English sidecar is absent.
                arrived += item['size']
                verified += 1
            continue
        if (len(video_items)==1 and item['digest'] and
                Path(item['path']).name.casefold().endswith(('.eng.srt','.en.srt','.english.srt','.eng.srt.backup'))
                and archived(nas,video_items[0]['path'],item['digest'],item['size'])):
            arrived+=item['size'];verified+=1
            continue
        p = nas / item['path']
        try:
            if not p.is_file():
                continue
            s = p.stat()
            if s.st_size != item['size']:
                continue
            if item['digest']:
                if s.st_size > MAX_SRT or hashlib.sha256(p.read_bytes()).hexdigest() != item['digest']:
                    continue
                if p.stat().st_mtime_ns != s.st_mtime_ns:
                    continue
            elif abs(s.st_mtime - item['mtime']) > 2:
                # A same-sized stale/preallocated video is not a confirmed copy.
                continue
            arrived += item['size']
            verified += 1
        except OSError:
            continue
    if verified == count and subtitle_status in FINAL:
        status = 'verified'
    elif subtitle_status not in FINAL:
        status = 'waiting_subtitles'
    elif verified:
        status = 'partial'
    else:
        status = 'waiting'
    return dict(sync_status=status, files_total=count, files_verified=verified,
                bytes_total=total, bytes_verified=arrived)

def reconcile_retired(conn, history_file, rid, task, items, status, nas, identify,
                      receipt_data=None):
    """Reconcile stale NAS states using a confirmed video and an exact Spanish SRT.

    Call only after the authoritative BitComet inventory confirms retirement.
    No media or subtitle files are written, removed, or downloaded here.
    """
    result = result_for(items, nas, status)
    if (result['sync_status'] != 'waiting_subtitles' or
            result['files_verified'] != result['files_total']):
        return None
    videos = [x for x in items if x['video']]
    if len(videos) != 1:
        return None
    with closing(sqlite3.connect(history_file, timeout=5)) as hist, hist:
        row = hist.execute('select task_id,receipt,payload from records where id=?', (rid,)).fetchone()
        if not row or row[0] != task:
            return None
        _, receipt, raw = row
        record = json.loads(raw)
        existing = record.get('subtitle_status')
        v = contained(nas, videos[0]['path'])
        data = receipt_data or {}
        if receipt:
            # Do not bypass the receipt's final SRT or English backup checks.
            if not data or existing not in ('spanish', 'replaced'):
                return None
            if relative(data['video'], ROOT) != videos[0]['path']:
                return None
        sp, spanish = spanish_file(nas, v, identify, data.get('translated'))
        if sp is None:
            return None
        digest = hashlib.sha256(spanish).hexdigest()
        if receipt and digest != data.get('translated'):
            return None
        if receipt and data.get('english_digest'):
            if not any(x.get('digest') == data['english_digest'] and
                       archived(nas, videos[0]['path'], x['digest'], x['size'])
                       for x in items if not x['video']):
                return None
        count = len(decode_srt(spanish))
        candidate = dict(path=relative(sp, nas), size=len(spanish),
                         mtime=sp.stat().st_mtime, digest=digest, video=False)
        updated = list(items)
        if not any(x['path'] == candidate['path'] and x.get('digest') == digest
                   for x in updated):
            updated.append(candidate)
        final = existing if existing in ('spanish', 'replaced') else 'spanish'
        confirmed = result_for(updated, nas, final)
        if confirmed['sync_status'] != 'verified':
            return None
        if existing not in ('spanish', 'replaced'):
            # Persist actual Spanish availability, without claiming a translation
            # was performed. The history outbox uploads on the next agent cycle.
            stamp = now()
            record.update(subtitle_status='spanish', subtitle_done=count,
                          subtitle_total=count, processed_at=stamp, updated_at=stamp)
            change = hist.execute('update records set payload=?,dirty=1 where id=? and payload=? and receipt is null',
                                  (json.dumps(record,ensure_ascii=False,sort_keys=True), rid, raw))
            if change.rowcount != 1:
                return None
        save_manifest(conn, rid, task, updated, final)
        return confirmed

def config_path(state):
    return Path(state).parent / 'synology.json'

def read_config(state):
    conf = json.loads(config_path(state).read_text(encoding='utf-8-sig'))
    root = str(conf['nas_root']).strip()
    if not root.startswith('\\\\') or not PureWindowsPath(root).is_absolute():
        raise ValueError('Expected UNC NAS folder')
    return Path(root)

def cycle(state,password,token,url,key,owner,device,fingerprint):
    import requests
    state = Path(state)
    try:
        nas = read_config(state)
    except (OSError, KeyError, ValueError, TypeError):
        return
    cache = state.parent / 'synology.sqlite3'
    with closing(sqlite3.connect(cache, timeout=5)) as conn, conn, requests.Session() as local, requests.Session() as remote:
        local.trust_env = False
        conn.execute('create table if not exists media(id text primary key, task_id text, payload text, subtitle_status text, checked_at text, verified integer default 0)')
        conn.execute('create table if not exists dismissed(id text primary key, task_id text not null)')
        conn.commit()
        # History is durable even if BitComet retires a translated task.
        history_file = state.parent / 'history' / 'history.sqlite3'
        if not history_file.is_file():
            return
        with closing(sqlite3.connect(history_file,timeout=5)) as hist, hist:
            records = hist.execute('select id,task_id,infohash,receipt,payload from records').fetchall()
        dismissed={r[0] for r in conn.execute('select id from dismissed')}
        records=[r for r in records if r[0] not in dismissed]
        by_task = {}
        receipt_data={}
        for ident,task,h,receipt,payload in records:
            record=json.loads(payload)
            if receipt:
                try:
                    data=json.loads((state/'retire'/receipt/'complete.json').read_text(encoding='utf-8'))
                    if str(data['task'])!=task or data['infohash'].lower()!=h:
                        continue
                    receipt_data[ident]=(data,state/'retire'/receipt)
                    paths = [Path(data['video']),Path(data['source'])]
                    items=media_manifest(paths)
                    if data.get('english_digest'):
                        original=state/'retire'/receipt/'original.srt'
                        raw=original.read_bytes()
                        if len(raw)>MAX_SRT or hashlib.sha256(raw).hexdigest()!=data['english_digest']: continue
                        english_rel=relative(data['english'],ROOT)
                        items.append(dict(path=english_rel,size=len(raw),mtime=original.stat().st_mtime,
                            digest=data['english_digest'],video=False,english_archive=True))
                    from moviehub_subsync import receipt_digest
                    effective=receipt_digest(state,ident,data.get('translated'))
                    if not any(x['digest'] in (data.get('translated'),effective) for x in items):
                        # Replacement must include the finished SRT.
                        continue
                    save_manifest(conn,ident,task,items,'spanish' if data.get('subtitle_status')=='spanish' else 'replaced')
                except (OSError,ValueError,KeyError,TypeError):
                    continue
            else:
                by_task.setdefault(task,[]).append((ident,h,record))
        inventory=None
        try:
            inventory=task_inventory(local,password)
            for task,entries in by_task.items():
                item=inventory.get(task)
                if not item or item.get('progress_permillage')!='1000':
                    continue
                ident=fingerprint(device,task,item)
                for rid,h,record in entries:
                    if rid!=ident or h!=(item.get('infohash') or '').lower():
                        continue
                    try:
                        details=completed_details(local,password,task)
                        if not details: continue
                        paths=completed_files(local,password,task,details['folder'])
                        items=media_manifest(paths)
                        save_manifest(conn,rid,task,items,record.get('subtitle_status','not_checked'))
                    except (OSError,ValueError,KeyError):
                        continue
        except Exception:
            logging.warning('NAS monitor: BitComet inventory unavailable')
        conn.commit()
        # Run archive migration independently of current sync progress. Persist
        # outcomes to rotate historical candidates (including NAS-only films).
        conn.execute('create table if not exists plex_archive(id text primary key, checked_at text, status text)')
        conn.commit()
        try:
            archive_cycle(conn,records,receipt_data,nas,local,password,inventory)
        except Exception:
            logging.exception('English backup cycle paused safely')
        # Rotate incomplete records; completed verification remains in history.
        pending=conn.execute('select id,task_id,payload,subtitle_status from media where verified=0 and not exists(select 1 from dismissed where dismissed.id=media.id) order by checked_at is not null, checked_at limit 25').fetchall()
        for rid,task,raw,sub in pending:
            if conn.execute('select 1 from dismissed where id=?',(rid,)).fetchone(): continue
            items=json.loads(raw)
            try:
                result=result_for(items,nas,sub)
                if (inventory is not None and task not in inventory and
                        result['sync_status']=='waiting_subtitles' and
                        result['files_verified']==result['files_total']):
                    # Refresh inventory before promoting a retired movie. A
                    # disconnected WebUI is not evidence that the task is gone.
                    try:
                        if task not in task_inventory(local,password):
                            repaired = reconcile_retired(conn,history_file,rid,task,items,sub,nas,
                                subtitle_language,receipt_data.get(rid,({},None))[0])
                            if repaired is not None:
                                result = repaired
                                conn.commit()
                    except Exception:
                        logging.warning('NAS reconciliation deferred: %s',rid[:12],exc_info=True)
            except (OSError,ValueError):
                result=dict(sync_status='nas_unavailable',files_total=len(items),files_verified=0,
                            bytes_total=sum(x['size'] for x in items),bytes_verified=0)
            checked=now()
            body=dict(result,owner_id=owner,device_id=device,history_id=rid,task_id=task,checked_at=checked)
            r=remote.post(url+'/rest/v1/moviehub_sync',params={'on_conflict':'device_id,history_id'},
                          headers={'apikey':key,'Authorization':'Bearer '+token,'Prefer':'resolution=merge-duplicates,return=minimal'},
                          json=body,timeout=10)
            if r.status_code in (400,401,403,404):
                logging.warning('NAS monitor: Supabase migration or authorization required')
                return
            r.raise_for_status()
            conn.execute('update media set checked_at=?,verified=? where id=?',(checked,int(result['sync_status']=='verified'),rid))
            conn.commit()


def archive_cycle(conn,records,receipt_data,nas,local,password,inventory):
    if inventory is None or not ROOT.is_dir() or not nas.is_dir(): return
    # Never alter a folder referenced by a currently active/seeding torrent.
    folders=[task_folder(local,password,task).resolve() for task in inventory]
    identity=lambda items:{k:(x.get('type'),x.get('infohash')) for k,x in items.items()}
    initial=identity(inventory)
    def can_modify(folder):
        folder=folder.resolve()
        if any(folder.is_relative_to(f) or f.is_relative_to(folder) for f in folders): return False
        return identity(task_inventory(local,password))==initial
    candidates=[]
    for rid,task,h,receipt,payload in records:
        record=json.loads(payload)
        row=conn.execute('select checked_at from plex_archive where id=?',(rid,)).fetchone()
        candidates.append((row[0] if row else '',rid))
    # A rotating pass guarantees that a late Synology copy will be picked up
    # again. Only touch exact recorded media paths; no title-only guesses.
    for _,rid in sorted(candidates)[:12]:
        if (conn.execute("select 1 from sqlite_master where type='table' and name='dismissed'").fetchone() and
                conn.execute('select 1 from dismissed where id=?',(rid,)).fetchone()): continue
        status='no_exact_path'
        try:
            if rid in receipt_data:
                data,directory=receipt_data[rid]
                video_rel=relative(data['video'],ROOT)
                # A manifest repair may replace the exact Spanish sidecar while
                # leaving the receipt and verified English original immutable.
                from moviehub_subsync import receipt_digest
                effective=dict(data)
                effective['translated']=receipt_digest(directory.parent.parent,rid,data.get('translated'))
                status=migrate(nas,ROOT,video_rel,int(data['video_size']),subtitle_language,can_modify,effective,directory)
            else:
                row=conn.execute('select payload from media where id=?',(rid,)).fetchone()
                if row:
                    videos=[x for x in json.loads(row[0]) if x.get('video')]
                    if len(videos)==1:
                        v=videos[0]
                        status=migrate(nas,ROOT,v['path'],int(v['size']),subtitle_language,can_modify)
        except (OSError,ValueError,KeyError,TypeError) as exc:
            status='review_'+type(exc).__name__
            logging.warning('English backup retained for review: %s (%s)',rid[:12],type(exc).__name__)
        previous=conn.execute('select status from plex_archive where id=?',(rid,)).fetchone()
        if not previous or previous[0]!=status:
            title=next((json.loads(x[4]).get('title') for x in records if x[0]==rid),rid[:12])
            print('Respaldo Plex:',title,'|',status,flush=True)
        conn.execute('insert into plex_archive(id,checked_at,status) values(?,?,?) on conflict(id) do update set checked_at=excluded.checked_at,status=excluded.status',(rid,now(),status))
        conn.commit()

def save_manifest(conn,ident,task,items,status):
    raw=json.dumps(items,ensure_ascii=False,sort_keys=True)
    conn.execute('''insert into media(id,task_id,payload,subtitle_status) values(?,?,?,?)
       on conflict(id) do update set payload=excluded.payload,subtitle_status=excluded.subtitle_status,
       verified=case when media.payload=excluded.payload and media.subtitle_status=excluded.subtitle_status then media.verified else 0 end,
       checked_at=case when media.payload=excluded.payload and media.subtitle_status=excluded.subtitle_status then media.checked_at else null end''',
       (ident,task,raw,status))

def schedule(state,password,token,url,key,owner,device,fingerprint):
    global _future,_last
    if _future and not _future.done(): return
    if _future:
        try: _future.result()
        except Exception as exc: logging.warning('NAS monitor unavailable: %s',type(exc).__name__)
    if time.monotonic()-_last<20: return
    _last=time.monotonic()
    _future=POOL.submit(cycle,state,password,token,url,key,owner,device,fingerprint)

