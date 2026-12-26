"""Resume a retired MovieHub translation from its exact verified local files.

This utility stages a validated subtitle and a normal MovieHub journal.
The main HP agent alone verifies task retirement and publishes media sidecars.
It never downloads a movie or modifies either video file.
"""
import argparse
import hashlib
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

root = Path.home() / 'OneDrive' / 'Escritorio' / 'DEV' / 'MovieHub'
sys.path.insert(0, str(root))
from bitcomet_details import ROOT
from moviehub_synology import read_config, result_for
from moviehub_plex_backup import contained, read_srt
from subtitle_job import decode_srt, process, prepare_language_pair
from subtitle_worker import subtitle_language

def ro(path):
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=5)

def find_pair(state, title):
    with closing(ro(state/'history'/'history.sqlite3')) as history:
        rows=history.execute("select id,task_id,infohash,receipt,payload from records where lower(json_extract(payload,'$.title'))=lower(?)",(title,)).fetchall()
    if len(rows)!=1:
        raise ValueError('No existe exactamente un registro con ese titulo')
    rid,task,infohash,receipt,raw=rows[0]
    record=json.loads(raw)
    if receipt or record.get('subtitle_status') not in ('error','review_language','replacement_review','replacement_waiting','not_checked'):
        raise ValueError('El historial no corresponde a una traduccion recuperable sin recibo')
    if not task.isdigit() or not re.fullmatch(r'[a-fA-F0-9]{40}',infohash):
        raise ValueError('Identidad de tarea no verificable')
    with closing(ro(state/'synology.sqlite3')) as sync:
        row=sync.execute('select payload,subtitle_status from media where id=? and task_id=?',(rid,task)).fetchone()
    if not row: raise ValueError('No se encontro manifiesto exacto')
    items=json.loads(row[0]); nas=read_config(state/'subtitles')
    result=result_for(items,nas,row[1])
    if result['files_verified']!=result['files_total']:
        raise ValueError('El NAS no confirma todos los archivos originales')
    videos=[x for x in items if x['video']]
    subs=[x for x in items if not x['video'] and x.get('digest') and not x.get('english_archive') and Path(x['path']).suffix.lower()=='.srt']
    if len(videos)!=1 or len(subs)!=1:
        raise ValueError('Se necesita un video y un SRT original inequivocos')
    v,e=videos[0],subs[0]
    video=contained(ROOT,v['path']); source=contained(ROOT,e['path'])
    if not video.is_file() or video.parent==ROOT.resolve() or video.parent!=source.parent:
        raise ValueError('No se encontro el video original en su carpeta de HP')
    stat=video.stat()
    if stat.st_size!=v['size'] or abs(stat.st_mtime-v['mtime'])>2:
        raise ValueError('El video local ya no coincide con el manifiesto')
    raw_srt=read_srt(source)
    if len(raw_srt)!=e['size'] or hashlib.sha256(raw_srt).hexdigest()!=e['digest']:
        raise ValueError('El SRT local no coincide con el original registrado')
    blocks=decode_srt(raw_srt)
    if subtitle_language(blocks)!='en':
        raise ValueError('El contenido del SRT original no es ingles confirmado')
    return task,infohash,video,source,len(blocks),e['digest']

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--title',required=True)
    args=parser.parse_args()
    base=Path.home()/'.moviehub'
    state=base/'subtitles'
    try:
        task,h,video,source,count,digest=find_pair(base,args.title)
        print('Recuperando:',args.title,flush=True)
        print('SRT ingles verificado:',count,'dialogos. No se descargara la pelicula.',flush=True)
        key=hashlib.sha256((str(source)+':'+digest).encode()).hexdigest()
        staged=state/'staged'/(key+'.srt')
        def report(status,done,total):
            print(f'{status}: {done}/{total}',flush=True)
        process(video,source,state,False,report,allowed_root=video.parent,output_path=staged)
        # Repeat exact checks after a potentially long translation, before
        # handing off the normal journal to the running MovieHub agent.
        latest=find_pair(base,args.title)
        if latest!=(task,h,video,source,count,digest):
            raise ValueError('La identidad cambio durante la traduccion')
        journal=prepare_language_pair(video,source,staged,video.parent,ROOT,state,
                                      task,h,subtitle_language,generated=True,archive_english=True)
        print('Subtitulo validado. Diario de recuperacion preparado:',journal.parent.name[:12],flush=True)
        print('El agente de HP verificara la tarea, aplicara el SRT y actualizara Synology.',flush=True)
    except Exception as exc:
        print('Recuperacion detenida de forma segura:',type(exc).__name__,str(exc),file=sys.stderr)
        print('El original se conserva; no se descargo ni se borro el video.',file=sys.stderr)
        raise SystemExit(1)

if __name__=='__main__': main()
