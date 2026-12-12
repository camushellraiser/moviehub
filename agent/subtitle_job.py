"""Run only on explicitly approved, completed media folders.
Keeps originals outside the media library; never touches video files."""
import argparse, hashlib, json, os, re, time
from pathlib import Path
from subtitle_translate import parse, translate

def atomic(path, data):
    tmp=path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(data,encoding='utf-8')
    os.replace(tmp,path)

def process(video, source, state, retire=False, report=lambda status,done,total:None):
    video,source=video.resolve(strict=True),source.resolve(strict=True)
    if video.suffix.lower() not in ('.mkv','.mp4','.avi') or source.suffix.lower()!='.srt' or video.parent!=source.parent:
        raise ValueError('Select a video and its SRT in the same completed folder')
    target=video.with_suffix('.es-MX.srt')
    if target==source: return
    if target.exists(): raise FileExistsError(target)
    original=parse(source.read_text(encoding='utf-8-sig'))
    digest=hashlib.sha256(source.read_bytes()).hexdigest()
    state.mkdir(parents=True,exist_ok=True)
    key=hashlib.sha256(str(source).encode()).hexdigest()
    checkpoint=state/(key+'.json')
    saved=json.loads(checkpoint.read_text(encoding='utf-8')) if checkpoint.exists() else {}
    done=saved.get('translated',[]) if saved.get('digest')==digest else []
    if len(done)>len(original) or any(not isinstance(t,str) or not t.strip() for t in done): raise ValueError('Invalid checkpoint')
    report('translating',len(done),len(original))
    for i in range(len(done),len(original),12):
        done.extend(translate([b[2] for b in original[i:i+12]]))
        atomic(checkpoint,json.dumps(dict(digest=digest,translated=done),ensure_ascii=False))
        report('translating',len(done),len(original))
        print(f'Traduciendo: {len(done)}/{len(original)}',flush=True)
    output='\n\n'.join('\n'.join((b[0],b[1],t)) for b,t in zip(original,done))+'\n'
    if [b[:2] for b in parse(output)]!=[b[:2] for b in original] or hashlib.sha256(source.read_bytes()).hexdigest()!=digest:
        raise ValueError('Validation failed or source changed')
    with target.open('x',encoding='utf-8') as f: f.write(output)
    print('Listo:',target,flush=True)
    if retire:
        # Explicit operator confirmation that no active torrent needs this file.
        backup=state/(key+'.original.srt')
        with backup.open('xb') as f: f.write(source.read_bytes())
        if hashlib.sha256(backup.read_bytes()).hexdigest()!=digest: raise ValueError('Backup validation failed')
        source.unlink()
        print('Original archivado fuera de la biblioteca:',backup)
    report('ready',len(original),len(original))
    checkpoint.unlink(missing_ok=True)

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('video',type=Path)
    p.add_argument('source',type=Path)
    p.add_argument('--retire-original',action='store_true',help='Only after verifying torrent no longer needs source')
    args=p.parse_args()
    process(args.video,args.source,Path.home()/'.moviehub'/'subtitles',args.retire_original)
