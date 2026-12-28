"""Authenticated task-only controls, with a short-lived queue and identity checks."""
import hashlib
import logging
import re
from urllib.parse import urlsplit, parse_qs
from contextlib import closing
from datetime import datetime, timezone
from bitcomet_details import BASE, task_inventory, is_http, http_identity

class RemovalDeferred(ValueError):
    pass

ACTIONS={'pause','resume','remove','retry'}
RETRYABLE={'error','waiting','auth_error','replacement_waiting','replacement_review','waiting_files','review_language'}

def fingerprint(device,task,row):
    created=row.get('created_time','')
    if not created.isdigit():
        return None
    if is_http(row):
        h=http_identity(task,row)
        return hashlib.sha256(f'{device}|{task}|http:{h}|{created}'.encode()).hexdigest() if h else None
    if row.get('type')!='BT':
        return None
    def valid(h,size):
        return bool(re.fullmatch(r'[a-fA-F0-9]{'+str(size)+r'}',h) and int(h,16))
    h=row.get('infohash','')
    h2=row.get('infohash_v2','')
    if not valid(h,40):
        h=''
    if not valid(h2,64):
        h2=''
    # Metadata-less magnets can still have a complete v2 multihash in the
    # authenticated local task name. Do not accept truncated URI hashes.
    name=row.get('name','')
    if not h and not h2 and name.lower().startswith('magnet:?'):
        try:
            for xt in parse_qs(urlsplit(name).query).get('xt',[]):
                match=re.fullmatch(r'urn:btmh:1220([a-fA-F0-9]{64})',xt,re.I)
                if match and valid(match.group(1),64): h2=match.group(1); break
        except ValueError: pass
    if not h and not h2:
        # A pending magnet may expose only a truncated name. Bind the command
        # to the EXACT authenticated local name, ID and creation timestamp.
        if not re.match(r'^magnet:\?xt=urn:(?:btmh:1220|btih:)[a-fA-F0-9]{16,}',name,re.I):
            return None
        ident='pending:'+hashlib.sha256(name.encode()).hexdigest()
    else:
        # Preserve existing v1 keys; v2 uses its SHA-256 identity.
        ident=h.lower() if h else 'v2:'+h2.lower()
    return hashlib.sha256(f'{device}|{task}|{ident}|{created}'.encode()).hexdigest()

def execute(local,password,worker,device,job):
    task=str(job['task_id']);action=job['action']
    if not task.isdigit() or action not in ACTIONS: raise ValueError('Solicitud no válida')
    created=datetime.fromisoformat(job['created_at'].replace('Z','+00:00'))
    age=(datetime.now(timezone.utc)-created).total_seconds()
    if not 0<=age<=300: raise ValueError('Solicitud caducada; vuelve a pulsar el botón')
    inventory=task_inventory(local,password)
    row=inventory.get(task)
    if row is None and action=='remove':
        # Same authenticated command queue, but an already-retired history
        # record can be dismissed without calling any BitComet delete endpoint.
        from moviehub_retired import dismiss,tracking_identity
        tracking_identity(worker.state.parent,job['expected_fingerprint'],task)
        if worker.busy_for(task):
            worker.request_cancel(task)
            raise RemovalDeferred('Esperando un punto seguro de los subtítulos')
        if task in task_inventory(local,password):
            raise ValueError('La tarea volvió a aparecer; actualiza MovieHub')
        return dismiss(worker.state.parent,job['expected_fingerprint'],task,
                       before_commit=lambda h:worker.cancel_journals(task,h))
    if not row or fingerprint(device,task,row)!=job['expected_fingerprint']:
        raise ValueError('La tarea ya no existe o cambió de identidad')
    complete=row['progress_permillage']=='1000'
    if action=='retry':
        if not complete: raise ValueError('La descarga todavía no está completa')
        worker.retry(task)
        return 'Reintento de subtítulos programado'
    if action in ('pause','resume'):
        if complete: raise ValueError('La descarga ya está completa')
        expected='stopped' if action=='pause' else 'running'
        if row['state'] not in ('running','stopped'): raise ValueError('Estado de BitComet desconocido')
        if row['state']==expected: return 'La tarea ya está en el estado solicitado'
        endpoint='/panel/task_action'
        params={'id':task,'action':'stop' if action=='pause' else 'start'}
    else:
        if worker.busy_for(task):
            worker.request_cancel(task)
            raise RemovalDeferred('Esperando un punto seguro de los subtítulos')
        endpoint='/panel/task_delete'
        # No operation that deletes downloaded files is exposed.
        params={'id':task,'action':'delete_task'}
    fresh=task_inventory(local,password).get(task)
    if not fresh or fingerprint(device,task,fresh)!=job['expected_fingerprint']:
        raise ValueError('La tarea cambió antes de la acción')
    if action=='remove': worker.cancel_journals(task,fresh.get('infohash',''))
    if action in ('pause','resume') and (fresh['progress_permillage']=='1000' or fresh['state'] not in ('running','stopped')):
        raise ValueError('El estado de la descarga cambió')
    r=local.get(BASE+endpoint,params=params,auth=('moviehub',password),timeout=15,allow_redirects=False)
    r.raise_for_status()
    if r.status_code not in (302,303): raise ValueError('BitComet no confirmó la acción')
    after=task_inventory(local,password).get(task)
    if action=='remove':
        if after is not None: raise ValueError('BitComet no confirmó la retirada de la tarea')
        # If a completed download had a history record, explicit removal also
        # cancels its subsequent monitoring/recovery.
        from pathlib import Path
        if isinstance(worker.state,Path):
            from moviehub_retired import dismiss
            import sqlite3
            try: dismiss(worker.state.parent,job['expected_fingerprint'],task,require_manifest=False)
            except (ValueError,OSError,sqlite3.Error): logging.warning('Removed task has no confirmed local tracking cancellation')
        return 'Tarea eliminada; archivos conservados'
    if not after or fingerprint(device,task,after)!=job['expected_fingerprint'] or after['state']!=expected:
        raise ValueError('No se confirmó el estado solicitado; consulta BitComet')
    return 'Tarea pausada' if action=='pause' else 'Tarea reanudada'

# Retire only completed, classified tasks after durable history upload.
# Snapshot local media before deletion so NAS tracking survives task retirement.
ARCHIVE_STATES={'spanish','no_subtitles','no_supported_language'}
def archive_completed(local,password,worker,device):
    import json
    import sqlite3
    from bitcomet_details import completed_details,completed_files
    from moviehub_synology import media_manifest,save_manifest
    from subtitle_worker import select_subtitle
    history_file=worker.state.parent/'history'/'history.sqlite3'
    if not history_file.is_file(): return False
    inventory=task_inventory(local,password)
    for task,item in inventory.items():
        if item.get('progress_permillage')!='1000': continue
        status=worker.progress.get(task,{}).get('subtitle_status')
        if status not in ARCHIVE_STATES or worker.busy_for(task) or worker.journals_for(task): continue
        # Direct videos may receive a manual sidecar after the transfer.
        if is_http(item) and status in ('no_subtitles','no_supported_language'): continue
        ident=fingerprint(device,task,item)
        if not ident: continue
        try:
            with closing(sqlite3.connect(history_file,timeout=5)) as conn, conn:
                record=conn.execute('select payload,dirty from records where id=? and task_id=?',(ident,task)).fetchone()
            if not record or record[1] or json.loads(record[0]).get('subtitle_status')!=status: continue
            details=completed_details(local,password,task)
            if not details: continue
            files=completed_files(local,password,task,details['folder'])
            videos=[p for p in files if p.suffix.lower() in ('.mp4','.mkv','.avi')]
            subs=[p for p in files if p.suffix.lower()=='.srt']
            if len(videos)!=1: continue
            if status=='no_subtitles':
                if subs: continue
            else:
                if not subs: continue
                selected,result=select_subtitle(videos[0],subs)
                if status=='spanish' and (not selected or selected[1]!='es'): continue
                if status=='no_supported_language' and (selected or result!='no_supported_language'): continue
            items=media_manifest(files)
            with closing(sqlite3.connect(worker.state.parent/'synology.sqlite3',timeout=5)) as conn, conn:
                conn.execute('create table if not exists media(id text primary key, task_id text, payload text, subtitle_status text, checked_at text, verified integer default 0)')
                save_manifest(conn,ident,task,items,status)
            fresh=task_inventory(local,password).get(task)
            if fresh!=item or worker.busy_for(task) or worker.journals_for(task) or worker.progress.get(task,{}).get('subtitle_status')!=status: continue
            response=local.get(BASE+'/panel/task_delete',params={'id':task,'action':'delete_task'},auth=('moviehub',password),timeout=15,allow_redirects=False)
            response.raise_for_status()
            if response.status_code not in (302,303) or task in task_inventory(local,password):
                raise ValueError('Task-only removal not confirmed')
            logging.info('Completed task archived; all downloaded files retained')
            return True
        except Exception as exc:
            logging.warning('Completed task retained or awaiting confirmation: %s',type(exc).__name__)
    return False

def process_controls(session,local,token,url,key,owner,device,password,worker,rows,parse_tasks):
    """Feature is optional until its SQL migration exists; never break the monitor."""
    # Probe the configured translator independently of the BitComet status.
    try:
        from moviehub_health import publish_translator
        publish_translator(session,url,key,token,device)
    except Exception as exc:
        logging.warning('Translator health probe unavailable: %s',type(exc).__name__)
    # Record completed tasks before a remote control or subtitle worker can retire them.
    try:
        from moviehub_history import sync_history
        sync_history(session,local,token,url,key,owner,device,password,worker,rows,fingerprint)
    except Exception as exc:
        logging.warning('MovieHub history sync unavailable: %s',type(exc).__name__)
    # Independent read-only NAS monitor; a slow NAS must not block controls.
    try:
        from moviehub_synology import schedule
        schedule(worker.state,password,token,url,key,owner,device,fingerprint)
    except Exception as exc:
        logging.warning('NAS monitor unavailable: %s',type(exc).__name__)
    # Timing validation is independent of translations and BitComet commands.
    try:
        from moviehub_subsync import schedule as schedule_subsync
        schedule_subsync(worker.state,password,token,url,key,owner,device)
    except Exception as exc:
        logging.warning('Subtitle timing monitor unavailable: %s',type(exc).__name__)
    endpoint=url+'/rest/v1/moviehub_actions'
    headers={'apikey':key,'Authorization':'Bearer '+token,'Prefer':'return=representation'}
    scope={'owner_id':'eq.'+owner,'device_id':'eq.'+device}
    schema_ready=False
    try:
        r=session.get(endpoint,headers=headers,params={**scope,'status':'eq.pending','order':'created_at.asc','limit':1},timeout=10)
        if r.status_code in (400,401,403,404): return rows
        r.raise_for_status()
        jobs=r.json()
        schema_ready=True
        # An interrupted command is never automatically replayed.
        stale=(datetime.now(timezone.utc).timestamp()-300)
        cutoff=datetime.fromtimestamp(stale,timezone.utc).isoformat()
        session.patch(endpoint,headers=headers,params={**scope,'status':'eq.processing','created_at':'lt.'+cutoff},
                      json={'status':'review','result':'Acción interrumpida; verifica el estado antes de repetir'},timeout=10).raise_for_status()
        inventory=task_inventory(local,password)
        if jobs:
            job=jobs[0]
            claim=session.patch(endpoint,headers=headers,params={**scope,'id':'eq.'+job['id'],'status':'eq.pending'},
                                json={'status':'processing'},timeout=10)
            claim.raise_for_status()
            if claim.json():
                status='done'
                try: result=execute(local,password,worker,device,job)
                except RemovalDeferred as exc:
                    status='pending'
                    result=str(exc)
                except Exception as exc:
                    status='review'
                    result=str(exc)[:180] if isinstance(exc,ValueError) else 'No se confirmó la acción; verifica BitComet'
                    logging.warning('Task control failed: %s',type(exc).__name__)
                if status!='pending' and job.get('action')=='remove':
                    worker.release_cancel(str(job['task_id']))
                session.patch(endpoint,headers=headers,params={**scope,'id':'eq.'+job['id'],'status':'eq.processing'},
                              json={'status':status,'result':result},timeout=10).raise_for_status()
                # Refresh the list after the action, not the pre-action snapshot.
                listing=local.get(BASE+'/panel/task_list',auth=('moviehub',password),timeout=10,allow_redirects=False)
                listing.raise_for_status()
                if listing.status_code==200: rows=parse_tasks(listing.text)
                inventory=task_inventory(local,password)
        if not jobs and archive_completed(local,password,worker,device):
            listing=local.get(BASE+'/panel/task_list',auth=('moviehub',password),timeout=10,allow_redirects=False)
            listing.raise_for_status()
            if listing.status_code==200: rows=parse_tasks(listing.text)
            inventory=task_inventory(local,password)
        for row in rows:
            item=inventory.get(str(row['task_id']),{})
            row['control_fingerprint']=fingerprint(device,str(row['task_id']),item)
            row['control_state']=item.get('state') if row['control_fingerprint'] else None
            if row['control_fingerprint'] and item.get('name'): row['name']=item['name']
        return rows
    except Exception as exc:
        logging.warning('MovieHub controls unavailable: %s',type(exc).__name__)
        if schema_ready:
            for row in rows:
                row['control_fingerprint']=None
                row['control_state']=None
        return rows
