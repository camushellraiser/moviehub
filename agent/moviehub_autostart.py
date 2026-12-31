"""Fail-closed automatic start for newly added, verified personal download tasks."""
import base64
import hashlib
import re
import time
import unicodedata
from collections import Counter
from bs4 import BeautifulSoup
from bitcomet_details import BASE, task_inventory

ACTIVE_PRIORITIES={'normal','high','low','highest','lowest','download','download first','download last'}
INACTIVE_PRIORITIES={'banned','skip','skipped','do not download',"don't download"}

def canonical(name):
    return unicodedata.normalize('NFC',name.replace('\\','/')).casefold()

def manifest(payload, with_root=False, with_sizes=False):
    raw=base64.b64decode(payload,validate=True)
    if not raw or len(raw)>8*1024*1024: raise ValueError('Metadatos fuera del límite')
    pos=0; info_span=None
    def read(depth=0):
        nonlocal pos,info_span
        if depth>50 or pos>=len(raw): raise ValueError('Metadatos inválidos')
        c=raw[pos:pos+1]
        if c==b'i':
            end=raw.index(b'e',pos+1); x=int(raw[pos+1:end]);pos=end+1;return x
        if c in (b'l',b'd'):
            pos+=1; out=[] if c==b'l' else {}
            while pos<len(raw) and raw[pos:pos+1]!=b'e':
                if c==b'l':out.append(read(depth+1))
                else:
                    k=read(depth+1)
                    if not isinstance(k,bytes) or k in out: raise ValueError('Metadatos ambiguos')
                    begin=pos;out[k]=read(depth+1)
                    if depth==0 and k==b'info':info_span=(begin,pos)
            if pos>=len(raw):raise ValueError('Metadatos incompletos')
            pos+=1;return out
        end=raw.index(b':',pos)
        digits=raw[pos:end]
        if not digits or not digits.isdigit() or len(digits)>9:raise ValueError('Longitud inválida')
        n=int(digits);pos=end+1;end=pos+n
        if end>len(raw):raise ValueError('Longitud inválida')
        x=raw[pos:end];pos=end;return x
    top=read()
    if pos!=len(raw) or not isinstance(top,dict) or not info_span:raise ValueError('Metadatos inválidos')
    info=top[b'info']
    def decode(x):return x.decode('utf-8')
    if isinstance(info.get(b'files'),list):
        names=['/'.join(map(decode,f.get(b'path.utf-8',f.get(b'path')))) for f in info[b'files']]
        lengths=[f.get(b'length') for f in info[b'files']]
    elif isinstance(info.get(b'length'),int):
        names=[decode(info.get(b'name.utf-8',info.get(b'name')))]
        lengths=[info[b'length']]
    else:raise ValueError('No se puede verificar el formato de archivos')
    if not names or len(set(map(canonical,names)))!=len(names):raise ValueError('Archivos ambiguos')
    infohash=hashlib.sha1(raw[slice(*info_span)]).hexdigest()
    if with_root:
        root=decode(info.get(b'name.utf-8',info.get(b'name'))) if isinstance(info.get(b'files'),list) else ''
        if with_sizes:
            if any(type(n) is not int or not 0<=n<2**63 for n in lengths):
                raise ValueError('Tamaños de torrent no verificables')
            return names,infohash,root,dict(zip(names,lengths))
        return names,infohash,root
    return names,infohash

def selected_files(local,password,task):
    r=local.get(BASE+'/panel/task_detail',params={'id':task,'show':'files'},auth=('moviehub',password),timeout=15,allow_redirects=False)
    r.raise_for_status()
    if r.status_code!=200:raise ValueError('No se pudo verificar la lista de archivos')
    result=[]
    for row in BeautifulSoup(r.text,'html.parser').find_all('tr'):
        cells=row.find_all('td',recursive=False)
        if len(cells)<4:continue
        priority,progress,name=[c.get_text(' ',strip=True) for c in cells[:3]]
        if not re.fullmatch(r'\d+(?:\.\d+)?\s*%',progress):continue
        priority=priority.casefold()
        if priority not in ACTIVE_PRIORITIES|INACTIVE_PRIORITIES:raise ValueError('Prioridad de archivo no reconocida')
        if not name:raise ValueError('Nombre de archivo vacío')
        result.append((canonical(name),priority in ACTIVE_PRIORITIES))
    if not result:raise ValueError('Lista de archivos vacía')
    return result

class VerifiedResponse:
    def __init__(self,response,data):
        self.response=response;self.data=data
    def raise_for_status(self):return self.response.raise_for_status()
    def json(self):return self.data

class NasReviewResponse:
    """No BitComet request occurred; preserve the existing queue status protocol."""
    def __init__(self,kind,message):
        self.kind=kind;self.message=message
    def raise_for_status(self):return None
    def json(self):
        return dict(error_code='ok',moviehub_start_status='review',
                    moviehub_start_result='NAS_'+self.kind.upper()+': '+self.message)

def add_verified(local,password,*args,nas_approval=None,**kwargs):
    """Request native auto-start; only fall back for a verified newly added task."""
    body=kwargs.get('json')
    if not isinstance(body,dict) or body.get('start_later') is not True or not password:
        raise ValueError('No se puede verificar una tarea nueva')
    from moviehub_direct import decode, add_direct
    direct=decode(body['torrent_file'])
    if direct:
        if body.get('file_selection')!='1':
            raise ValueError('Selección directa inválida')
        return add_direct(local,password,*direct,nas_approval,NasReviewResponse,VerifiedResponse,*args,**kwargs)
    names,infohash,root_name,sizes=manifest(body['torrent_file'],with_root=True,with_sizes=True)
    mask=body['file_selection']
    if not isinstance(mask,str) or len(mask)!=len(names) or set(mask)-{'0','1'} or '1' not in mask:
        raise ValueError('Selección de archivos inválida')
    from moviehub_nas_guard import check
    kind,message=check([name for name,bit in zip(names,mask) if bit=='1'],root_name,nas_approval,torrent_sizes=sizes)
    if kind!='clear':
        return NasReviewResponse(kind,message)
    wanted=Counter((canonical(name),bit=='1') for name,bit in zip(names,mask))
    before=task_inventory(local,password)
    if any(row.get("infohash","").lower()==infohash for row in before.values()):
        raise ValueError("Ya existe una tarea para estos metadatos; no se modificó")
    # Keep the exact user-selected file mask and let BitComet start natively.
    kwargs=dict(kwargs,json=dict(body,start_later=False))
    response=local.post(*args,**kwargs)
    response.raise_for_status()
    data=response.json()
    if str(data.get('error_code','')).lower()!='ok':return VerifiedResponse(response,data)
    task=str(data.get('task_id',''))
    status='review';result='BitComet ID: '+task+' · Inicio no verificado'
    try:
        if not task.isdigit() or task in before:raise ValueError('Tarea duplicada o ID no verificable; no se reanudó')
        expected=None
        for attempt in range(12):
            row=task_inventory(local,password).get(task)
            if row and row['infohash'].lower()==infohash:
                expected=row;break
            time.sleep(1)
        if not expected or expected['type']!='BT' or not expected['created_time'].isdigit() or expected['state'] not in ('running','stopped') and expected['progress_permillage']!='1000':
            raise ValueError('No se confirmó la identidad de la nueva tarea')
        if any(row.get('infohash','').lower()==infohash for row in before.values()):
            raise ValueError('Ya existía una tarea para estos metadatos')
        identity=lambda x:(x.get('type'),x.get('infohash','').lower(),x.get('created_time'))
        def current_task():
            row=task_inventory(local,password).get(task)
            if not row or identity(row)!=identity(expected):
                raise ValueError('La tarea cambió antes de confirmar el inicio')
            return row
        def confirmed(row):
            return row['state']=='running' or row['progress_permillage']=='1000'
        # Native auto-start is authoritative; do not send an extra start.
        fresh=expected
        for attempt in range(8):
            if confirmed(fresh): break
            time.sleep(.5)
            fresh=current_task()
        if not confirmed(fresh):
            # Older builds may still create a stopped task. Fall back only
            # when its original selection and identity can be verified.
            selection_ok=False
            for attempt in range(10):
                fresh=current_task()
                if confirmed(fresh):break
                if fresh['state']!='stopped':raise ValueError('Estado de inicio inesperado')
                try:
                    selection_ok=Counter(selected_files(local,password,task))==wanted
                except ValueError:
                    selection_ok=False
                if selection_ok:break
                time.sleep(1)
            fresh=current_task()
            if not confirmed(fresh):
                if not selection_ok or fresh['state']!='stopped':
                    raise ValueError('No se confirmó la selección de archivos; tarea detenida')
                r=local.get(BASE+'/panel/task_action',params={'id':task,'action':'start'},auth=('moviehub',password),timeout=15,allow_redirects=False)
                r.raise_for_status()
                if r.status_code not in (302,303):raise ValueError('BitComet no confirmó el comando de inicio')
                for attempt in range(15):
                    fresh=current_task()
                    if confirmed(fresh):break
                    time.sleep(1)
        if not confirmed(fresh):raise ValueError('No se confirmó el inicio; consulta Descargas')
        status='done'
        result='BitComet ID: '+task+' · '+('Archivos ya completos' if fresh['progress_permillage']=='1000' else 'Inicio automático confirmado')
    except Exception as exc:
        result='BitComet ID: '+task+' · '+(str(exc)[:150] if isinstance(exc,ValueError) else 'No se confirmó el inicio; consulta Descargas')
    data=dict(data,moviehub_start_status=status,moviehub_start_result=result)
    return VerifiedResponse(response,data)

def queue_result(data):
    return data.get('moviehub_start_status','review'),data.get('moviehub_start_result','BitComet ID: '+str(data.get('task_id',''))+' · Inicio no verificado')

