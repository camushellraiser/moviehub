"""Build a separate agent from the installed v1.2 source."""
from pathlib import Path
p=Path(__file__).resolve().parent
src=(p/'moviehub_agent_v12.py').read_text(encoding='utf-8-sig')
changes=[
("    session = requests.Session()", "    from subtitle_worker import SubtitleWorker\n    worker = SubtitleWorker(bitpassword)\n    session = requests.Session()"),
("                rows = parse_tasks(listing.text)", "                rows = parse_tasks(listing.text)\n                worker.tick(rows)\n                for row in rows: row.update(worker.progress.get(str(row['task_id']),dict(subtitle_status=None,subtitle_done=None,subtitle_total=None)))"),
("Monitor y cola v1.2","Monitor y subtitulos v1.4")]
for old,new in changes:
    if src.count(old)!=1: raise SystemExit('Unexpected source: '+old)
    src=src.replace(old,new,1)
target=p/'moviehub_agent_v14.py'
compile(src,str(target),'exec')
with target.open('x',encoding='utf-8') as f: f.write(src)
print('Created:',target)
print('Stop v1.2 before starting v1.3. Original SRT files are retained.')
