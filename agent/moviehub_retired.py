"""Automatic retry of exact, retired MovieHub subtitle jobs (no movie download)."""
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

RECOVERABLE={'error','review_language','replacement_review','replacement_waiting',
             'not_checked','queued_retry','waiting','waiting_files','auth_error','translating'}

def ro(path):
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=5)

def candidates(base, live):
    """Only retired jobs with a durable record and no final receipt."""
    if not (base/'history'/'history.sqlite3').is_file() or not (base/'synology.sqlite3').is_file():
        return []
    with closing(ro(base/'history'/'history.sqlite3')) as history:
        rows=history.execute('select id,task_id,payload from records where receipt is null').fetchall()
    result=[]
    for rid,task,raw in rows:
        if task in live: continue
        try:
            if json.loads(raw).get('subtitle_status') in RECOVERABLE:
                result.append((rid,task))
        except (ValueError,TypeError,AttributeError):
            continue
    return result

def exact_pair(base,rid,root,identify):
    from moviehub_synology import read_config,result_for
    from moviehub_plex_backup import contained,read_srt
    from subtitle_job import decode_srt
    with closing(ro(base/'history'/'history.sqlite3')) as history:
        rows=history.execute('select task_id,infohash,receipt,payload from records where id=?',(rid,)).fetchall()
    if len(rows)!=1: raise ValueError('No unique history record')
    task,h,receipt,raw=rows[0]
    record=json.loads(raw)
    if receipt or record.get('subtitle_status') not in RECOVERABLE:
        raise ValueError('History no longer requires recovery')
    if not task.isdigit() or not re.fullmatch(r'[a-fA-F0-9]{40}',h):
        raise ValueError('Task identity not confirmed')
    with closing(ro(base/'synology.sqlite3')) as sync:
        row=sync.execute('select payload,subtitle_status from media where id=? and task_id=?',(rid,task)).fetchone()
    if not row: raise ValueError('Exact manifest missing')
    items=json.loads(row[0]);nas=read_config(base/'subtitles')
    result=result_for(items,nas,row[1])
    if result['files_verified']!=result['files_total']:raise ValueError('NAS original files unconfirmed')
    videos=[x for x in items if x['video']]
    subs=[x for x in items if not x['video'] and x.get('digest') and not x.get('english_archive') and Path(x['path']).suffix.lower()=='.srt']
    if len(videos)!=1 or len(subs)!=1:raise ValueError('Expected one exact original video/SRT pair')
    v,e=videos[0],subs[0]
    video=contained(root,v['path']);source=contained(root,e['path'])
    if not video.is_file() or video.parent==Path(root).resolve() or video.parent!=source.parent:
        raise ValueError('Exact HP video folder unavailable')
    stat=video.stat()
    if stat.st_size!=v['size'] or abs(stat.st_mtime-v['mtime'])>2:raise ValueError('HP video differs from manifest')
    # If the user added another sidecar, leave it untouched and allow the
    # normal NAS Spanish reconciliation rather than generating a competing SRT.
    if any(p!=source and p.suffix.lower()=='.srt' and p.is_file()
           for p in video.parent.iterdir()):
        raise ValueError('Additional local subtitle requires reconciliation')
    raw_srt=read_srt(source)
    if len(raw_srt)!=e['size'] or hashlib.sha256(raw_srt).hexdigest()!=e['digest']:
        raise ValueError('HP subtitle differs from manifest')
    blocks=decode_srt(raw_srt)
    if identify(blocks)!='en':raise ValueError('Original English not confirmed')
    return task,h,video,source,len(blocks),e['digest']

def recover(base,rid,root,identify,inventory,report):
    from subtitle_job import process,prepare_language_pair
    pair=exact_pair(base,rid,root,identify)
    task,h,video,source,count,digest=pair
    if task in inventory():raise ValueError('Task is still in BitComet')
    state=base/'subtitles'
    ident=hashlib.sha256((task+':'+h.lower()+':pair:'+str(video)).encode()).hexdigest()
    directory=state/'retire'/ident
    if (directory/'pending.json').exists() or (directory/'complete.json').exists():
        return None
    key=hashlib.sha256((str(source)+':'+digest).encode()).hexdigest()
    staged=state/'staged'/(key+'.srt')
    process(video,source,state,False,report,allowed_root=video.parent,output_path=staged)
    if exact_pair(base,rid,root,identify)!=pair or task in inventory():
        raise ValueError('Media or task identity changed during recovery')
    return prepare_language_pair(video,source,staged,video.parent,root,state,
                                 task,h,identify,generated=True,archive_english=True,retired_recovery=True)
