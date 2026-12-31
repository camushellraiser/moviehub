"""Read-only, bounded NAS duplicate guard for new MovieHub tasks."""
import hashlib
import json
import os
import re
import stat
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path, PureWindowsPath

VIDEO = {'.mp4','.mkv','.avi','.mov','.m4v','.webm','.ts','.mpg','.mpeg','.m2ts','.wmv'}
QUALITY = re.compile(r'(?<![\w])(?:4320p|2160p|1080p|720p|480p|4k|8k)(?![\w])', re.I)
YEAR = re.compile(r'(?<!\d)(?:19|20)\d{2}(?!\d)')
POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='moviehub-nas-guard')
LOCK = threading.Lock()
_future = None

def normalized(s):
    s = unicodedata.normalize('NFKD', s.casefold())
    return ''.join(c for c in s if c.isalnum() and not unicodedata.combining(c))

def identity(name):
    p = PureWindowsPath(name)
    stem = p.stem if p.suffix.lower() in VIDEO else p.name
    q = QUALITY.search(stem)
    clean = re.sub(r'\[[^\]]*\]', ' ', stem[:q.start()] if q else stem)
    years = [y for y in YEAR.finditer(clean) if
             (y.start()==0 or not clean[y.start()-1].isalnum()) and
             (y.end()==len(clean) or not clean[y.end()].isalnum())]
    if not years:
        return None
    y = years[-1]
    title = normalized(clean[:y.start()])
    return (title, y.group()) if title else None

def checked_parts(name):
    p=PureWindowsPath(name)
    if p.is_absolute() or p.drive or p.root or not p.parts or any(
        x in ('.','..') or ':' in x or x.endswith((' ','.')) for x in p.parts):
        raise ValueError('Ruta de archivo no verificable')
    return p.parts

def load_nas():
    conf=json.loads((Path.home()/'.moviehub'/'synology.json').read_text(encoding='utf-8-sig'))
    root=str(conf['nas_root']).strip()
    if not root.startswith('\\\\') or not PureWindowsPath(root).is_absolute():
        raise ValueError('Ruta del NAS no configurada')
    return Path(root)

def safe_empty_directory(path, parent):
    """An empty ordinary directory is not a movie or a conflicting release."""
    try:
        return (path.is_dir() and not path.is_symlink() and
                not getattr(path, 'is_junction', lambda: False)() and
                path.resolve(strict=True).parent == parent.resolve(strict=True) and
                not any(path.iterdir()))
    except (OSError, ValueError):
        return False

def path_key(parts):
    return tuple(unicodedata.normalize('NFC', part).casefold() for part in parts)

def ordinary(st):
    # Windows junctions/reparse points must not be traversed either.
    return not (stat.S_ISLNK(st.st_mode) or
                getattr(st, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))

def fits_temporary_size(actual, expected):
    """BitComet may keep a sector-rounded logical length in unfinished files.

    Accept ordinary partial lengths and exact 512/4096-byte round-ups only.
    Never apply this allowance to final media or real sidecar files.
    """
    return 0 <= actual <= expected or (
        expected > 0 and actual in {((expected + sector - 1)//sector)*sector
                                   for sector in (512, 4096)})

def reusable_torrent_folder(folder, parent, selected, torrent_sizes, blocked=None):
    """Inspect an exact torrent destination without changing any files.

    Accept empty trees, known unfinished BitComet files, a short exact-name
    video, and original exact-name/size SRTs from the manifest. Never accept
    a final-sized video or unrelated/renamed files. BitComet, not this check,
    verifies piece integrity when it opens the original destination.
    """
    def reject(reason):
        if blocked is not None:
            blocked.append(reason)
        return None
    st=folder.lstat()
    if (not stat.S_ISDIR(st.st_mode) or not ordinary(st) or
            folder.resolve(strict=True).parent != parent.resolve(strict=True)):
        return reject("carpeta de destino no ordinaria")
    sizes={}
    for name,length in (torrent_sizes or {}).items():
        key=path_key(checked_parts(name))
        if key in sizes or type(length) is not int or not 0 <= length < 2**63:
            raise ValueError('Tamaños o rutas del torrent no verificables')
        sizes[key]=length
    chosen={path_key(checked_parts(n)) for n in selected}
    if torrent_sizes is not None and not chosen.issubset(sizes):
        raise ValueError('La selección no coincide con los metadatos')
    permitted=set()
    seen=set()
    todo=[(folder,())]
    entries=0
    while todo:
        base,rel=todo.pop()
        with os.scandir(base) as listing:
            for entry in listing:
                entries+=1
                if entries>2048 or len(rel)>32:
                    return reject("límite de inspección de la carpeta")
                key=path_key(rel+(entry.name,))
                if key in seen:
                    return reject("rutas ambiguas: "+entry.name)
                seen.add(key)
                st=entry.stat(follow_symlinks=False)
                if not ordinary(st):
                    return reject("enlace o punto de unión: "+entry.name)
                if stat.S_ISDIR(st.st_mode):
                    todo.append((Path(entry.path),rel+(entry.name,)))
                    continue
                if not stat.S_ISREG(st.st_mode):
                    return reject("archivo no ordinario: "+entry.name)
                # Exact temporary names only (including BitComet's boundary
                # pieces file). No wildcard allowance for unrelated files.
                if (sizes and len(key)==1 and
                        key[0]==path_key((folder.name+'.piece_part.bc!',))[0] and
                        st.st_size <= sum(sizes.values())):
                    continue
                if key[-1].endswith('.bc!'):
                    original=key[:-1]+(key[-1][:-4],)
                    if original not in sizes:
                        return reject("temporal no incluido en el torrent: "+"/".join(rel+(entry.name,)))
                    if fits_temporary_size(st.st_size,sizes[original]):
                        continue
                    return reject(f"temporal con tamaño incompatible: {entry.name} ({st.st_size} bytes; esperado {sizes[original]})")
                length=sizes.get(key)
                if length is None:
                    return reject("archivo no incluido en el torrent: "+"/".join(rel+(entry.name,)))
                suffix=PureWindowsPath(entry.name).suffix.lower()
                if suffix in VIDEO and key in chosen and st.st_size<length:
                    permitted.add(key)
                elif suffix=='.srt' and length>0 and st.st_size==length:
                    permitted.add(key)
                else:
                    return reject(f"archivo no temporal existente: {entry.name} ({st.st_size} bytes; esperado {length})")
    return permitted

def projection(root, selected, root_name, allow_empty_direct=False,
               torrent_sizes=None, reusable=None):
    # BitComet can use a containing torrent folder. Check both actual layouts.
    parts=[checked_parts(n) for n in selected]
    prefix=checked_parts(root_name) if root_name else ()
    if len(prefix)>1:
        raise ValueError('Carpeta de descarga no verificable')
    paths={tuple(x) for x in parts}
    for rel in parts:
        if PureWindowsPath(rel[-1]).suffix.lower() in VIDEO:
            stem=PureWindowsPath(rel[-1]).stem
            paths.update(rel[:-1]+(stem+ext,) for ext in ('.srt','.spa.srt','.eng.srt'))
    existing=set()
    if prefix:
        paths.update(prefix+x for x in tuple(paths))
        folder=root.joinpath(*prefix)
        try:
            folder.lstat()
        except FileNotFoundError:
            pass
        else:
            blocked=[]
            if allow_empty_direct:
                recovered=set() if safe_empty_directory(folder,root) else None
            else:
                recovered=reusable_torrent_folder(folder,root,selected,torrent_sizes,blocked)
            if recovered is None:
                message='Ya existe la carpeta de destino en el NAS con archivos completos o no verificables: '+prefix[0]
                if blocked: message+=' · '+blocked[0]
                return ('collision',message)
            existing={path_key(prefix)+x for x in recovered}
    for rel in paths:
        p=root.joinpath(*rel)
        try:
            p.lstat()
        except FileNotFoundError:
            continue
        if path_key(rel) in existing:
            continue
        # Includes subtitle collisions; no replacement outside the exact
        # validated recovery folder is authorized.
        return ('collision', 'Coincide una ruta de archivo en el NAS: '+rel[-1])
    if reusable is not None:
        reusable.update(existing)
    return None

def scan(root, selected, root_name, approval=None, allow_empty_direct=False, torrent_sizes=None):
    if not root.is_dir():
        raise OSError('NAS no disponible')
    wanted=[n for n in selected if PureWindowsPath(n).suffix.lower() in VIDEO]
    if not wanted:
        raise ValueError('No se seleccionó un video')
    identities={identity(n) for n in wanted}
    # Some older torrent filenames omit the year; use the containing release name
    # only when a single movie was selected and the root identifies it.
    if None in identities and len(wanted)==1 and identity(root_name or ''):
        identities={identity(root_name)}
    if None in identities:
        return ('unknown', 'No se reconoce título y año en el video; revisa el nombre antes de importar.')
    reusable=set()
    collision=projection(root,selected,root_name,allow_empty_direct,torrent_sizes,reusable)
    if collision:
        return collision
    # Synology Peliculas has release folders immediately beneath the share.
    # Root-level videos are also supported. Inspect matching or unnamed
    # folders, including nested media, and never follow links or read movie bytes.
    matches=[]
    wanted_basenames={normalized(PureWindowsPath(n).stem) for n in wanted}
    def add(path, name, parent):
        if path_key(path.relative_to(root).parts) in reusable:
            return
        if not (identity(name) in identities or identity(parent) in identities):
            return
        if normalized(PureWindowsPath(name).stem) in wanted_basenames:
            matches.append(('duplicate', name, str(path.relative_to(root))))
        else:
            # Same or unknown quality is a potential duplicate, not an automatic
            # different edition. Explicit confirmation is still required.
            matches.append(('version', name, str(path.relative_to(root))))
    def inspect_folder(folder):
        for base, dirs, files in os.walk(folder, followlinks=False,onerror=lambda e: (_ for _ in ()).throw(e)):
            dirs[:]=[d for d in dirs if not d.startswith(('@','.','#'))]
            for name in files:
                p=Path(base)/name
                if p.suffix.lower() in VIDEO and not p.is_symlink():
                    add(p,name,Path(base).name if identity(Path(base).name) else folder.name)
    with os.scandir(root) as entries:
        for e in entries:
            if e.name.startswith(('@','.','#')):
                continue
            if e.is_file(follow_symlinks=False) and Path(e.name).suffix.lower() in VIDEO:
                add(Path(e.path),e.name,'')
            elif e.is_dir(follow_symlinks=False) and (identity(e.name) in identities or identity(e.name) is None):
                inspect_folder(Path(e.path))
    if not matches:
        # Recheck the exact target after the broader duplicate scan.
        return projection(root,selected,root_name,allow_empty_direct,torrent_sizes) or ('clear','')
    names='; '.join(sorted({name for _,name,_ in matches})[:4])
    if any(kind=='duplicate' for kind,_,_ in matches):
        return ('duplicate','Ya existe el mismo nombre de video en el NAS: '+names)
    # Approval is tied to this exact set of detected paths and selected metadata.
    # It cannot authorize a same-path or same-video-name collision.
    fingerprint=hashlib.sha256(json.dumps([sorted(matches), sorted(selected),root_name],
                                 ensure_ascii=False).encode('utf-8')).hexdigest()
    if approval==fingerprint:
        # Check exact destinations again after the scan.
        return projection(root,selected,root_name,allow_empty_direct,torrent_sizes) or ('clear','')
    return ('version',fingerprint+' | '+names)

def scan_direct(root, selected, root_name, approval=None):
    # Direct editions may not contain a year. Do not infer one or reject them:
    # still require a free exact destination and no duplicate video basename.
    if not root.is_dir(): raise OSError('NAS no disponible')
    if all(identity(n) for n in selected):
        return scan(root,selected,root_name,approval,allow_empty_direct=True)
    collision=projection(root,selected,root_name,allow_empty_direct=True)
    if collision: return collision
    wanted={normalized(PureWindowsPath(n).name) for n in selected}
    for base,dirs,files in os.walk(root,followlinks=False,onerror=lambda e: (_ for _ in ()).throw(e)):
        dirs[:]=[d for d in dirs if not d.startswith(('@','.','#')) and d!='MovieHub-Respaldo-subtitulos']
        for name in files:
            if normalized(name) in wanted:
                return ('duplicate','Ya existe el mismo nombre de video en el NAS: '+name)
    return ('clear','')

def check(selected, root_name, approval=None, timeout=15, direct=False, torrent_sizes=None):
    global _future
    with LOCK:
        if _future is not None and not _future.done():
            return ('unavailable','La consulta anterior al NAS sigue pendiente; vuelve a intentar.')
        _future=POOL.submit(lambda:scan_direct(load_nas(),selected,root_name,approval) if direct else
                            scan(load_nas(),selected,root_name,approval,torrent_sizes=torrent_sizes))
        future=_future
    try:
        return future.result(timeout=timeout)
    except TimeoutError:
        return ('unavailable','El NAS no respondió a tiempo; vuelve a intentar.')
    except (OSError,ValueError,KeyError,TypeError):
        return ('unavailable','No se pudo verificar la carpeta del NAS; revisa conexión y configuración.')
