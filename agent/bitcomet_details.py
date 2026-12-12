"""Read completed BitComet task metadata from the authenticated local WebUI."""
from pathlib import Path
from bs4 import BeautifulSoup
import re

BASE='http://127.0.0.1:18549'
ROOT=Path(r'E:\Peliculas')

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
