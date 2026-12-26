"""Read completed BitComet task metadata from the authenticated local WebUI."""
from pathlib import Path
from bs4 import BeautifulSoup
import re
import hashlib

BASE='http://127.0.0.1:18549'
ROOT=Path(r'E:\Peliculas')

HTTP_VIDEO={'.mp4','.mkv','.avi','.mov','.m4v','.webm','.ts','.mpg','.mpeg'}
def is_http(row):
    return str(row.get('type','')).upper() in ('HTTP','HTTPS','HTTP/FTP')

def http_identity(task,row):
    # HTTP tasks have no torrent infohash. Derive a separate identity from
    # the authenticated task ID, creation time and exact local file name.
    name=row.get('name','');created=row.get('created_time','')
    if not (is_http(row) and str(task).isdigit() and created.isdigit() and
            name and Path(name).name==name and not re.search(r'[/\\:]',name) and
            Path(name).suffix.lower() in HTTP_VIDEO):
        return ''
    return hashlib.sha256(('http|'+str(task)+'|'+created+'|'+name).encode()).hexdigest()[:40]

def completed_details(local, password, task_id):
    if not re.fullmatch(r'\d+',str(task_id)):
        raise ValueError('Invalid task ID')
    response=local.get(BASE+'/panel/task_detail',params={'id':task_id},auth=('moviehub',password),timeout=15,allow_redirects=False)
    response.raise_for_status()
    if response.status_code!=200: raise ValueError('Unexpected WebUI response')
    soup=BeautifulSoup(response.text,'html.parser')
    fields={}
    for row in soup.find_all('tr'):
        cells=row.find_all('td',recursive=False)
        if len(cells)==2:
            fields[cells[0].get_text(' ',strip=True).lower()]=cells[1].get_text(' ',strip=True)
    if not fields.get('infohash'):
        row=task_inventory(local,password).get(str(task_id),{})
        if is_http(row):
            identity=http_identity(task_id,row)
            if not identity or row.get('progress_permillage')!='1000' or not row.get('finish_time','').isdigit():
                return None
            loc=next((fields[k] for k in ('save location','save folder','save path','file path') if fields.get(k)),None)
            if not loc: raise ValueError('HTTP save folder not confirmed')
            location=Path(loc).resolve(strict=True)
            folder=location.parent if location.is_file() else location
            video=folder/row['name']
            if (folder==ROOT.resolve() or not folder.is_relative_to(ROOT.resolve()) or
                    not video.is_file() or video.is_symlink() or not video.resolve().is_relative_to(folder) or
                    (location.is_file() and location!=video.resolve()) or
                    not row.get('size','').isdigit() or int(row['size'])<=0 or
                    video.stat().st_size!=int(row['size'])):
                raise ValueError('HTTP video identity or location not confirmed')
            return dict(folder=folder,video=video,status=row.get('state',''),infohash=identity,
                        added_at=row.get('created_time'),finished_at=row.get('finish_time'),kind='HTTP')
    text=soup.get_text(' ',strip=True)
    status=re.search(r'Status:\s*(.*?)\s*\(([\d.]+)%\)',text,re.I)
    if not status or float(status.group(2))!=100 or not fields.get('finish time'):
        return None
    folder=Path(fields['save location']).resolve(strict=True)
    if not folder.is_relative_to(ROOT.resolve()) or folder==ROOT.resolve():
        raise ValueError('Unsafe or ambiguous download location')
    return dict(folder=folder,status=status.group(1).lower(),infohash=fields.get('infohash','').split()[0] if fields.get('infohash') else '',added_at=fields.get('added time'),finished_at=fields.get('finish time'))

def candidates(details):
    """Only return unambiguous video/SRT pairs. Never delete torrent files."""
    folder=details['folder']
    if not folder.is_dir(): return []
    videos=[p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in ('.mkv','.mp4','.avi')]
    if len(videos)!=1: return []
    subs=[p for p in folder.iterdir() if p.is_file() and p.suffix.lower()=='.srt']
    if len(subs)!=1: return []
    source=subs[0]
    if not re.search(r'(?:^|[ ._-])(?:en|eng|english)(?:[ ._-]|$)',source.stem,re.I): return []
    return [(videos[0],source)]


def completed_files(local,password,task_id,folder):
    if not re.fullmatch(r'\d+',str(task_id)): raise ValueError('Invalid task ID')
    row=task_inventory(local,password).get(str(task_id),{})
    if is_http(row):
        details=completed_details(local,password,task_id)
        if not details or details['folder']!=Path(folder).resolve() or details['infohash']!=http_identity(task_id,row):
            return []
        video=details['video']
        # HTTP downloads only list the video. User-supplied SRTs are discovered
        # in this exact, verified movie folder; no recursive or library-wide scan.
        entries=[p for p in video.parent.iterdir() if p.is_file() and not p.is_symlink()]
        if sum(p.suffix.lower() in HTTP_VIDEO for p in entries)!=1:
            raise ValueError('HTTP movie folder contains multiple videos')
        return [video]+sorted(p for p in entries if p.suffix.lower()=='.srt')
    r=local.get(BASE+'/panel/task_detail',params={'id':task_id,'show':'files'},auth=('moviehub',password),timeout=15,allow_redirects=False)
    r.raise_for_status()
    if r.status_code!=200: raise ValueError('Unexpected WebUI response')
    soup=BeautifulSoup(r.text,'html.parser')
    files=[]
    for row in soup.find_all('tr'):
        cells=row.find_all('td',recursive=False)
        if len(cells)<4: continue
        priority,progress,name=[c.get_text(' ',strip=True) for c in cells[:3]]
        if priority.lower()=='banned' or progress!='100%': continue
        path=(folder/name).resolve()
        if not path.is_relative_to(folder) or not path.is_file(): continue
        files.append(path)
    return files


def task_inventory(local,password):
    """Require the full authenticated task inventory; fail closed on unknown formats."""
    import xml.etree.ElementTree as ET
    r=local.get(BASE+'/panel/task_list_xml',auth=('moviehub',password),timeout=15,allow_redirects=False)
    r.raise_for_status()
    if r.status_code!=200 or len(r.content)>8*1024*1024: raise ValueError('Unexpected task inventory')
    root=ET.fromstring(r.content)
    if root.tag!='task_list': raise ValueError('Unexpected task inventory format')
    count=root.findtext('total_task_num')
    tasks=root.findall('.//task')
    if count is None or not count.isdigit() or int(count)!=len(tasks):
        raise ValueError('Incomplete task inventory')
    result={}
    for t in tasks:
        ident=t.findtext('id','')
        if not ident.isdigit() or ident in result: raise ValueError('Invalid task inventory ID')
        result[ident]={k:t.findtext(k,'') for k in ('type','infohash','infohash_v2','progress_permillage','state','created_time','finish_time','size','name')}
        if is_http(result[ident]):
            result[ident]['infohash']=http_identity(ident,result[ident])
    return result


def task_folder(local,password,task_id):
    if not re.fullmatch(r'\d+',str(task_id)): raise ValueError('Invalid task ID')
    r=local.get(BASE+'/panel/task_detail',params={'id':task_id},auth=('moviehub',password),timeout=15,allow_redirects=False)
    r.raise_for_status()
    if r.status_code!=200: raise ValueError('Unexpected detail response')
    soup=BeautifulSoup(r.text,'html.parser')
    for row in soup.find_all('tr'):
        cells=row.find_all('td',recursive=False)
        if len(cells)==2 and cells[0].get_text(' ',strip=True).lower()=='save location':
            value=cells[1].get_text(' ',strip=True)
            if value and Path(value).is_absolute():
                p=Path(value).resolve()
                return p.parent if p.is_file() else p
    raise ValueError('Cannot verify another task folder')


def retire_only(local,password,task_id,infohash,folder,allow_remove=True):
    """Remove only the verified completed task, never its files.

    Verify the full list before and after; never guess on an unexpected response.
    """
    task_id=str(task_id)
    if not task_id.isdigit() or not re.fullmatch(r'[0-9a-fA-F]{40}',infohash):
        raise ValueError('Cannot verify task identity')
    infohash=infohash.lower()
    folder=Path(folder).resolve(strict=True)
    inventory=task_inventory(local,password)
    current=inventory.get(task_id)
    if current:
        if not allow_remove: raise ValueError('Task reappeared after subtitle replacement')
        if (current['type']!='BT' and not is_http(current)) or current['infohash'].lower()!=infohash or current['progress_permillage']!='1000':
            raise ValueError('Task identity or completion changed')
        details=completed_details(local,password,task_id)
        if not details or details['folder']!=folder or details['infohash'].lower()!=infohash:
            raise ValueError('Task details changed')
    for ident,other in inventory.items():
        if ident==task_id: continue
        if other['infohash'].lower()==infohash:
            raise ValueError('Another task references the same torrent')
        other_folder=task_folder(local,password,ident)
        if other_folder.is_relative_to(folder) or folder.is_relative_to(other_folder):
            raise ValueError('Another task may reference the media folder')
    if current:
        # Recheck immediately before the only task-only removal operation.
        latest=task_inventory(local,password)
        identity=lambda items:{k:(v['type'],v['infohash']) for k,v in items.items()}
        if identity(latest)!=identity(inventory) or latest.get(task_id)!=current:
            raise ValueError('Task inventory changed before removal')
        r=local.get(BASE+'/panel/task_delete',params={'id':task_id,'action':'delete_task'},
                    auth=('moviehub',password),timeout=15,allow_redirects=False)
        r.raise_for_status()
        if r.status_code not in (302,303):
            raise ValueError('Task-only removal not confirmed')
    after=task_inventory(local,password)
    if task_id in after or any(t['infohash'].lower()==infohash for t in after.values()):
        raise ValueError('Task is still present')
    # Detect any newly added task before proceeding to modify a subtitle.
    if {k:(v['type'],v['infohash']) for k,v in after.items()} != {k:(v['type'],v['infohash']) for k,v in inventory.items() if k!=task_id}:
        raise ValueError('Task inventory changed')
