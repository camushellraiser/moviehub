"""Direct, authorized video downloads via the existing private queue."""
import base64
import binascii
import ipaddress
import json
import re
import socket
import time
from pathlib import PureWindowsPath
from urllib.parse import unquote, urlsplit
from bitcomet_details import BASE, ROOT, task_inventory, is_http, task_folder

PREFIX=b'MOVIEHUB-DIRECT-V1\n'
VIDEO={'.mp4','.mkv','.avi'}
def parse_url(url):
    if not isinstance(url,str) or len(url)>4096 or any(ord(c)<32 for c in url):
        raise ValueError('URL directa inválida')
    p=urlsplit(url)
    if p.scheme!='https' or not p.hostname or p.username or p.password or p.port not in (None,443) or p.fragment:
        raise ValueError('Usa un enlace HTTPS público sin credenciales')
    name=unquote(p.path.rsplit('/',1)[-1])
    path=PureWindowsPath(name)
    if (len(name)>150 or path.name!=name or path.is_reserved() or
        path.suffix.lower() not in VIDEO or re.search(r'[<>:"/\\|?*\x00-\x1f]',name)
        or name.endswith((' ','.')) or path.stem.endswith((' ','.'))):
        raise ValueError('Se requiere un nombre directo MP4, MKV o AVI válido')
    return p,name

def decode(payload):
    # The existing base64 queue format is compatible with older clients.
    try: raw=base64.b64decode(payload,validate=True)
    except (ValueError,TypeError,binascii.Error): return None
    if not raw.startswith(PREFIX): return None
    if len(raw)>8192: raise ValueError('URL directa demasiado larga')
    obj=json.loads(raw[len(PREFIX):].decode('utf-8'))
    if not isinstance(obj,dict) or set(obj)!={'url'}: raise ValueError('Solicitud directa inválida')
    url=obj['url']
    _,name=parse_url(url)
    return url,name

def public_host(p):
    # Do not intentionally enqueue a LAN or loopback resource.
    addresses=socket.getaddrinfo(p.hostname,443,type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise ValueError('La URL debe resolver a una dirección pública')

class DirectReviewResponse:
    """Use the queue's existing review protocol without falsely claiming NAS duplication."""
    def __init__(self,kind,message):
        self.kind=kind; self.message=message
    def raise_for_status(self):
        return None
    def json(self):
        return dict(error_code='ok',moviehub_start_status='review',
                    moviehub_start_result=self.kind+': '+self.message)

def direct_error(code):
    # Only publish a short protocol code, never the URL, token, or raw server body.
    code=str(code)
    return code if re.fullmatch(r'[A-Za-z0-9_.-]{1,64}',code) else 'DESCONOCIDO'

def add_direct(local,password,url,name,nas_approval,review_response,verified_response,*args,**kwargs):
    from moviehub_nas_guard import check, safe_empty_directory
    from moviehub_autostart import canonical
    p,expected=parse_url(url)
    if expected!=name: raise ValueError('Nombre de video no coincide')
    public_host(p)
    stem=PureWindowsPath(name).stem
    root=ROOT.resolve(strict=True)
    folder=root/stem
    if not folder.resolve().is_relative_to(root) or folder.is_symlink() or getattr(folder,'is_junction',lambda:False)():
        return DirectReviewResponse('LOCAL_COLLISION','La ruta de destino en HP no es verificable.')
    reuse=folder.exists()
    if reuse and not safe_empty_directory(folder,root):
        return DirectReviewResponse('LOCAL_COLLISION','Ya hay archivos o una ruta ocupada en HP: '+stem)
    kind,message=check([name],stem,nas_approval,direct=True)
    if kind!='clear': return review_response(kind,message)
    try: before=task_inventory(local,password)
    except Exception:
        return DirectReviewResponse('DIRECT_UNCONFIRMED','No se pudo consultar BitComet antes del envío HTTPS.')
    if any(canonical(row.get('name',''))==canonical(name) for row in before.values()):
        return DirectReviewResponse('LOCAL_DUPLICATE','Ya existe una tarea con este nombre en BitComet.')
    if reuse:
        # An earlier rejected add can leave an empty folder (also synced to
        # NAS). Reuse it only if no existing task references its location.
        try:
            for other_id in before:
                other=task_folder(local,password,other_id)
                if other.is_relative_to(folder) or folder.is_relative_to(other):
                    return DirectReviewResponse('LOCAL_COLLISION','Otra tarea de BitComet usa la carpeta de HP.')
        except Exception:
            return DirectReviewResponse('DIRECT_UNCONFIRMED','No se pudo verificar si otra tarea usa la carpeta de HP.')
        try:
            latest=task_inventory(local,password)
            identity=lambda items:{k:(v.get('type'),v.get('infohash'),v.get('created_time'),v.get('name')) for k,v in items.items()}
            if identity(latest)!=identity(before):
                return DirectReviewResponse('DIRECT_UNCONFIRMED','Cambió la lista de BitComet antes del envío HTTPS.')
        except Exception:
            return DirectReviewResponse('DIRECT_UNCONFIRMED','No se pudo volver a verificar BitComet.')
    if not args or not isinstance(args[0],str) or not re.fullmatch(re.escape(BASE)+r'/api(?:_v2)?/task/bt/add',args[0]):
        raise ValueError('No se reconoce el endpoint de BitComet instalado')
    endpoint=args[0].replace('/task/bt/add','/task/http/add')
    # Request native HTTP transfer; no fetch on the phone or on Supabase.
    body={'url':url,'save_folder':str(folder),'start_later':False}
    # Do not merge with files that appeared during the NAS scan.
    if reuse:
        if not safe_empty_directory(folder,root):
            return DirectReviewResponse('LOCAL_COLLISION','La carpeta de HP dejó de estar vacía.')
    else:
        try: folder.mkdir(exist_ok=False)
        except OSError: return DirectReviewResponse('LOCAL_COLLISION','No se pudo reservar la carpeta de HP.')
    # A failed/ambiguous POST is never repeated automatically: BitComet may
    # already have created a task. A harmless empty directory can be reused.
    try:
        response=local.post(endpoint,*args[1:],**dict(kwargs,json=body))
    except Exception:
        return DirectReviewResponse('DIRECT_UNCONFIRMED','BitComet no respondió al envío HTTPS; no se confirmó ninguna tarea.')
    try:
        response.raise_for_status()
    except Exception:
        status=direct_error(getattr(response,'status_code','DESCONOCIDO'))
        return DirectReviewResponse('DIRECT_UNCONFIRMED','BitComet devolvió HTTP '+status+' al crear la tarea HTTPS; no se confirmó el envío.')
    try: data=response.json()
    except Exception:
        return DirectReviewResponse('DIRECT_UNCONFIRMED','BitComet no devolvió una respuesta JSON válida para HTTPS.')
    if not isinstance(data,dict):
        return DirectReviewResponse('DIRECT_UNCONFIRMED','Respuesta HTTPS de BitComet no reconocida.')
    if str(data.get('error_code','')).lower()!='ok':
        return DirectReviewResponse('DIRECT_ERROR','BitComet respondió '+direct_error(data.get('error_code','DESCONOCIDO'))+' al crear la tarea HTTPS; no se confirmó el envío.')
    task=str(data.get('task_id',''))
    status='review'; message='Inicio no verificado; consulta BitComet'
    if task.isdigit() and task not in before:
        for _ in range(15):
            row=task_inventory(local,password).get(task)
            if row and is_http(row) and row.get('infohash') and canonical(row.get('name',''))==canonical(name):
                if row['state']=='running' or row['progress_permillage']=='1000':
                    status='done';message='Archivos ya completos' if row['progress_permillage']=='1000' else 'Inicio automático confirmado'
                    break
            time.sleep(1)
    return verified_response(response,dict(data,moviehub_start_status=status,
        moviehub_start_result='BitComet ID: '+task+' · '+message))
