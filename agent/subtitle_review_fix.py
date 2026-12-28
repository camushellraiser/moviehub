"""Stage a single operator-reviewed correction for a verified historical SRT.

Never edit the media, the checkpoint, or the original source. The existing
subtitle_job consumes the correction only for a missing, validated slot.
"""
import argparse
import base64
import hashlib
import json
import re
from pathlib import Path
from subtitle_job import decode_srt, atomic
from subtitle_quality import reasons

def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))

def stage_fix(root, digest, index, translation):
    if not re.fullmatch(r'[a-f0-9]{64}', digest) or type(index) is not int or index < 1:
        raise ValueError('Invalid source digest or cue index')
    root=Path(root).resolve(strict=True)
    matches=[]
    for report_path in root.glob('*/quality-review/*.json'):
        if not report_path.is_file() or report_path.is_symlink() or report_path.stat().st_size>8*1024*1024:
            continue
        folder=report_path.parent.parent
        if not re.fullmatch(r'[a-f0-9]{64}',folder.name) or folder.is_symlink(): continue
        try:
            review=read(report_path)
        except (OSError,ValueError,UnicodeError): continue
        if not isinstance(review,dict) or review.get('digest')!=digest: continue
        matches.append((folder,report_path,review))
    if len(matches)!=1:
        raise ValueError('No unique review for this verified English source')
    folder,report_path,review=matches[0]
    key=report_path.stem
    name=digest+'.eng.srt'
    source=folder/'verified-english'/name
    if (not re.fullmatch(r'[a-f0-9]{64}',key) or review.get('checkpoint')!=key
            or review.get('source_name')!=name or source.is_symlink()
            or hashlib.sha256(str(source.resolve()).encode()).hexdigest()!=key):
        raise ValueError('Review source identity mismatch')
    raw=source.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=digest:
        raise ValueError('Source hash mismatch')
    original=decode_srt(raw)
    total=len(original)
    if index>total or review.get('total')!=total:
        raise ValueError('Review count mismatch')
    checkpoint=read(folder/(key+'.json'))
    slots=checkpoint.get('slots')
    if (checkpoint.get('version')!=2 or checkpoint.get('digest')!=digest
            or not isinstance(slots,list) or len(slots)!=total
            or sum(x is None for x in slots)!=1 or slots[index-1] is not None
            or any(x is not None and (not isinstance(x,str) or not x.strip()) for x in slots)
            or review.get('accepted')!=total-1):
        raise ValueError('Expected exactly one unresolved cue; checkpoint unchanged')
    cues=review.get('cues')
    if not isinstance(cues,list) or len(cues)!=1 or cues[0].get('index')!=index:
        raise ValueError('Review does not describe the missing cue')
    cue=cues[0]
    if (cue.get('cue'),cue.get('timing'),cue.get('source'))!=original[index-1]:
        raise ValueError('Exact cue/timing mismatch')
    if reasons(original[index-1][2],translation):
        raise ValueError('Reviewed translation still fails quality checks')
    dest=folder/'quality-corrections'/report_path.name
    data=dict(digest=digest,cues=[dict(index=index,source=cue['source'],translation=translation)])
    if dest.exists():
        if dest.is_symlink() or read(dest)!=data:
            raise ValueError('A different correction already exists')
    else:
        dest.parent.mkdir(exist_ok=True)
        # The installer has stopped the agent; publish the correction atomically.
        atomic(dest,json.dumps(data,ensure_ascii=False))
    print(f'Correccion revisada preparada: {index}; {total-1}/{total} bloques conservados.',flush=True)
    return dest

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('root',type=Path)
    p.add_argument('digest')
    p.add_argument('index',type=int)
    p.add_argument('text_b64')
    a=p.parse_args()
    stage_fix(a.root,a.digest,a.index,base64.b64decode(a.text_b64,validate=True).decode('utf-8'))
