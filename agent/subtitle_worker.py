"""Background subtitle worker for completed, explicitly authorized MovieHub tasks."""
import hashlib
import json
import logging
import re
import time
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from bitcomet_details import ROOT, completed_details, completed_files, retire_only
from subtitle_job import process, decode_srt, prepare_language_pair, finish_language_pair, atomic
from subtitle_quality import QualityError
from subtitle_integrity import inspect as inspect_integrity
import requests

# langdetect initializes a shared profile factory lazily. NAS checks and
# subtitle workers must not observe a partially initialized factory.
LANGUAGE_LOCK=threading.Lock()
# Retry unresolved cues with capped backoff; never loop every few seconds.
QUALITY_RETRY_DELAYS=(60,120,900,3600,14400,21600)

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
    step=max(1,len(blocks)//100)
    sample=' '.join(re.sub(r'<[^>]+>','',b[2]) for b in blocks[::step][:100])
    if sum(c.isalpha() for c in sample)<80:
        return None
    try:
        with LANGUAGE_LOCK:
            DetectorFactory.seed=0
            result=detect_langs(sample)
    except LangDetectException:
        return None
    return result[0].lang if result and result[0].prob>=0.85 else None

def select_subtitle(video, subs, identify=subtitle_language, preferred=None):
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
        score=(lang!='es',lang=='en' and preferred is not None and source!=preferred,forced,not latin if lang=='es' else False,
               source.parent!=video.parent,-len(blocks),str(source).casefold())
        candidates.append((score,source,lang,len(blocks)))
    if not candidates:
        return None, 'review_language' if uncertain_spanish else 'no_supported_language'
    best=min(candidates,key=lambda x:x[0])
    # Never translate an English file if a potentially Spanish SRT could not be verified.
    if best[2]=='en' and uncertain_spanish:
        return None,'review_language'
    return best[1:],None

def checkpoint_source(subs,state):
    """Find one exact previous translation, not a guess from a filename.

    An existing checkpoint alone is not proof of language or task identity;
    the caller must also verify a resume marker before using it as such.
    """
    found=[]
    for source in sorted(set(subs)):
        try:
            source=source.resolve(strict=True)
            raw=source.read_bytes()
            blocks=decode_srt(raw)
            digest=hashlib.sha256(raw).hexdigest()
            key=hashlib.sha256(str(source).encode()).hexdigest()
            path=state/(key+'.json')
            if not path.is_file() or path.stat().st_size>16*1024*1024: continue
            saved=json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(saved,dict) or saved.get('digest')!=digest: continue
            slots=saved.get('slots',saved.get('translated')) if saved.get('version')==2 else saved.get('translated')
            if not isinstance(slots,list) or len(slots)>len(blocks): continue
            if saved.get('version')==2 and len(slots)!=len(blocks): continue
            if any(x is not None and (not isinstance(x,str) or not x.strip()) for x in slots): continue
            count=sum(x is not None for x in slots)
            found.append((source,blocks,count,digest))
        except (OSError,ValueError,TypeError,UnicodeError):
            continue
    return found[0] if len(found)==1 else None

class CancelledByUser(Exception):
    pass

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
        self.retired_retry={}
        self.retired_attempts={}
        self.retired_scan_at=0.0
        self.cancel_requested=set()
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
            if self.active_task in self.cancel_requested:
                self.active_task=None
                continue
            self.future=self.pool.submit(self.safe_finalize,journal)
            return
        # Prefer interrupted translations before newly completed tasks.
        # Markers contain only the local task ID and its verified infohash.
        rows=sorted(rows,key=lambda row:(str(row['task_id']) in self.quality_retries,
                    not self.resume_marker(str(row['task_id'])).is_file()))
        for row in rows:
            if float(row.get('progress',0))!=100: continue
            task=str(row['task_id'])
            if task in self.cancel_requested or task in self.seen or time.monotonic()<self.retry_at.get(task,0): continue
            self.seen.add(task)
            self.active_task=task
            self.future=self.pool.submit(self.safe_run,task)
            return
        base=self.state.parent
        if (time.monotonic()>=self.retired_scan_at and
                (base/'history'/'history.sqlite3').is_file() and (base/'synology.sqlite3').is_file()):
            self.retired_scan_at=time.monotonic()+60
            self.future=self.pool.submit(self.safe_recover_retired)
    def safe_recover_retired(self):
        # Same serial worker as live translations; no competing journals.
        from bitcomet_details import task_inventory
        from moviehub_retired import candidates,recover
        with requests.Session() as local:
            local.trust_env=False
            inventory=lambda:task_inventory(local,self.password)
            for rid,task in candidates(self.state.parent,inventory()):
                if task in self.cancel_requested or time.monotonic()<self.retired_retry.get(rid,0): continue
                try:
                    if self.journals_for(task): continue
                    self.active_task=task
                    journal=recover(self.state.parent,rid,ROOT,subtitle_language,inventory,
                        lambda status,done,total:self.report_retired(task,status,done,total))
                    if journal: self.safe_finalize(journal)
                    self.retired_attempts.pop(rid,None)
                    self.retired_retry[rid]=time.monotonic()+300
                except Exception as exc:
                    attempt=self.retired_attempts.get(rid,0)
                    delay=QUALITY_RETRY_DELAYS[min(attempt,len(QUALITY_RETRY_DELAYS)-1)]
                    self.retired_attempts[rid]=min(attempt+1,len(QUALITY_RETRY_DELAYS))
                    self.retired_retry[rid]=time.monotonic()+delay
                    logging.warning('Retired subtitle retry deferred (%s); next attempt in %ss',type(exc).__name__,delay)
                finally:
                    self.active_task=None
                # At most one recovery attempt per scan, so live jobs stay responsive.
                return
    def request_cancel(self,task):
        self.cancel_requested.add(str(task))
    def release_cancel(self,task):
        self.cancel_requested.discard(str(task))
    def ensure_not_cancelled(self,task):
        if str(task) in self.cancel_requested:
            raise CancelledByUser('Task removal requested')
    def report_live(self,task,status,done,total):
        self.ensure_not_cancelled(task)
        self.report(task,status,done,total)
    def report_retired(self,task,status,done,total):
        self.ensure_not_cancelled(task)
        logging.info('Retired subtitle retry: %s %s/%s',status,done,total)
    def cancel_journals(self,task,infohash):
        # Retain the complete journal and its original/translated backups;
        # only disarm its automatic publication. Never delete media here.
        if self.busy_for(task): raise ValueError('Subtítulo en procesamiento')
        for journal in self.journals_for(task):
            data=json.loads(journal.read_text(encoding='utf-8'))
            if data.get('infohash','').lower()!=str(infohash).lower(): continue
            target=journal.with_name('cancelled.json')
            if target.exists(): raise ValueError('Ya existe un diario de cancelación')
            journal.rename(target)
            self.journal_retry.pop(journal,None)
    def resume_marker(self,task):
        task=str(task)
        if not task.isdigit(): raise ValueError('Invalid task ID')
        return self.state/'resume'/(task+'.json')
    def clear_resume(self,task):
        self.resume_marker(task).unlink(missing_ok=True)
    def mark_resume(self,task,infohash,source=None):
        path=self.resume_marker(task)
        path.parent.mkdir(parents=True,exist_ok=True)
        data={'task':str(task),'infohash':str(infohash).lower()}
        if source is not None:
            source=Path(source).resolve(strict=True)
            data.update(source=str(source),digest=hashlib.sha256(source.read_bytes()).hexdigest())
        atomic(path,json.dumps(data))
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
        if previous.get('subtitle_status') not in ('error','waiting','auth_error','replacement_waiting','replacement_review','waiting_files','review_language','queued_retry'):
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
        except CancelledByUser:
            previous=self.progress.get(task,{})
            self.report(task,'queued_retry',previous.get('subtitle_done',0),previous.get('subtitle_total',0))
            self.retry_at[task]=time.monotonic()+60
            self.seen.discard(task)
            logging.info('Subtitle processing stopped at a checkpoint for task removal')
        except QualityError:
            previous=self.progress.get(task,{})
            attempt=self.quality_retries.get(task,0)
            delay=QUALITY_RETRY_DELAYS[min(attempt,len(QUALITY_RETRY_DELAYS)-1)]
            self.quality_retries[task]=min(attempt+1,len(QUALITY_RETRY_DELAYS))
            self.retry_at[task]=time.monotonic()+delay
            self.seen.discard(task)
            self.report(task,'queued_retry',previous.get('subtitle_done',0),previous.get('subtitle_total',0))
            logging.warning('Subtitle QA unresolved; next automatic retry in %d seconds. Other films may proceed.',delay)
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
            attempt=self.quality_retries.get(task,0)
            delay=QUALITY_RETRY_DELAYS[min(attempt,len(QUALITY_RETRY_DELAYS)-1)]
            self.quality_retries[task]=min(attempt+1,len(QUALITY_RETRY_DELAYS))
            self.retry_at[task]=time.monotonic()+delay
            self.seen.discard(task)
            self.report(task,'queued_retry',previous.get('subtitle_done',0),previous.get('subtitle_total',0))
            logging.exception('Subtitle task failed; retry scheduled in %ss',delay)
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
                                   retire_only(local,self.password,task,infohash,folder,allow_remove and not data.get('retired_recovery')))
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
    def defer_resume(self,task,status,checkpoint=None):
        previous=self.progress.get(task,{})
        done,total=(checkpoint[2],len(checkpoint[1])) if checkpoint else (previous.get('subtitle_done',0),previous.get('subtitle_total',0))
        self.report(task,status,done,total)
        self.retry_at[task]=time.monotonic()+60
        self.seen.discard(task)
        logging.warning('Pending subtitle source unavailable or uncertain; automatic retry')

    def run(self,task):
        self.ensure_not_cancelled(task)
        with requests.Session() as local:
            local.trust_env=False
            details=completed_details(local,self.password,task)
            if not details:
                self.report(task,'waiting_files')
                self.retry_at[task]=time.monotonic()+60
                self.seen.discard(task)
                return
            marker=self.resume_marker(task)
            resuming=False
            previous={}
            if marker.exists():
                try:
                    previous=json.loads(marker.read_text(encoding='utf-8'))
                    h=str(details['infohash']).lower()
                    resuming=(re.fullmatch(r'[0-9a-f]{40}',h) is not None and
                              isinstance(previous,dict) and previous.get('task')==str(task) and previous.get('infohash')==h)
                    if not resuming: self.clear_resume(task)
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
            # A live completed-file listing may briefly omit the original.
            # Only recover an unlisted local SRT with an exact prior checkpoint
            # within the verified task folder, and a matching resume marker.
            checkpoint=checkpoint_source(subs,self.state)
            if not checkpoint and resuming:
                folder=Path(details['folder']).resolve()
                candidates=[]
                for candidate in folder.rglob('*.srt'):
                    if not candidate.is_symlink() and candidate.is_file() and candidate.resolve().is_relative_to(folder):
                        candidates.append(candidate.resolve())
                    if len(candidates)>128: break
                if len(candidates)<=128:
                    checkpoint=checkpoint_source(candidates,self.state)
                    if checkpoint and checkpoint[0] not in subs: subs.append(checkpoint[0])
            if not subs:
                if resuming:
                    self.defer_resume(task,'waiting_files')
                else:
                    self.report(task,'no_subtitles')
                    if details.get('kind')=='HTTP':
                        self.retry_at[task]=time.monotonic()+60
                        self.seen.discard(task)
                return
            video=videos[0]
            # New markers bind the verified English source itself, not merely
            # the task. Legacy markers require fresh positive language evidence.
            # Do not override an explicit conflicting language classification.
            source_bound=(resuming and checkpoint and previous.get('source')==str(checkpoint[0])
                          and previous.get('digest')==checkpoint[3])
            def identify(blocks):
                detected=subtitle_language(blocks)
                if detected is None and source_bound and blocks==checkpoint[1]:
                    return 'en'
                return detected
            selected,status=select_subtitle(video,subs,identify=identify,
                                          preferred=checkpoint[0] if checkpoint else None)
            if not selected:
                if resuming or checkpoint:
                    self.defer_resume(task,'queued_retry',checkpoint)
                else:
                    self.report(task,status)
                    if details.get('kind')=='HTTP':
                        self.retry_at[task]=time.monotonic()+60
                        self.seen.discard(task)
                return
            source,language,count=selected
            english=None
            rejected_spanish=None
            if language=='es':
                # Preserve a verified English companion if selected/downloaded.
                english_candidates=[]
                for candidate in subs:
                    if candidate==source: continue
                    try:
                        blocks=decode_srt(candidate.read_bytes())
                        if identify(blocks)=='en':
                            english_candidates.append((name_hint(candidate)[2],candidate.parent!=video.parent,-len(blocks),str(candidate),candidate))
                    except (OSError,ValueError,UnicodeError):
                        continue
                if english_candidates: english=min(english_candidates)[-1]
                es_blocks=decode_srt(source.read_bytes())
                en_blocks=decode_srt(english.read_bytes()) if english else None
                structural=inspect_integrity(es_blocks,en_blocks)
                if structural.status=='corrupt':
                    # A compatible full English source proves repeated collapsed groups.
                    # Stage a full translation, retaining the bad Spanish until the journal
                    # and verified replacement have survived task retirement.
                    rejected_spanish=source
                    source=english
                    language='en'
                    count=len(en_blocks)
                    logging.warning('Corrupt native Spanish; regenerating from verified English: %s',structural.detail)
                elif structural.status=='suspect':
                    self.report(task,'replacement_review',0,count)
                    logging.warning('Native Spanish timing integrity needs review: %s',structural.detail)
                    return
                else:
                    spanish=source
            if language=='en':
                english=source
                key=hashlib.sha256((str(source)+':'+hashlib.sha256(source.read_bytes()).hexdigest()).encode()).hexdigest()
                spanish=self.state/'staged'/(key+'.srt')
                self.mark_resume(task,details['infohash'],source)
                process(video,source,self.state,False,
                        lambda status,done,total:self.report_live(task,status,done,total),
                        allowed_root=details['folder'],output_path=spanish)
            self.ensure_not_cancelled(task)
            try:
                journal=prepare_language_pair(video,english,spanish,details['folder'],ROOT,self.state,
                    task,details['infohash'],identify,generated=(language=='en'),archive_english=True,rejected_spanish=rejected_spanish)
            except QualityError:
                raise
            except Exception:
                self.report(task,'replacement_review',count,count)
                logging.exception('Subtitle pair retained; requires review')
                return
            self.ensure_not_cancelled(task)
            self.clear_resume(task)
            self.safe_finalize(journal)
