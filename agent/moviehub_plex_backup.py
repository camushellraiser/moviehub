"""Keep English originals in verified ZIPs on NAS, never as playable sidecars.

Only exact video paths from MovieHub receipts/manifests are eligible. A
Spanish sidecar must actually be present and readable on NAS first. No movie
files are moved, no BitComet operations are performed, no files overwritten.
"""
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from subtitle_job import decode_srt, publish_verified
from subtitle_quality import reasons

MAX_SRT = 8 * 1024 * 1024
ARCHIVE_FOLDER = 'MovieHub-Respaldo-subtitulos'
VIDEO = {'.mp4', '.mkv', '.avi', '.mov', '.m4v', '.webm', '.ts', '.mpg', '.mpeg'}

def sha(data): return hashlib.sha256(data).hexdigest()

def contained(root, relative):
    root=Path(root).resolve()
    p=Path(relative)
    if p.is_absolute() or '..' in p.parts or not p.parts:
        raise ValueError('Unsafe relative path')
    result=root/p
    if not result.resolve().is_relative_to(root) or result.is_symlink():
        raise ValueError('Path escapes media root')
    return result

def read_srt(path):
    path=Path(path)
    if path.is_symlink() or not path.is_file(): raise ValueError('Not a regular subtitle')
    stat=path.stat()
    if not 0<stat.st_size<=MAX_SRT: raise ValueError('Unexpected SRT size')
    raw=path.read_bytes()
    if len(raw)!=stat.st_size or path.stat().st_mtime_ns!=stat.st_mtime_ns:
        raise ValueError('Subtitle is changing')
    return raw

def archive_path(nas, video_rel, digest):
    if not re.fullmatch(r'[0-9a-f]{64}',digest): raise ValueError('Bad digest')
    rel=Path(video_rel)
    ident=sha(str(rel).replace('\\','/').casefold().encode('utf-8'))
    label=re.sub(r'[^a-zA-Z0-9._ -]+','_',rel.stem)[:60].strip(' .') or 'Movie'
    return contained(nas,Path(ARCHIVE_FOLDER)/(label+'-'+ident[:16])/(digest+'.zip'))

def archived(nas,video_rel,digest,size):
    try:
        p=archive_path(nas,video_rel,digest)
        with zipfile.ZipFile(p) as z:
            members=z.infolist()
            if len(members)!=2 or {m.filename for m in members}!={'original.eng.srt','movie.json'}:
                return False
            if z.getinfo('original.eng.srt').file_size!=size or not 0<size<=MAX_SRT:
                return False
            if z.getinfo('movie.json').file_size>32768: return False
            meta=json.loads(z.read('movie.json'))
            if meta.get('video')!=str(Path(video_rel)).replace('\\','/') or meta.get('sha256')!=digest:
                return False
            return sha(z.read('original.eng.srt'))==digest
    except (OSError,ValueError,KeyError,zipfile.BadZipFile,RuntimeError):
        return False

def store(nas,video_rel,raw,source_name):
    digest=sha(raw)
    dest=archive_path(nas,video_rel,digest)
    if dest.exists():
        if not archived(nas,video_rel,digest,len(raw)):
            raise ValueError('Archive exists but verification failed')
        return dest
    dest.parent.mkdir(parents=True,exist_ok=True)
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,'w',compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr('original.eng.srt',raw)
        z.writestr('movie.json',json.dumps({'video':str(Path(video_rel)).replace('\\','/'),
            'original_name':source_name,'sha256':digest},ensure_ascii=False))
    publish_verified(dest,buf.getvalue())
    if not archived(nas,video_rel,digest,len(raw)): raise ValueError('Archive verification failed')
    return dest

def spanish_file(root,video,identify,verified_digest=None):
    # Only exact video-name sidecars. Never assume a language from extension.
    for suffix in ('.spa.srt','.es.srt','.es-MX.srt','.esp.srt','.srt'):
        candidate=video.with_suffix(suffix)
        if not candidate.is_file(): continue
        raw=read_srt(candidate)
        blocks=decode_srt(raw)
        if identify(blocks)=='es' and (sha(raw)==verified_digest or not any(reasons(None,b[2]) for b in blocks)):
            return candidate,raw
    return None,None

def migrate(nas,root,video_rel,video_size,identify,can_modify,receipt=None,receipt_dir=None):
    """Return an outcome; fail closed if Spanish, backup, or task identity is uncertain."""
    nas=Path(nas); root=Path(root)
    nv=contained(nas,video_rel); lv=contained(root,video_rel)
    if nv.suffix.lower() not in VIDEO or not nv.is_file() or nv.stat().st_size!=video_size:
        return 'waiting_video'
    if lv.exists() and (not lv.is_file() or lv.stat().st_size!=video_size): return 'local_video_changed'
    sp,sp_raw=spanish_file(nas,nv,identify,(receipt or {}).get('translated') if (receipt or {}).get('archive_english') else None)
    if sp is None: return 'waiting_spanish'
    if not can_modify(lv.parent): return 'active_or_unconfirmed'
    # Exact labelled sidecars + original selected source paths from receipt.
    rels={Path(video_rel).with_suffix(s) for s in ('.eng.srt','.en.srt','.english.srt','.eng.srt.backup')}
    known_digest=(receipt or {}).get('english_digest')
    if receipt and not known_digest and receipt.get('mode')!='language_pair' and receipt.get('original')!=receipt.get('translated'):
        known_digest=receipt.get('original')
    if receipt:
        inputs=list(receipt.get('inputs',[]))
        if receipt.get('mode')!='language_pair' and receipt.get('source') and known_digest:
            inputs.append({'path':receipt['source'],'digest':known_digest})
        for item in inputs:
            if item.get('digest')!=known_digest or not known_digest: continue
            p=Path(item['path']).resolve()
            if p.is_relative_to(lv.parent.resolve()) and p.suffix.lower()=='.srt':
                rels.add(p.relative_to(root.resolve()))
    # First archive the actual original in the private receipt if present.
    if known_digest and receipt_dir:
        original=Path(receipt_dir)/'original.srt'
        if original.is_file():
            raw=read_srt(original)
            if sha(raw)!=known_digest: raise ValueError('Receipt English checksum mismatch')
            if identify(decode_srt(raw))=='en' or receipt.get('english_digest')==known_digest:
                store(nas,video_rel,raw,original.name)
    candidates=[]
    uncertain=False
    for relative in sorted(rels,key=str):
        for location in (root,nas):
            p=contained(location,relative)
            if not p.is_file(): continue
            raw=read_srt(p)
            # Unlabelled/subfolder names from a receipt must match its precise SHA.
            exact=relative in {Path(video_rel).with_suffix(s) for s in ('.eng.srt','.en.srt','.english.srt','.eng.srt.backup')}
            if not exact and sha(raw)!=known_digest: continue
            if (sha(raw)!=known_digest or not (receipt or {}).get('english_digest')) and identify(decode_srt(raw))!='en':
                if exact: uncertain=True
                continue
            store(nas,video_rel,raw,p.name)
            candidates.append((p,raw))
    # Never unlink a file that isn't identical to its independently verified ZIP.
    candidates.sort(key=lambda entry: not entry[0].is_relative_to(root.resolve()))
    for path,raw in candidates:
        if not archived(nas,video_rel,sha(raw),len(raw)): raise ValueError('Missing verified backup')
        if read_srt(sp)!=sp_raw or nv.stat().st_size!=video_size: raise ValueError('NAS Spanish or video changed')
        if not can_modify(lv.parent): return 'active_or_unconfirmed'
        if not path.exists(): continue
        if read_srt(path)!=raw: raise ValueError('Subtitle changed after backup')
        path.unlink()
    if uncertain: return 'review_language'
    return 'archived' if candidates or known_digest else 'no_english'
