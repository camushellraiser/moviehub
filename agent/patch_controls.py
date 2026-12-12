"""Patch the installed v1.4 agent in a staging copy, preserving private config."""
import sys
from pathlib import Path
p=Path(sys.argv[1])
s=p.read_text(encoding='utf-8-sig')
old='                rows = parse_tasks(listing.text)\n                worker.tick(rows)'
new='                rows = parse_tasks(listing.text)\n                from task_controls import process_controls\n                rows = process_controls(session, local, token, URL, KEY, OWNER, DEVICE, bitpassword, worker, rows, parse_tasks)\n                worker.tick(rows)'
if new not in s:
    if s.count(old)!=1: raise SystemExit('Unexpected agent version; no changes made')
    s=s.replace(old,new,1)
compile(s,str(p),'exec')
p.write_text(s,encoding='utf-8')
print('Agent controls patch validated.')
