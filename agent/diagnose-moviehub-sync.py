"""Read-only diagnostic for the two MovieHub records under investigation."""
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

root = Path.home() / 'OneDrive' / 'Escritorio' / 'DEV' / 'MovieHub'
state = Path.home() / '.moviehub'
sys.path.insert(0, str(root))
from moviehub_synology import result_for, read_config
from subtitle_job import decode_srt
from subtitle_worker import subtitle_language
from moviehub_plex_backup import spanish_file, contained, read_srt

def ro(path):
    return sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=5)

def label(p):
    return p.name

def main():
    try:
        nas = read_config(state/'subtitles')
        print('NAS accesible:', nas.is_dir())
    except Exception as e:
        print('NAS no verificable:', type(e).__name__)
        return
    hfile=state/'history'/'history.sqlite3'
    mfile=state/'synology.sqlite3'
    if not hfile.is_file() or not mfile.is_file():
        print('No se encontro alguna de las dos bases locales.')
        return
    with closing(ro(hfile)) as h, closing(ro(mfile)) as m:
        rows=h.execute("select id,task_id,receipt,payload,dirty from records where lower(payload) like '%meet the parents%' or lower(payload) like '%gremlins%'").fetchall()
        print('Registros relacionados:', len(rows))
        if not rows: return
        for rid,task,receipt,raw,dirty in rows:
            record=json.loads(raw)
            print('\nPELICULA:', record.get('title',''), 'tarea:',task)
            print('Historial:',record.get('subtitle_status'),'pendiente de publicar:',bool(dirty),'recibo:',bool(receipt))
            manifest=m.execute('select payload,subtitle_status,checked_at,verified from media where id=?',(rid,)).fetchone()
            if not manifest:
                print('Sin manifiesto Synology; no hay ruta local comprobada.')
                continue
            items,sub,checked,verified=manifest
            items=json.loads(items)
            print('Monitor:',sub,'ultima comprobacion:',checked,'cerrado:',bool(verified))
            try:
                status=result_for(items,nas,sub)
                print('Verificacion real:',status['sync_status'],str(status['files_verified'])+'/'+str(status['files_total']))
            except Exception as e:
                print('Verificacion real: error',type(e).__name__)
            try:
                archive=m.execute('select status from plex_archive where id=?',(rid,)).fetchone()
                print('Respaldo ingles:',archive[0] if archive else 'sin registro')
            except sqlite3.Error:
                pass
            for item in items:
                print('  Registrado:', Path(item['path']).name, 'video' if item['video'] else 'subtitulo')
            videos=[x for x in items if x['video']]
            if len(videos)!=1: continue
            try:
                v=contained(nas,videos[0]['path'])
                if not v.is_file():
                    print('Video no encontrado en NAS.')
                    continue
                subs=sorted(p for p in v.parent.iterdir() if p.is_file() and p.suffix.lower()=='.srt')
                print('SRT en carpeta:', len(subs))
                for p in subs[:12]:
                    try:
                        raw=read_srt(p); blocks=decode_srt(raw)
                        print('  ',label(p),'idioma:',subtitle_language(blocks) or 'incierto','dialogos:',len(blocks))
                    except Exception as e:
                        print('  ',label(p),'no validable:',type(e).__name__)
                digest=None
                if receipt:
                    try:
                        data=json.loads((state/'subtitles'/'retire'/receipt/'complete.json').read_text(encoding='utf-8'))
                        digest=data.get('translated')
                    except (OSError,ValueError):
                        print('Recibo: no se pudo leer.')
                try:
                    selected,_=spanish_file(nas,v,subtitle_language,digest)
                    print('SRT espanol aceptado:',label(selected) if selected else 'NINGUNO')
                except Exception as e:
                    print('SRT espanol: error',type(e).__name__)
            except (OSError,ValueError) as e:
                print('Carpeta de video no verificable:',type(e).__name__)
    print('\nDiagnostico finalizado. No se modifico ningun archivo, base de datos ni tarea.')

if __name__=='__main__': main()
