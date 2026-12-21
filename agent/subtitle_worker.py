"""Background subtitle worker for completed, explicitly authorized MovieHub tasks."""
import hashlib
import json
import logging
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from bitcomet_details import ROOT, completed_details, completed_files, retire_only
from subtitle_job import process, decode_srt, prepare_language_pair, finish_language_pair, atomic
from subtitle_quality import QualityError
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
        self.active_task=None
        self.seen=set()
        self.retry_at={}
        self.quality_retries={}
        self.progress={}
        self.state=Path.home()/'.moviehub'/'subtitles'
        self.journal_retry={}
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
            self.active_task=None
        # A pending replacement is recoverable even after the task is removed.
        for journal in sorted((self.state/'retire').glob('*/pending.json')):
            if time.monotonic()<self.journal_retry.get(journal,0): continue
            try: self.active_task=str(json.loads(journal.read_text(encoding='utf-8'))['task'])
            except Exception: self.active_task=None
            self.future=self.pool.submit(self.safe_finalize,journal)
            return
        # Prefer interrupted translations before newly completed tasks.
        # Markers contain only the local task ID and its verified infohash.
        rows=sorted(rows,key=lambda row:not self.resume_marker(str(row['task_id'])).is_file())
        for row in rows:
            if float(row.get('progress',0))!=100: continue
            task=str(row['task_id'])
            if task in self.seen or time.monotonic()<self.retry_at.get(task,0): continue
            self.seen.add(task)
            self.active_task=task
            self.future=self.pool.submit(self.safe_run,task)
            break
    def resume_marker(self,task):
        task=str(task)
        if not task.isdigit(): raise ValueError('Invalid task ID')
        return self.state/'resume'/(task+'.json')
    def clear_resume(self,task):
        self.resume_marker(task).unlink(missing_ok=True)
    def mark_resume(self,task,infohash):
        path=self.resume_marker(task)
        path.parent.mkdir(parents=True,exist_ok=True)
        atomic(path,json.dumps({'task':str(task),'infohash':str(infohash).lower()}))
    def busy_for(self,task):
        return self.active_task==str(task) and self.future is not None and not self.future.done()
    def journals_for(self,task):
        matches=[]
        for journal in (self.state/'retire').glob('*/pending.json'):
            try:
                if str(json.loads(journal.read_text(encoding='utf-8'))['task'])==str(task):
                    matches.append(journal)
            except Exception:
                # An unreadable pending journal is not safe to discard.
                raise ValueError('Pending subtitle journal requires review')
        return matches
    def retry(self,task):
        task=str(task)
        if self.busy_for(task): raise ValueError('Subtitle processing is already active')
        previous=self.progress.get(task,{})
        if previous.get('subtitle_status') not in ('error','waiting','auth_error','replacement_waiting','replacement_review','waiting_files','review_language'):
            raise ValueError('No retryable subtitle state')
        for journal in self.journals_for(task): self.journal_retry.pop(journal,None)
        self.seen.discard(task)
        self.retry_at.pop(task,None)
        self.quality_retries.pop(task,None)
        self.report(task,'queued_retry',previous.get('subtitle_done',0),previous.get('subtitle_total',0))
    def safe_run(self,task):
        try:
            self.run(task)
            if task in self.seen:
                self.retry_at.pop(task,None)
                self.quality_retries.pop(task,None)
        except QualityError:
            previous=self.progress.get(task,{})
            attempt=self.quality_retries.get(task,0)
            if attempt<2:
                self.quality_retries[task]=attempt+1
                self.retry_at[task]=time.monotonic()+60*(attempt+1)
                self.seen.discard(task)
                self.report(task,'queued_retry',previous.get('subtitle_done',0),previous.get('subtitle_total',0))
                logging.warning('Subtitle QA recovery retry %d/2 scheduled',attempt+1)
            else:
                self.report(task,'error',previous.get('subtitle_done',0),previous.get('subtitle_total',0))
                logging.exception('Subtitle quality still requires review after bounded recovery')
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
    def safe_finalize(self,journal):
        task=None
        total=0
        try:
            data=json.loads(journal.read_text(encoding='utf-8'))
            task=data['task']
            total=data['total']
            if data.get('mode')!='language_pair':
                self.report(task,'replacement_review',total,total)
                self.journal_retry[journal]=float('inf')
                return
            self.report(task,'finalizing',total,total)
            with requests.Session() as local:
                local.trust_env=False
                finish_language_pair(journal,ROOT,lambda task,infohash,folder,allow_remove:
                                   retire_only(local,self.password,task,infohash,folder,allow_remove))
            self.report(task,data['subtitle_status'],total,total)
            self.clear_resume(task)
            self.journal_retry.pop(journal,None)
            self.seen.add(task)
            logging.info('Subtitle replacement complete; original backed up and task retired')
        except QualityError:
            if task: self.report(task,'error',0,total)
            self.journal_retry[journal]=float('inf')
            if task: self.seen.add(task)
            logging.exception('Subtitle quality failed; originals retained')
        except Exception:
            if task: self.report(task,'replacement_waiting',total,total)
            self.journal_retry[journal]=time.monotonic()+300
            if task: self.seen.add(task)
            logging.exception('Subtitle replacement paused safely; will retry')
    def run(self,task):
        with requests.Session() as local:
            local.trust_env=False
            details=completed_details(local,self.password,task)
            if not details:
                self.report(task,'waiting_files')
                self.retry_at[task]=time.monotonic()+60
                self.seen.discard(task)
                return
            marker=self.resume_marker(task)
            if marker.exists():
                try:
                    previous=json.loads(marker.read_text(encoding='utf-8'))
                    if previous.get('infohash')!=str(details['infohash']).lower(): self.clear_resume(task)
                except (OSError,ValueError): self.clear_resume(task)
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
                self.clear_resume(task)
                return
            video=videos[0]
            selected,status=select_subtitle(video,subs)
            if not selected:
                self.report(task,status)
                self.clear_resume(task)
                return
            source,language,count=selected
            english=None
            if language=='es':
                # Preserve a verified English companion if selected/downloaded.
                english_candidates=[]
                for candidate in subs:
                    if candidate==source: continue
                    try:
                        blocks=decode_srt(candidate.read_bytes())
                        if subtitle_language(blocks)=='en':
                            english_candidates.append((name_hint(candidate)[2],candidate.parent!=video.parent,-len(blocks),str(candidate),candidate))
                    except (OSError,ValueError,UnicodeError):
                        continue
                if english_candidates: english=min(english_candidates)[-1]
                spanish=source
            else:
                english=source
                key=hashlib.sha256((str(source)+':'+hashlib.sha256(source.read_bytes()).hexdigest()).encode()).hexdigest()
                spanish=self.state/'staged'/(key+'.srt')
                self.mark_resume(task,details['infohash'])
                process(video,source,self.state,False,
                        lambda status,done,total:self.report(task,status,done,total),
                        allowed_root=details['folder'],output_path=spanish)
            try:
                journal=prepare_language_pair(video,english,spanish,details['folder'],ROOT,self.state,
                    task,details['infohash'],subtitle_language,generated=(language=='en'),archive_english=True)
            except QualityError:
                raise
            except Exception:
                self.report(task,'replacement_review',count,count)
                logging.exception('Subtitle pair retained; requires review')
                return
            self.clear_resume(task)
            self.safe_finalize(journal)
