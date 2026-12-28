"""Run only on explicitly approved, completed media folders.
Keeps originals outside the media library; never touches video files."""
import argparse, hashlib, json, os, tempfile, re, threading
from pathlib import Path
from subtitle_translate import parse, translate, BatchQualityError
from subtitle_quality import reasons, validate_pairs, QualityError, implicit_prefixed_question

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

# The live worker and the historical repair service share one translator.
_TRANSLATE_LOCK=threading.Lock()
def process(video, source, state, retire=False, report=lambda status,done,total:None, *, allowed_root=None, output_path=None, archive_digest=None):
    with _TRANSLATE_LOCK:
        return _process(video,source,state,retire,report,allowed_root=allowed_root,output_path=output_path,archive_digest=archive_digest)

def _process(video, source, state, retire=False, report=lambda status,done,total:None, *, allowed_root=None, output_path=None, archive_digest=None):
    video,source=video.resolve(strict=True),source.resolve(strict=True)
    if archive_digest is not None:
        # Only a checksum-bound extraction from a verified private archive may
        # cross the media/state boundary. Never publish in the video directory here.
        if retire or allowed_root is None or output_path is None or not re.fullmatch(r'[a-f0-9]{64}',archive_digest):
            raise ValueError('Invalid verified archive translation')
        root=Path(allowed_root).resolve(strict=True)
        private=Path(state).resolve(strict=True)/'verified-english'
        safe=root.is_dir() and video.is_relative_to(root) and source.parent==private and source.name==archive_digest+'.eng.srt'
    elif allowed_root is None:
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
    if archive_digest is not None and hashlib.sha256(source_data).hexdigest()!=archive_digest:
        raise ValueError('Verified archive source checksum mismatch')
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
        validate_pairs(original,existing)
        report('ready',len(original),len(original))
        return
    digest=hashlib.sha256(source_data).hexdigest()
    state.mkdir(parents=True,exist_ok=True)
    key=hashlib.sha256(str(source).encode()).hexdigest()
    checkpoint=state/(key+'.json')
    review_path=state/'quality-review'/(key+'.json')
    corrections_path=state/'quality-corrections'/(key+'.json')
    saved=json.loads(checkpoint.read_text(encoding='utf-8')) if checkpoint.exists() else {}
    sparse=saved.get('version')==2 and saved.get('digest')==digest
    previous=saved.get('slots',saved.get('translated',[])) if sparse else (saved.get('translated',[]) if saved.get('digest')==digest else [])
    if not isinstance(previous,list) or len(previous)>len(original):
        raise ValueError('Invalid checkpoint')
    if sparse and len(previous)!=len(original):
        raise ValueError('Invalid sparse checkpoint')
    if any(t is not None and (not isinstance(t,str) or not t.strip()) for t in previous):
        raise ValueError('Invalid checkpoint')
    if not sparse and any(t is None for t in previous):
        raise ValueError('Invalid legacy checkpoint')

    # Migrate a legacy contiguous checkpoint without losing accepted dialogue.
    # Version 2 keeps one slot per original cue: None is deliberately unresolved.
    done=list(previous)+[None]*(len(original)-len(previous))
    issues={}
    rejected_candidates={}
    for i,t in enumerate(done):
        if t is None:
            continue
        flags=reasons(original[i][2],t)
        if flags:
            done[i]=None
            issues[i]=flags
    # Optional operator-reviewed fixes are bound to the exact English source
    # digest and cue position/text. They still pass the same validator, and
    # they can only fill missing slots, never replace accepted translations.
    if corrections_path.is_file():
        fixes=json.loads(corrections_path.read_text(encoding='utf-8-sig'))
        if not isinstance(fixes,dict) or fixes.get('digest')!=digest or not isinstance(fixes.get('cues'),list):
            raise ValueError('Subtitle corrections do not match the original source')
        indexes=set()
        for fix in fixes['cues']:
            if not isinstance(fix,dict) or type(fix.get('index')) is not int:
                raise ValueError('Invalid reviewed cue')
            i=fix['index']-1
            if i in indexes or not 0<=i<len(original) or fix.get('source')!=original[i][2]:
                raise ValueError('Reviewed cue does not match the original')
            indexes.add(i)
            if done[i] is not None:
                continue
            text=fix.get('translation')
            flags=reasons(original[i][2],text)
            if not flags:
                done[i]=text
                issues.pop(i,None)
            else:
                issues[i]=flags
    # A prior candidate rejected solely for question punctuation may become
    # valid after a source-aware QA improvement. Recover it without another
    # model call, only when the entire review matches the same source/version,
    # exact cue and timing, and all current QA checks now pass.
    if sparse and review_path.is_file():
        try:
            if review_path.stat().st_size>8*1024*1024:
                raise ValueError('Oversized prior review')
            review=json.loads(review_path.read_text(encoding='utf-8'))
            valid=(isinstance(review,dict) and review.get('digest')==digest and
                   review.get('checkpoint')==key and review.get('source_name')==source.name and
                   review.get('total')==len(original) and isinstance(review.get('cues'),list))
            if valid:
                prior=review['cues']
                indexes=[fix.get('index') for fix in prior if isinstance(fix,dict)]
                valid=(len(indexes)==len(prior) and all(type(i) is int for i in indexes)
                       and len(set(indexes))==len(indexes))
                if valid:
                    for fix in prior:
                        i=fix['index']-1
                        if not 0<=i<len(original) or done[i] is not None: continue
                        if (fix.get('cue'),fix.get('timing'),fix.get('source'))!=original[i]: continue
                        if fix.get('reasons')!=['extra_question']: continue
                        candidate=fix.get('rejected_candidate')
                        if (implicit_prefixed_question(original[i][2]) and isinstance(candidate,str)
                                and candidate.count('?')==1 and not reasons(original[i][2],candidate)):
                            done[i]=candidate
                            issues.pop(i,None)
                            print(f'Revision recuperada por sintaxis: {i+1}/{len(original)}',flush=True)
        except (OSError,ValueError,TypeError,UnicodeError):
            # A stale/malformed review isn't trusted; normal retries still work.
            pass
    def save_progress():
        prefix=next((i for i,t in enumerate(done) if t is None),len(done))
        # Retain the contiguous prefix for safe rollback to a legacy agent.
        atomic(checkpoint,json.dumps(dict(version=2,digest=digest,translated=done[:prefix],slots=done,
            review={str(i):flags for i,flags in issues.items()}),ensure_ascii=False))
    def progress():
        return sum(t is not None for t in done)

    # Retry only missing cues, including flagged cues from earlier versions.
    # Network/IO failures still stop normally, preserving the last checkpoint.
    missing=[i for i,t in enumerate(done) if t is None]
    save_progress()
    report('translating',progress(),len(original))
    for offset in range(0,len(missing),12):
        indexes=missing[offset:offset+12]
        batch=[original[i][2] for i in indexes]
        transport_error=None
        try:
            candidates=translate(batch)
            rejected={}
            rejected_text={}
        except BatchQualityError as exc:
            candidates=exc.results
            rejected=exc.issues
            rejected_text=exc.rejected_candidates
            transport_error=exc.transport_error
        if not isinstance(candidates,list) or len(candidates)!=len(indexes):
            raise QualityError('Translation batch count mismatch')
        for j,(i,t) in enumerate(zip(indexes,candidates)):
            # Independent validation here protects against malformed/mocked
            # batch results as well as previously accepted candidates.
            flags=rejected.get(j) or reasons(original[i][2],t)
            if flags:
                done[i]=None
                issues[i]=flags
                last=rejected_text.get(j,t)
                if isinstance(last,str): rejected_candidates[i]=last[:500]
            else:
                done[i]=t
                issues.pop(i,None)
        save_progress()
        report('translating',progress(),len(original))
        print(f'Traduciendo: {progress()}/{len(original)} · revision: {len(issues)}',flush=True)
        if transport_error is not None:
            # Keep independent-engine successes even during an outage, then
            # let the worker apply its normal service retry policy.
            raise transport_error
    unresolved=[i for i,t in enumerate(done) if t is None]
    if unresolved:
        review_path.parent.mkdir(parents=True,exist_ok=True)
        atomic(review_path,json.dumps(dict(digest=digest,checkpoint=key,
            source_name=source.name,total=len(original),accepted=progress(),
            cues=[dict(index=i+1,cue=original[i][0],timing=original[i][1],
                       source=original[i][2],reasons=issues.get(i,['unresolved']),
                       **({'rejected_candidate':rejected_candidates[i]} if i in rejected_candidates else {}))
                  for i in unresolved]),ensure_ascii=False,indent=2))
        detail='; '.join(str(original[i][0])+': '+','.join(issues.get(i,['unresolved'])) for i in unresolved[:20])
        message=f'Revision de subtitulos: {len(unresolved)} de {len(original)} dialogos. {detail}'
        # The console always shows the reason even when logging uses a file.
        print(message,flush=True)
        print('Informe de revision:',review_path,flush=True)
        report('error',progress(),len(original))
        raise QualityError(message)
    output='\n\n'.join('\n'.join((b[0],b[1],t)) for b,t in zip(original,done))+'\n'
    if [b[:2] for b in parse(output)]!=[b[:2] for b in original] or hashlib.sha256(source.read_bytes()).hexdigest()!=digest:
        raise ValueError('Validation failed or source changed')
    validate_pairs(original,parse(output))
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
    review_path.unlink(missing_ok=True)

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
    validate_pairs(orig_blocks,trans_blocks)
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
    validate_pairs(decode_srt(original),decode_srt(translated))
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

def prepare_language_pair(video,english,spanish,folder,root,state,task,infohash,identify,generated=False,archive_english=False,retired_recovery=False,rejected_spanish=None):
    """Stage verified copies and journal before retiring a completed task.
    The English and Spanish sidecars are retained separately at the video stem.
    No existing different subtitle is overwritten.
    """
    video,folder,root=map(lambda p:Path(p).resolve(strict=True),(video,folder,root))
    state=Path(state).resolve()
    if folder==root or not folder.is_relative_to(root) or not video.is_relative_to(folder) or video.suffix.lower() not in ('.mp4','.mkv','.avi'):
        raise ValueError('Invalid completed media folder')
    if not str(task).isdigit() or not re.fullmatch(r'[0-9a-fA-F]{40}',infohash): raise ValueError('Unverified task identity')
    if not video.is_file(): raise ValueError('Video missing')
    spanish=Path(spanish).resolve(strict=True)
    english=Path(english).resolve(strict=True) if english else None
    if spanish.suffix.lower()!='.srt' or not spanish.is_relative_to(state if generated else folder):
        raise ValueError('Invalid Spanish subtitle path')
    if english and (english.suffix.lower()!='.srt' or not english.is_relative_to(folder) or english==spanish):
        raise ValueError('Invalid English subtitle path')
    if generated and not english: raise ValueError('Missing original English subtitle')
    sp=spanish.read_bytes(); sb=decode_srt(sp)
    en=english.read_bytes() if english else None
    if identify(sb)!='es' or (english and identify(decode_srt(en))!='en'):
        raise ValueError('Unconfirmed subtitle language')
    if generated: validate_pairs(decode_srt(en),sb)
    else:
        # Standalone checks on native Spanish only; independent translations may
        # legitimately differ in wording and timing.
        from subtitle_quality import QualityError
        for cue in sb:
            if reasons(None,cue[2]): raise QualityError('Native Spanish requires quality review: '+cue[0])
    ident=hashlib.sha256((str(task)+':'+infohash.lower()+':pair:'+str(video)).encode()).hexdigest()
    directory=state/'retire'/ident
    directory.mkdir(parents=True,exist_ok=True)
    journal=directory/'pending.json'
    if journal.exists(): return journal
    outputs=[]; inputs=[]; rejected=None
    if rejected_spanish is not None:
        from subtitle_integrity import inspect
        bad=Path(rejected_spanish)
        if bad.is_symlink(): raise ValueError('Unexpected rejected subtitle symlink')
        bad=bad.resolve(strict=True)
        if not generated or not english or not bad.is_relative_to(folder) or bad in (english,spanish) or bad.suffix.lower()!='.srt':
            raise ValueError('Invalid rejected Spanish subtitle')
        bad_raw=bad.read_bytes()
        bad_blocks=decode_srt(bad_raw)
        if identify(bad_blocks)!='es' or inspect(bad_blocks,decode_srt(en)).status!='corrupt':
            raise ValueError('Rejected Spanish corruption not confirmed')
        saved=directory/'rejected.spa.srt'
        if saved.exists() and saved.read_bytes()!=bad_raw: raise ValueError('Rejected Spanish backup differs')
        if not saved.exists(): atomic_bytes(saved,bad_raw)
        if saved.read_bytes()!=bad_raw: raise ValueError('Rejected Spanish backup not verified')
        rejected=dict(path=str(bad),digest=digest_bytes(bad_raw))
    pairs=[('translated.srt',sp,video.with_suffix('.spa.srt'),None if generated else spanish)]
    english_path=video.with_suffix('.eng.srt.backup' if archive_english else '.eng.srt')
    if english: pairs.append(('original.srt',en,english_path,english))
    for label,data,dest,source in pairs:
        allowed_bad=(rejected and dest==Path(rejected['path']) and dest.is_file() and digest_bytes(dest.read_bytes())==rejected['digest'])
        if dest.is_symlink() or (dest.exists() and (not dest.is_file() or dest.read_bytes()!=data) and not allowed_bad):
            raise ValueError('Existing different subtitle retained for review')
        backup=directory/label
        if backup.exists() and backup.read_bytes()!=data: raise ValueError('Backup differs')
        if not backup.exists(): atomic_bytes(backup,data)
        if backup.read_bytes()!=data: raise ValueError('Backup verification failed')
        digest=digest_bytes(data)
        outputs.append(dict(path=str(dest),backup=label,digest=digest))
        if source: inputs.append(dict(path=str(source),digest=digest,output=str(dest)))
    payload=dict(mode='language_pair',task=str(task),infohash=infohash.lower(),folder=str(folder),
                 retired_recovery=bool(retired_recovery),
                 video=str(video),video_size=video.stat().st_size,source=str(video.with_suffix('.spa.srt')),
                 target=str(video.with_suffix('.spa.srt')),original=digest_bytes(en or sp),translated=digest_bytes(sp),
                 archive_english=bool(archive_english),english=str(english_path) if english else None,english_digest=digest_bytes(en) if english else None,
                 subtitle_status='replaced' if generated else 'spanish',total=len(sb),inputs=inputs,outputs=outputs,**({'rejected_spanish':rejected} if rejected else {}))
    atomic(journal,json.dumps(payload,ensure_ascii=False))
    return journal

def publish_verified(path,data):
    """Install atomically without replacing an existing different file."""
    if path.is_symlink(): raise ValueError('Unexpected symlink')
    if path.exists():
        if path.is_file() and path.read_bytes()==data: return
        raise ValueError('Different destination subtitle retained')
    fd,name=tempfile.mkstemp(prefix='.'+path.name+'.',suffix='.tmp',dir=path.parent)
    tmp=Path(name)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        if os.name=='nt': os.rename(tmp,path)
        else: os.link(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)
    if path.read_bytes()!=data: raise ValueError('Published subtitle differs')

def finish_language_pair(journal,root,retire):
    """Recover safely after interruption. Keep both verified sidecars and backups."""
    data=json.loads(journal.read_text(encoding='utf-8'))
    if data.get('mode')!='language_pair': raise ValueError('Legacy journal requires review')
    video,folder,root=map(lambda p:Path(p).resolve(strict=True),(data['video'],data['folder'],root))
    if folder==root or not folder.is_relative_to(root) or not video.is_relative_to(folder) or video.stat().st_size!=data['video_size']:
        raise ValueError('Media identity changed')
    expected={video.with_suffix('.spa.srt'):'translated.srt'}
    english_path=video.with_suffix('.eng.srt.backup' if data.get('archive_english') else '.eng.srt')
    if data.get('english'): expected[english_path]='original.srt'
    bad=None; bad_raw=None
    if data.get('rejected_spanish'):
        rejected=data['rejected_spanish'];bad=Path(rejected['path'])
        if data.get('subtitle_status')!='replaced' or bad.is_symlink() or not bad.resolve().is_relative_to(folder) or bad.suffix.lower()!='.srt':
            raise ValueError('Unexpected rejected subtitle')
        bad_raw=(journal.parent/'rejected.spa.srt').read_bytes()
        if digest_bytes(bad_raw)!=rejected['digest']: raise ValueError('Rejected Spanish backup checksum mismatch')
        if not data.get('english') or bad==english_path: raise ValueError('Rejected subtitle identity invalid')
    copies={}
    for item in data['outputs']:
        p=Path(item['path'])
        if item['backup']!=expected.get(p) or p.is_symlink(): raise ValueError('Unexpected destination')
        b=(journal.parent/item['backup']).read_bytes()
        if digest_bytes(b)!=item['digest']: raise ValueError('Backup checksum mismatch')
        if p.exists() and (not p.is_file() or p.read_bytes()!=b) and not (p==bad and p.is_file() and p.read_bytes()==bad_raw): raise ValueError('Destination changed')
        copies[p]=b
    if set(copies)!=set(expected): raise ValueError('Incomplete language pair')
    if data['subtitle_status']=='replaced':
        validate_pairs(decode_srt(copies[english_path]),decode_srt(copies[video.with_suffix('.spa.srt')]))
    if bad is not None:
        from subtitle_integrity import inspect
        if inspect(decode_srt(bad_raw),decode_srt(copies[english_path])).status!='corrupt':
            raise ValueError('Rejected Spanish no longer confirmed corrupt')
        target=video.with_suffix('.spa.srt')
        if bad.exists() and (not bad.is_file() or bad.read_bytes() not in (bad_raw,copies[target] if bad==target else bad_raw)):
            raise ValueError('Rejected Spanish changed')
        if not bad.exists() and (not target.is_file() or target.read_bytes()!=copies[target]):
            raise ValueError('Rejected Spanish disappeared before replacement')
    inputs=[]; missing=False
    for item in data['inputs']:
        p=Path(item['path']);dest=Path(item['output'])
        if not p.resolve().is_relative_to(folder) or p.suffix.lower()!='.srt' or p.is_symlink() or dest not in copies or digest_bytes(copies[dest])!=item['digest']:
            raise ValueError('Unexpected source path')
        if p.exists():
            if not p.is_file() or digest_bytes(p.read_bytes())!=item['digest']: raise ValueError('Original subtitle changed')
        else:
            if not dest.is_file() or dest.read_bytes()!=copies[dest]: raise ValueError('Original missing before copy')
            missing=True
        inputs.append((p,dest,item['digest']))
    retire(data['task'],data['infohash'],folder,not missing)
    if not video.is_file() or video.stat().st_size!=data['video_size']: raise ValueError('Video changed during retirement')
    for p,dest,digest in inputs:
        if p.exists() and digest_bytes(p.read_bytes())!=digest: raise ValueError('Source changed during retirement')
        if not p.exists() and (not dest.is_file() or dest.read_bytes()!=copies[dest]): raise ValueError('Source missing during retirement')
    if bad is not None and bad.exists() and (not bad.is_file() or bad.read_bytes() not in (bad_raw,copies[video.with_suffix('.spa.srt')] if bad==video.with_suffix('.spa.srt') else bad_raw)):
        raise ValueError('Rejected Spanish changed during retirement')
    # Publish the verified pair; only overwrite the exact known corrupt canonical SRT.
    # All other different files retain the previous fail-closed behavior.
    for dest,b in copies.items():
        if dest==bad and dest.is_file() and dest.read_bytes()==bad_raw:
            atomic_bytes(dest,b)
        else: publish_verified(dest,b)
    if bad is not None and bad not in copies and bad.exists():
        if bad.read_bytes()!=bad_raw or video.with_suffix('.spa.srt').read_bytes()!=copies[video.with_suffix('.spa.srt')]:
            raise ValueError('Cannot safely retire rejected Spanish')
        bad.unlink()
    # Delete only redundant source names, after the new copy and retained
    # backup have been checked. Never delete an unrelated or unselected SRT.
    for p,dest,digest in inputs:
        if p in copies or not p.exists(): continue
        if digest_bytes(p.read_bytes())!=digest or dest.read_bytes()!=copies[dest]: raise ValueError('Cannot safely remove duplicate')
        p.unlink()
    for dest,b in copies.items():
        if dest.read_bytes()!=b: raise ValueError('Final verification failed')
    os.replace(journal,journal.with_name('complete.json'))
    return data['total']
