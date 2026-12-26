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
from bitcomet_details import BASE, ROOT, task_inventory, is_http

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

def add_direct(local,password,url,name,nas_approval,review_response,verified_response,*args,**kwargs):
    from moviehub_nas_guard import check
    from moviehub_autostart import canonical
    p,expected=parse_url(url)
    if expected!=name: raise ValueError('Nombre de video no coincide')
    public_host(p)
    stem=PureWindowsPath(name).stem
    root=ROOT.resolve(strict=True)
    folder=root/stem
    if not folder.resolve().is_relative_to(root) or folder.exists():
        return review_response('collision','Ya existe la carpeta de destino local: '+stem)
    kind,message=check([name],stem,nas_approval,direct=True)
    if kind!='clear': return review_response(kind,message)
    before=task_inventory(local,password)
    if any(canonical(row.get('name',''))==canonical(name) for row in before.values()):
        return review_response('duplicate','Ya existe una tarea con este nombre de video.')
    if not args or not isinstance(args[0],str) or not re.fullmatch(re.escape(BASE)+r'/api(?:_v2)?/task/bt/add',args[0]):
        raise ValueError('No se reconoce el endpoint de BitComet instalado')
    endpoint=args[0].replace('/task/bt/add','/task/http/add')
    # Request native HTTP transfer; no fetch on the phone or on Supabase.
    body={'url':url,'save_folder':str(folder),'start_later':False}
    folder.mkdir(exist_ok=False)
    response=local.post(endpoint,*args[1:],**dict(kwargs,json=body))
    response.raise_for_status()
    data=response.json()
    if str(data.get('error_code','')).lower()!='ok': return verified_response(response,data)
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
