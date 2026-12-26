"""Durable, private history of completed tasks and subtitle processing receipts.

The local SQLite outbox survives reboots and Supabase outages. No media paths,
magnet links, credentials or subtitle text are sent to the history table.
"""
import hashlib
import json
import logging
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from bitcomet_details import task_inventory

TERMINAL={'spanish','replaced','ready','no_subtitles','no_supported_language','review_language',
          'error','multiple_videos','replacement_review','replacement_waiting','auth_error'}

def now():
    return datetime.now(timezone.utc).isoformat()

def epoch(value):
    try:
        n=int(value)
        if not 0 < n <= int(datetime.now(timezone.utc).timestamp())+86400: return None
        return datetime.fromtimestamp(n,timezone.utc).isoformat()
    except (ValueError,TypeError,OverflowError,OSError):
        return None

def quality(name):
    m=re.search(r'(?<![a-zA-Z0-9])(2160p|1080p|720p|480p|4k|8k|4320p)(?![a-zA-Z0-9])',name,re.I)
    if not m: return None
    return {'4k':'2160p','8k':'4320p'}.get(m.group(1).lower(),m.group(1).lower())

def title_from(name):
    name=re.sub(r'\.(?:mp4|mkv|avi|mov|webm|m4v|ts|mpg|mpeg)$','',str(name or '').strip(),flags=re.I)
    if not name or name.lower().startswith('magnet:'): return None
    # Keep the recognizable title/year; quality is stored separately.
    cleaned=re.split(r'\s*\[?(?<![a-zA-Z0-9])(?:2160p|1080p|720p|480p|4k|8k|4320p)(?![a-zA-Z0-9])',name,maxsplit=1,flags=re.I)[0]
    cleaned=cleaned.strip(' ._-[')
    if ' ' not in cleaned: cleaned=cleaned.replace('.',' ')
    return (cleaned or name)[:500]

def nonnegative(value):
    try: return max(0,min(int(value),9223372036854775807))
    except (TypeError,ValueError,OverflowError): return 0

class History:
    def __init__(self,state):
        state=Path(state)
        state.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(state/'history.sqlite3',timeout=5)
        self.db.execute('''create table if not exists records(
            id text primary key, task_id text not null, infohash text not null,
            receipt text unique, payload text not null, dirty integer not null default 1)''')
        self.db.commit()
    def close(self): self.db.close()
    def old(self,key):
        row=self.db.execute('select payload from records where id=?',(key,)).fetchone()
        return json.loads(row[0]) if row else None
    def save(self,record,infohash,receipt=None):
        key=record['history_id']
        old=self.old(key)
        record=dict(record)
        record.pop('updated_at',None)
        previous=dict(old or {})
        previous.pop('updated_at',None)
        if old and record==previous and not receipt: return
        # A receipt link can be attached even if the public payload is unchanged.
        changed=record!=previous
        record['updated_at']=now() if changed else old['updated_at']
        raw=json.dumps(record,ensure_ascii=False,sort_keys=True)
        self.db.execute('''insert into records(id,task_id,infohash,receipt,payload,dirty) values(?,?,?,?,?,1)
            on conflict(id) do update set task_id=excluded.task_id,infohash=excluded.infohash,
            receipt=coalesce(excluded.receipt,records.receipt),payload=excluded.payload,
            dirty=case when records.payload=excluded.payload then records.dirty else 1 end''',
            (key,record['task_id'],infohash,receipt,raw))
    def capture(self,rows,inventory,worker,device,fingerprint):
        for row in rows:
            task=str(row['task_id'])
            item=inventory.get(task,{})
            if item.get('progress_permillage')!='1000': continue
            key=fingerprint(device,task,item)
            name=item.get('name') or row.get('name')
            title=title_from(name)
            if not key or not title: continue
            previous=self.old(key)
            status=worker.progress.get(task,{})
            old=previous or {}
            state=status.get('subtitle_status') or old.get('subtitle_status') or 'not_checked'
            done=nonnegative(status.get('subtitle_done',old.get('subtitle_done',0)))
            total=nonnegative(status.get('subtitle_total',old.get('subtitle_total',0)))
            # Never downgrade a verified replacement to an earlier status.
            if old.get('subtitle_status')=='replaced':
                state='replaced';done=old['subtitle_done'];total=old['subtitle_total']
            processed=old.get('processed_at')
            if state in TERMINAL and (not processed or state!=old.get('subtitle_status')):
                processed=now()
            record=dict(history_id=key,task_id=task,title=title,quality=quality(name),
                        size_bytes=nonnegative(item.get('size') or row.get('size_bytes')),
                        size_kind='task',added_at=epoch(item.get('created_time')) or old.get('added_at'),
                        completed_at=epoch(item.get('finish_time')) or old.get('completed_at'),
                        processed_at=processed,recorded_at=old.get('recorded_at') or now(),
                        source='live',subtitle_status=state,subtitle_done=min(done,total),subtitle_total=total)
            h=(item.get('infohash') or '').lower()
            self.save(record,h)
        self.db.commit()
    def recover_receipts(self,receipt_root,device):
        for receipt in Path(receipt_root).glob('*/complete.json'):
            try:
                marker=receipt.parent.name
                if not re.fullmatch(r'[a-f0-9]{64}',marker): continue
                if self.db.execute('select 1 from records where receipt=?',(marker,)).fetchone(): continue
                data=json.loads(receipt.read_text(encoding='utf-8'))
                task=str(data['task']);h=str(data['infohash']).lower()
                if not task.isdigit() or not re.fullmatch(r'[a-f0-9]{40}',h): continue
                name=PureWindowsPath(data['video']).stem
                title=title_from(name)
                if not title: continue
                matches=self.db.execute('select id from records where task_id=? and infohash=? and receipt is null',(task,h)).fetchall()
                key=matches[0][0] if len(matches)==1 else hashlib.sha256((device+'|receipt|'+marker).encode()).hexdigest()
                old=self.old(key) or {}
                count=nonnegative(data['total'])
                # Existing receipts predate this feature; their mtime is the
                # recorded receipt time, not a fabricated download finish date.
                stamp=datetime.fromtimestamp(receipt.stat().st_mtime,timezone.utc).isoformat()
                record=dict(history_id=key,task_id=task,title=old.get('title') or title,
                            quality=old.get('quality') or quality(name),
                            size_bytes=old.get('size_bytes') or nonnegative(data['video_size']),
                            size_kind=old.get('size_kind') or 'video',added_at=old.get('added_at'),
                            completed_at=old.get('completed_at'),processed_at=stamp,
                            recorded_at=old.get('recorded_at') or stamp,
                            source=old.get('source') or 'receipt',subtitle_status=('spanish' if data.get('subtitle_status')=='spanish' else 'replaced'),
                            subtitle_done=count,subtitle_total=count)
                self.save(record,h,marker)
            except (OSError,ValueError,KeyError,TypeError,OverflowError):
                logging.warning('Unreadable MovieHub history receipt; retained for review')
        self.db.commit()
    def upload(self,session,url,key,token,owner,device):
        pending=self.db.execute('select id,payload from records where dirty=1 order by rowid limit 100').fetchall()
        if not pending: return
        payload=[dict(json.loads(raw),owner_id=owner,device_id=device) for _,raw in pending]
        r=session.post(url+'/rest/v1/moviehub_history',
            params={'on_conflict':'device_id,history_id'},
            headers={'apikey':key,'Authorization':'Bearer '+token,'Prefer':'resolution=merge-duplicates,return=minimal'},
            json=payload,timeout=10)
        if r.status_code in (400,401,403,404):
            if r.status_code!=404: logging.warning('MovieHub history upload rejected: HTTP %s',r.status_code)
            return
        r.raise_for_status()
        self.db.executemany('update records set dirty=0 where id=? and payload=?',pending)
        self.db.commit()

def sync_history(session,local,token,url,key,owner,device,password,worker,rows,fingerprint):
    with closing(History(worker.state.parent/'history')) as history:
        try:
            inventory=task_inventory(local,password)
            history.capture(rows,inventory,worker,device,fingerprint)
            # Only expose an authoritative full list, never a partial/failed response.
            response=session.patch(url+'/rest/v1/moviehub_devices',params={'id':'eq.'+device},
                headers={'apikey':key,'Authorization':'Bearer '+token,'Prefer':'return=minimal'},
                json={'live_task_ids':sorted(inventory),'tasks_snapshot_at':now()},timeout=10)
            if response.status_code not in (400,401,403,404): response.raise_for_status()
        except Exception as exc:
            logging.warning('MovieHub live history capture unavailable: %s',type(exc).__name__)
        history.recover_receipts(worker.state/'retire',device)
        history.upload(session,url,key,token,owner,device)
