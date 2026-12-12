"""Run only on explicitly approved, completed media folders.
Keeps originals outside the media library; never touches video files."""
import argparse, hashlib, json, os, tempfile, re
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

def process(video, source, state, retire=False, report=lambda status,done,total:None, *, allowed_root=None, output_path=None):
    video,source=video.resolve(strict=True),source.resolve(strict=True)
    if allowed_root is None:
        safe=video.parent==source.parent
    else:
        root=Path(allowed_root).resolve(strict=True)
        safe=root.is_dir() and video.is_relative_to(root) and source.is_relative_to(root)
    if video.suffix.lower() not in ('.mkv','.mp4','.avi') or source.suffix.lower()!='.srt' or not safe:
        raise ValueError('Select a video and its SRT within the completed media folder')
    target=Path(output_path) if output_path is not None else video.with_suffix('.es-MX.srt')
    if output_path is not None:
        state=Path(state).resolve()
        target=target.resolve()
        if not target.is_relative_to(state) or target.suffix.lower()!='.srt':
            raise ValueError('Invalid staging target')
        target.parent.mkdir(parents=True,exist_ok=True)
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


def atomic_bytes(path,data):
    fd,name=tempfile.mkstemp(prefix='.'+path.name+'.',suffix='.tmp',dir=path.parent)
    tmp=Path(name)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)

def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()

def replacement_paths(video,source,folder,root):
    video,source,folder,root=map(lambda p:Path(p).resolve(strict=True),(video,source,folder,root))
    target=video.with_suffix('.es-MX.srt')
    if folder==root or not folder.is_relative_to(root) or not video.is_relative_to(folder) or not source.is_relative_to(folder):
        raise ValueError('Replacement outside allowed completed folder')
    if video.suffix.lower() not in ('.mp4','.mkv','.avi') or source.suffix.lower()!='.srt' or target==source or target.is_symlink():
        raise ValueError('Invalid replacement paths')
    if not video.is_file() or not source.is_file(): raise ValueError('Missing media or original subtitle')
    return video,source,folder,target

def prepare_replacement(video,source,folder,root,state,task,infohash,identify,staged=None):
    """Durably back up both files before permitting task retirement."""
    video,source,folder,target=replacement_paths(video,source,folder,root)
    if not re.fullmatch(r'[0-9a-fA-F]{40}',infohash) or not str(task).isdigit():
        raise ValueError('Task identity could not be verified')
    # Only automate the unambiguous original+generated pair. Do not delete extras.
    other=[p for p in folder.rglob('*') if p.is_file() and p.suffix.lower()=='.srt'
           and p.resolve() not in (source,target)]
    if other: raise ValueError('Additional SRT files require review')
    original=source.read_bytes()
    if staged is not None:
        staged=Path(staged).resolve(strict=True)
        if not staged.is_relative_to(Path(state).resolve()) or target.exists():
            raise ValueError('Unexpected staging location or duplicate translated subtitle')
    translated=(staged or target).read_bytes()
    orig_blocks=decode_srt(original)
    trans_blocks=decode_srt(translated)
    if (identify(orig_blocks)!='en' or identify(trans_blocks)!='es'
            or [b[:2] for b in orig_blocks]!=[b[:2] for b in trans_blocks]):
        raise ValueError('Language or timing validation failed')
    ident=hashlib.sha256((str(task)+':'+infohash.lower()+':'+str(source)).encode()).hexdigest()
    directory=state/'retire'/ident
    directory.mkdir(parents=True,exist_ok=True)
    journal=directory/'pending.json'
    if journal.exists(): return journal
    for path,data in [(directory/'original.srt',original),(directory/'translated.srt',translated)]:
        if path.exists() and path.read_bytes()!=data: raise ValueError('Existing backup differs')
        if not path.exists(): atomic_bytes(path,data)
        if path.read_bytes()!=data: raise ValueError('Backup verification failed')
    payload=dict(task=str(task),infohash=infohash.lower(),folder=str(folder),video=str(video),
                 source=str(source),target=str(target),original=digest_bytes(original),
                 translated=digest_bytes(translated),video_size=video.stat().st_size,total=len(orig_blocks),staged=bool(staged))
    atomic(journal,json.dumps(payload,ensure_ascii=False))
    return journal

def finish_replacement(journal,root,retire):
    """Idempotent recovery: never modify the original until task retirement is confirmed."""
    data=json.loads(journal.read_text(encoding='utf-8'))
    video,source,folder,target=replacement_paths(data['video'],data['source'],data['folder'],root)
    if target!=Path(data['target']) or video.stat().st_size!=data['video_size']:
        raise ValueError('Video or paths changed')
    original=(journal.parent/'original.srt').read_bytes()
    translated=(journal.parent/'translated.srt').read_bytes()
    if digest_bytes(original)!=data['original'] or digest_bytes(translated)!=data['translated']:
        raise ValueError('Backup checksum mismatch')
    if [b[:2] for b in decode_srt(original)]!=[b[:2] for b in decode_srt(translated)]:
        raise ValueError('Backup timing mismatch')
    if any(p.is_file() and p.suffix.lower()=='.srt' and p.resolve() not in (source,target) for p in folder.rglob('*')):
        raise ValueError('Additional subtitles appeared')
    current=digest_bytes(source.read_bytes())
    if current not in (data['original'],data['translated']): raise ValueError('Original changed')
    if target.exists():
        if digest_bytes(target.read_bytes())!=data['translated']: raise ValueError('Generated subtitle changed')
    elif current!=data['translated'] and not data.get('staged'): raise ValueError('Generated subtitle missing')
    retire(data['task'],data['infohash'],folder,current==data['original'])
    # Verify files again after task retirement. No video file is ever written/deleted.
    if not video.is_file() or video.stat().st_size!=data['video_size'] or digest_bytes(source.read_bytes())!=current:
        raise ValueError('Media changed during retirement')
    if target.exists() and digest_bytes(target.read_bytes())!=data['translated']:
        raise ValueError('Generated subtitle changed during retirement')
    if current==data['original']: atomic_bytes(source,translated)
    if digest_bytes(source.read_bytes())!=data['translated']: raise ValueError('Replacement verification failed')
    if target.exists():
        if digest_bytes(target.read_bytes())!=data['translated']: raise ValueError('Generated subtitle changed')
        target.unlink()
    # Keep both backups and receipt outside Peliculas; no retranslation after restart.
    os.replace(journal,journal.with_name('complete.json'))
    return data['total']
