"""Read-only MovieHub subtitle quality audit. Writes CSV reports outside media."""
import argparse
import csv
import json
import re
from pathlib import Path
from datetime import datetime
from subtitle_job import decode_srt
from subtitle_quality import reasons

LANG=re.compile(r'[. _-](?:en(?:[-_]US)?|eng|english|es(?:[-_]MX)?|spa|esp|spanish|español)$',re.I)
ENGLISH=re.compile(r'[. _-](?:en(?:[-_]US)?|eng|english)$',re.I)
def base(p): return LANG.sub('',p.stem).casefold()
def compare(source,target):
    a=decode_srt(source.read_bytes()) if source else None
    b=decode_srt(target.read_bytes())
    if a is not None and (len(a)!=len(b) or any(x[:2]!=y[:2] for x,y in zip(a,b))):
        # Different cuts/files: don't compare unrelated lines.
        return [('','','timing_mismatch')],False
    findings=[]
    for i,x in enumerate(b):
        flags=reasons(a[i][2] if a is not None else None,x[2])
        if flags: findings.append((x[0],x[1],';'.join(flags)))
    return findings,a is not None

def audit(root,state,output):
    root=root.resolve(strict=True)
    if output.resolve().is_relative_to(root): raise ValueError('Report must be outside the media folder')
    if not root.is_dir(): raise ValueError('Media root is not a directory')
    output.parent.mkdir(parents=True,exist_ok=True)
    examined=set()
    counts={'paired':0,'standalone':0,'archive_only':0,'flagged':0,'unreadable':0,'cues':0}
    records=[]
    def add(target,source,kind):
        target=target.resolve()
        if target in examined: return
        examined.add(target)
        try:
            findings,paired=compare(source,target)
            result='archive_only' if kind=='archive_only' else ('paired' if paired else 'standalone')
            counts[result]+=1
            if findings:
                counts['flagged']+=1
                counts['cues']+=len(findings)
            for cue,timing,flag in findings or [('','','no_detected_anomaly')]:
                records.append((str(target),str(source or ''),kind,result,cue,timing,flag))
        except (OSError,ValueError,UnicodeError) as exc:
            counts['unreadable']+=1
            records.append((str(target),str(source or ''),kind,'unreadable','','',type(exc).__name__))
    for journal in sorted((state/'retire').glob('*/complete.json')):
        try:
            data=json.loads(journal.read_text(encoding='utf-8'))
            original=journal.parent/'original.srt'
            target=Path(data['source']).resolve()
            if not original.is_file(): continue
            if target.is_relative_to(root) and target.is_file():
                add(target,original,'receipt_current')
            else:
                archived=journal.parent/'translated.srt'
                if archived.is_file(): add(archived,original,'archive_only')
        except (OSError,ValueError,KeyError,TypeError):
            counts['unreadable']+=1
            records.append((str(journal),'','receipt','unreadable','','','invalid_receipt'))
    # Explicitly labeled English companion files are a second reliable source
    # when numbering/timing match. Never write, rename, or delete media.
    groups={}
    for p in root.rglob('*.srt'):
        if not p.is_file() or not p.resolve().is_relative_to(root): continue
        groups.setdefault((p.parent,base(p)),[]).append(p)
    for files in groups.values():
        english=[p for p in files if ENGLISH.search(p.stem)]
        for target in files:
            if target in english: continue
            source=english[0] if len(english)==1 else None
            add(target,source,'companion' if source else 'standalone')
    with output.open('x',newline='',encoding='utf-8-sig') as f:
        w=csv.writer(f)
        w.writerow(['subtitle','english_source','evidence','coverage','cue','timing','finding'])
        w.writerows(records)
    return counts

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--root',type=Path,default=Path(r'E:\Peliculas'))
    ap.add_argument('--state',type=Path,default=Path.home()/'.moviehub'/'subtitles')
    ap.add_argument('--output',type=Path,default=Path.home()/'.moviehub'/('subtitle-audit-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'.csv'))
    args=ap.parse_args()
    print(json.dumps(audit(args.root,args.state,args.output),ensure_ascii=False))
    print('CSV:',args.output)
    print('No files in the media library were modified. No detected anomaly does not prove translation accuracy.')

if __name__=='__main__': main()
