"""Background subtitle worker for completed, explicitly authorized MovieHub tasks."""
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from bitcomet_details import completed_details, completed_files
from subtitle_job import process
from subtitle_translate import parse
import requests

class SubtitleWorker:
    def __init__(self,password):
        self.password=password
        self.pool=ThreadPoolExecutor(max_workers=1)
        self.future=None
        self.seen=set()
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
            if task in self.seen: continue
            self.seen.add(task)
            self.future=self.pool.submit(self.safe_run,task)
            break
    def safe_run(self,task):
        try: self.run(task)
        except Exception:
            self.report(task,'error')
            logging.exception('Subtitle task failed')
    def run(self,task):
        with requests.Session() as local:
            local.trust_env=False
            details=completed_details(local,self.password,task)
            if not details: return
            files=completed_files(local,self.password,task,details['folder'])
            videos=[p for p in files if p.suffix.lower() in ('.mp4','.mkv','.avi')]
            subs=[p for p in files if p.suffix.lower()=='.srt']
            if len(videos)!=1 or len(subs)!=1:
                self.report(task,'Sin subtítulo único'); return
            video,source=videos[0],subs[0]
            if video.parent!=source.parent: return
            if video.with_suffix('.es-MX.srt').exists():
                self.report(task,'ready'); return
            blocks=parse(source.read_text(encoding='utf-8-sig'))
            from langdetect import detect, DetectorFactory
            DetectorFactory.seed=0
            sample=' '.join(b[2] for b in blocks[:100])
            if len(sample)<200: return
            language=detect(sample)
            if language!='en':
                self.report(task,'ready' if language=='es' else 'Idioma no compatible'); return
            process(video,source,Path.home()/'.moviehub'/'subtitles',False,lambda status,done,total:self.report(task,status,done,total))
