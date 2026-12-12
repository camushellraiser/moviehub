"""Run only on explicitly approved, completed media folders.
Keeps originals outside the media library; never touches video files."""
import argparse, hashlib, json, os, tempfile
from pathlib import Path
from subtitle_translate import parse, translate

def atomic(path, data):
    fd,name=tempfile.mkstemp(prefix='.'+path.name+'.',suffix='.tmp',dir=path.parent)
    tmp=Path(name)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)

def decode_srt(data):
    # Common subtitle encodings; preserve cue numbering and timestamp strings.
    if data.startswith((b'\xff\xfe',b'\xfe\xff')):
        text=data.decode('utf-16')
    else:
        try: text=data.decode('utf-8-sig')
        except UnicodeDecodeError: text=data.decode('cp1252')
    return parse(text.replace('\r\n','\n').replace('\r','\n'))

def process(video, source, state, retire=False, report=lambda status,done,total:None, *, allowed_root=None):
    video,source=video.resolve(strict=True),source.resolve(strict=True)
    if allowed_root is None:
        safe=video.parent==source.parent
    else:
        root=Path(allowed_root).resolve(strict=True)
        safe=root.is_dir() and video.is_relative_to(root) and source.is_relative_to(root)
    if video.suffix.lower() not in ('.mkv','.mp4','.avi') or source.suffix.lower()!='.srt' or not safe:
        raise ValueError('Select a video and its SRT within the completed media folder')
    target=video.with_suffix('.es-MX.srt')
    source_data=source.read_bytes()
    original=decode_srt(source_data)
    if target==source:
        report('ready',len(original),len(original))
        return
    if target.exists():
        existing=decode_srt(target.read_bytes())
        if [b[:2] for b in existing]!=[b[:2] for b in original]:
            raise ValueError('Existing Spanish subtitle has different timing; retained for review')
        from langdetect import detect
        if detect(' '.join(b[2] for b in existing[:100]))!='es':
            raise ValueError('Existing subtitle is not confirmed Spanish; retained for review')
        report('ready',len(original),len(original))
        return
    digest=hashlib.sha256(source_data).hexdigest()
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
    # Publish the complete file at once, without overwriting an existing SRT.
    fd,name=tempfile.mkstemp(prefix='.'+target.name+'.',suffix='.tmp',dir=target.parent)
    tmp=Path(name)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            f.write(output)
            f.flush()
            os.fsync(f.fileno())
        if os.name=='nt':
            os.rename(tmp,target)  # Windows rename fails if the target exists.
        else:
            os.link(tmp,target)
    finally:
        tmp.unlink(missing_ok=True)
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
