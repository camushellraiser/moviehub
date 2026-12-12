"""Background subtitle worker for completed, explicitly authorized MovieHub tasks."""
import logging
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from bitcomet_details import completed_details, completed_files
from subtitle_job import process, decode_srt
import requests

def name_hint(path):
    name=unicodedata.normalize('NFKD',path.stem).encode('ascii','ignore').decode().lower()
    words=re.sub(r'[^a-z0-9]+',' ',name)
    tokens=set(words.split())
    latin=bool(tokens & {'latino','latam','latina','mexico','mexican','419','mexicano'}) or 'es mx' in words or 'latin america' in words or 'latin american' in words
    spanish=latin or bool(tokens & {'es','spa','esp','spanish','espanol','castellano'})
    forced=bool(tokens & {'forced','forzado','forzados','commentary','comentarios','sample'})
    return latin,spanish,forced

def subtitle_language(blocks):
    from langdetect import detect_langs, DetectorFactory
    from langdetect.lang_detect_exception import LangDetectException
    DetectorFactory.seed=0
    step=max(1,len(blocks)//100)
    sample=' '.join(re.sub(r'<[^>]+>','',b[2]) for b in blocks[::step][:100])
    if sum(c.isalpha() for c in sample)<80:
        return None
    try:
        result=detect_langs(sample)
    except LangDetectException:
        return None
    return result[0].lang if result and result[0].prob>=0.85 else None

def select_subtitle(video, subs, identify=subtitle_language):
    """Rank real SRT contents, using filename hints only as tie-breakers."""
    candidates=[]
    uncertain_spanish=False
    for source in sorted(set(subs)):
        latin,spanish_hint,forced=name_hint(source)
        try:
            blocks=decode_srt(source.read_bytes())
        except (OSError,UnicodeError,ValueError):
            uncertain_spanish |= spanish_hint
            continue
        lang=identify(blocks)
        if lang not in ('es','en'):
            uncertain_spanish |= lang is None and spanish_hint
            continue
        score=(lang!='es',forced,not latin if lang=='es' else False,
               source.parent!=video.parent,-len(blocks),str(source).casefold())
        candidates.append((score,source,lang,len(blocks)))
    if not candidates:
        return None, 'review_language' if uncertain_spanish else 'no_supported_language'
    best=min(candidates,key=lambda x:x[0])
    # Never translate an English file if a potentially Spanish SRT could not be verified.
    if best[2]=='en' and uncertain_spanish:
        return None,'review_language'
    return best[1:],None

class SubtitleWorker:
    def __init__(self,password):
        self.password=password
        self.pool=ThreadPoolExecutor(max_workers=1)
        self.future=None
        self.seen=set()
        self.retry_at={}
        self.progress={}
    def report(self,task,status,done=0,total=0):
        self.progress[task]=dict(subtitle_status=status,subtitle_done=done,subtitle_total=total)
    def snapshot(self,rows):
        for row in rows:
            row.update(self.progress.get(str(row['task_id']),{}))
        return rows
    def tick(self,rows):
        if self.future and not self.future.done(): return
        if self.future:
            try: self.future.result()
            except Exception: logging.exception('Subtitle worker failed')
            self.future=None
        for row in rows:
            if float(row.get('progress',0))!=100: continue
            task=str(row['task_id'])
            if task in self.seen or time.monotonic()<self.retry_at.get(task,0): continue
            self.seen.add(task)
            self.future=self.pool.submit(self.safe_run,task)
            break
    def safe_run(self,task):
        try:
            self.run(task)
            if task in self.seen: self.retry_at.pop(task,None)
        except (requests.ConnectionError,requests.Timeout,requests.HTTPError) as exc:
            # A short outage must not discard the checkpoint or block other jobs.
            previous=self.progress.get(task,{})
            code=exc.response.status_code if isinstance(exc,requests.HTTPError) and exc.response is not None else None
            status='auth_error' if code in (401,403) else 'waiting'
            self.report(task,status,previous.get('subtitle_done',0),previous.get('subtitle_total',0))
            self.retry_at[task]=time.monotonic()+(300 if status=='auth_error' else 60)
            self.seen.discard(task)
            logging.warning('Subtitle service unavailable; retry scheduled (HTTP %s)',code)
        except Exception:
            previous=self.progress.get(task,{})
            self.report(task,'error',previous.get('subtitle_done',0),previous.get('subtitle_total',0))
            logging.exception('Subtitle task failed')
    def run(self,task):
        with requests.Session() as local:
            local.trust_env=False
            details=completed_details(local,self.password,task)
            if not details:
                self.report(task,'waiting_files')
                self.retry_at[task]=time.monotonic()+60
                self.seen.discard(task)
                return
            files=completed_files(local,self.password,task,details['folder'])
            videos=[p for p in files if p.suffix.lower() in ('.mp4','.mkv','.avi')]
            subs=[p for p in files if p.suffix.lower()=='.srt']
            if len(videos)!=1:
                self.report(task,'multiple_videos' if videos else 'waiting_files')
                if not videos:
                    self.retry_at[task]=time.monotonic()+60
                    self.seen.discard(task)
                return
            if not subs:
                self.report(task,'no_subtitles')
                return
            video=videos[0]
            selected,status=select_subtitle(video,subs)
            if not selected:
                self.report(task,status)
                return
            source,language,count=selected
            if language=='es':
                self.report(task,'spanish',count,count)
                return
            process(video,source,Path.home()/'.moviehub'/'subtitles',False,
                    lambda status,done,total:self.report(task,status,done,total),
                    allowed_root=details['folder'])
