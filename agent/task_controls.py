"""Authenticated task-only controls, with a short-lived queue and identity checks."""
import hashlib
import logging
import re
from datetime import datetime, timezone
from bitcomet_details import BASE, task_inventory

ACTIONS={'pause','resume','remove','retry'}
RETRYABLE={'error','waiting','auth_error','replacement_waiting','replacement_review','waiting_files','review_language'}

def fingerprint(device,task,row):
    h=row.get('infohash','')
    created=row.get('created_time','')
    if row.get('type')!='BT' or not re.fullmatch(r'[a-fA-F0-9]{40}',h) or not created.isdigit():
        return None
    return hashlib.sha256(f'{device}|{task}|{h.lower()}|{created}'.encode()).hexdigest()

def execute(local,password,worker,device,job):
    task=str(job['task_id']);action=job['action']
    if not task.isdigit() or action not in ACTIONS: raise ValueError('Solicitud no válida')
    created=datetime.fromisoformat(job['created_at'].replace('Z','+00:00'))
    age=(datetime.now(timezone.utc)-created).total_seconds()
    if not 0<=age<=300: raise ValueError('Solicitud caducada; vuelve a pulsar el botón')
    inventory=task_inventory(local,password)
    row=inventory.get(task)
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
        if worker.busy_for(task) or worker.journals_for(task):
            raise ValueError('Subtítulo en procesamiento; espera o reintenta la sustitución')
        endpoint='/panel/task_delete'
        # No operation that deletes downloaded files is exposed.
        params={'id':task,'action':'delete_task'}
    fresh=task_inventory(local,password).get(task)
    if not fresh or fingerprint(device,task,fresh)!=job['expected_fingerprint']:
        raise ValueError('La tarea cambió antes de la acción')
    if action in ('pause','resume') and (fresh['progress_permillage']=='1000' or fresh['state'] not in ('running','stopped')):
        raise ValueError('El estado de la descarga cambió')
    r=local.get(BASE+endpoint,params=params,auth=('moviehub',password),timeout=15,allow_redirects=False)
    r.raise_for_status()
    if r.status_code not in (302,303): raise ValueError('BitComet no confirmó la acción')
    after=task_inventory(local,password).get(task)
    if action=='remove':
        if after is not None: raise ValueError('BitComet no confirmó la retirada de la tarea')
        return 'Tarea eliminada; archivos conservados'
    if not after or fingerprint(device,task,after)!=job['expected_fingerprint'] or after['state']!=expected:
        raise ValueError('No se confirmó el estado solicitado; consulta BitComet')
    return 'Tarea pausada' if action=='pause' else 'Tarea reanudada'

def process_controls(session,local,token,url,key,owner,device,password,worker,rows,parse_tasks):
    """Feature is optional until its SQL migration exists; never break the monitor."""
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
                except Exception as exc:
                    status='review'
                    result=str(exc)[:180] if isinstance(exc,ValueError) else 'No se confirmó la acción; verifica BitComet'
                    logging.warning('Task control failed: %s',type(exc).__name__)
                session.patch(endpoint,headers=headers,params={**scope,'id':'eq.'+job['id'],'status':'eq.processing'},
                              json={'status':status,'result':result},timeout=10).raise_for_status()
                # Refresh the list after the action, not the pre-action snapshot.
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
