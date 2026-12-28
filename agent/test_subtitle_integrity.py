import json
import importlib.util
import sys
import types
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch,MagicMock
from subtitle_job import decode_srt,prepare_language_pair,finish_language_pair,process as translate_file
from subtitle_integrity import inspect
from moviehub_plex_backup import store,sha
from moviehub_subsync import process,receipt_digest

ENG=['We must leave before the sun goes down.','He is waiting for us at the next station.','I know the way.']
ESP=['Debemos partir antes de que se ponga el sol.','Nos está esperando en la próxima estación.','Conozco el camino.']
def stamp(ms):
    h,ms=divmod(ms,3600000);m,ms=divmod(ms,60000);s,ms=divmod(ms,1000)
    return f'{h:02}:{m:02}:{s:02},{ms:03}'
def srt(rows):
    return ''.join(f'{i}\n{stamp(a)} --> {stamp(b)}\n{t}\n\n' for i,(a,b,t) in enumerate(rows,1)).encode('utf-8')
def sample():
    en=[];good=[];bad=[];merged=[]
    for i in range(32):
        a=10000+i*22000
        for j in range(3):
            start=a+j*3000;end=start+2999
            en.append((start,end,ENG[j]))
            good.append((start,end,ESP[j]))
        bad.append((a,a+8999,ESP[-1]))
        merged.append((a,a+8999,' '.join(ESP)))
    return srt(en),srt(good),srt(bad),srt(merged)

class IntegrityTests(unittest.TestCase):
    def setUp(self):self.en,self.good,self.bad,self.merged=sample()
    def test_collapsed_original(self):
        r=inspect(decode_srt(self.bad),decode_srt(self.en))
        self.assertEqual(r.status,'corrupt');self.assertEqual(r.merged,32)
        self.assertEqual(r.severe,32)
    def test_legitimate_segmentation_not_rejected(self):
        self.assertEqual(inspect(decode_srt(self.merged),decode_srt(self.en)).status,'compatible')
        self.assertEqual(inspect(decode_srt(self.good),decode_srt(self.en)).status,'compatible')
    def test_other_edition_never_auto_replaced(self):
        far=srt([(10000+i*22000+12000000,19000+i*22000+12000000,ESP[-1]) for i in range(32)])
        self.assertNotEqual(inspect(decode_srt(far),decode_srt(self.en)).status,'corrupt')
    def test_long_fragments_with_no_reference(self):
        raw=srt([(i*25000+1000,i*25000+17000,'Pero...') for i in range(20)])
        self.assertEqual(inspect(decode_srt(raw)).status,'suspect')

    def test_completed_pair_replacement_retains_bad_file_and_never_touches_video(self):
        for canonical in (True,False):
            with self.subTest(canonical=canonical),tempfile.TemporaryDirectory() as tmp:
                base=Path(tmp);root=base/'media';folder=root/'movie';folder.mkdir(parents=True)
                state=base/'state';state.mkdir()
                video=folder/'movie.mp4';video.write_bytes(b'video')
                eng=folder/'movie.eng.srt';eng.write_bytes(self.en)
                bad=video.with_suffix('.spa.srt') if canonical else folder/'downloaded.es.srt'
                bad.write_bytes(self.bad)
                staged=state/'generated.srt';staged.write_bytes(self.good)
                identify=lambda blocks:'en' if blocks[0][2]==ENG[0] else 'es'
                journal=prepare_language_pair(video,eng,staged,folder,root,state,'1','a'*40,identify,
                                               generated=True,archive_english=True,rejected_spanish=bad)
                self.assertEqual(bad.read_bytes(),self.bad)
                self.assertEqual((journal.parent/'rejected.spa.srt').read_bytes(),self.bad)
                with self.assertRaises(RuntimeError):
                    finish_language_pair(journal,root,lambda *_:(_ for _ in ()).throw(RuntimeError('offline')))
                self.assertEqual(bad.read_bytes(),self.bad)
                finish_language_pair(journal,root,lambda *_:None)
                self.assertEqual(video.read_bytes(),b'video')
                self.assertEqual(video.with_suffix('.spa.srt').read_bytes(),self.good)
                self.assertEqual(video.with_suffix('.eng.srt.backup').read_bytes(),self.en)
                self.assertEqual((journal.parent/'rejected.spa.srt').read_bytes(),self.bad)
                if not canonical:self.assertFalse(bad.exists())
    def test_reject_mutation_during_retirement(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);root=base/'media';folder=root/'movie';folder.mkdir(parents=True)
            state=base/'state';state.mkdir()
            video=folder/'movie.mp4';video.write_bytes(b'video')
            eng=folder/'movie.eng.srt';eng.write_bytes(self.en)
            bad=video.with_suffix('.spa.srt');bad.write_bytes(self.bad)
            staged=state/'generated.srt';staged.write_bytes(self.good)
            identify=lambda blocks:'en' if blocks[0][2]==ENG[0] else 'es'
            j=prepare_language_pair(video,eng,staged,folder,root,state,'1','a'*40,identify,
                                    generated=True,archive_english=True,rejected_spanish=bad)
            def retire(*_):bad.write_bytes(b'changed externally')
            with self.assertRaises(ValueError):finish_language_pair(j,root,retire)
            self.assertEqual(bad.read_bytes(),b'changed externally')
            self.assertEqual((j.parent/'rejected.spa.srt').read_bytes(),self.bad)

    def test_historical_rebuild_and_read_only_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);root=base/'HP';nas=base/'NAS';state=base/'subtitles';state.mkdir()
            root.mkdir();nas.mkdir();rel='title/movie.mp4';video=nas/rel;video.parent.mkdir();video.write_bytes(b'movie')
            target=video.with_suffix('.spa.srt');target.write_bytes(self.bad)
            zip_path=store(nas,rel,self.en,'original.srt')
            rid='a'*64
            item={'path':'title/movie.spa.srt','digest':sha(self.bad),'size':len(self.bad),'mtime':1,'video':False}
            eng={'path':'title/movie.eng.srt.backup','digest':sha(self.en),'size':len(self.en),'mtime':1,'video':False,'english_archive':True}
            pair=dict(video=video,target=target,raw=self.bad,manifest=[item,eng],item=item,original=sha(self.bad),task='123',
                      video_h=root/rel,video_n=video,sub_n=target,video_rel=rel,english_digest=sha(self.en))
            with closing(sqlite3.connect(base/'synology.sqlite3')) as db,db:
                db.execute('create table media(id text,task_id text,payload text,verified integer,checked_at text)')
                db.execute('insert into media values(?,?,?,?,?)',(rid,'123',json.dumps([item,eng]),1,'now'))
            (base/'history').mkdir()
            with closing(sqlite3.connect(base/'history'/'history.sqlite3')) as db,db:
                db.execute('create table records(id text,payload text,dirty integer)')
                db.execute('insert into records values(?,?,?)',(rid,json.dumps({'subtitle_status':'spanish','subtitle_done':32,'subtitle_total':32}),0))
            with patch('moviehub_subsync.exact_pair',return_value=pair),patch('moviehub_subsync.repair_safe') as safe,patch('moviehub_subsync.analyze') as timing,patch('subtitle_job.translate',side_effect=lambda lines:[ESP[ENG.index(t)] for t in lines]) as tr:
                status,detail=process(state,rid,'auto',None,'',root,nas)
                self.assertEqual(status,'review');self.assertEqual(target.read_bytes(),self.bad);tr.assert_not_called()
                status,detail=process(state,rid,'repair',None,'',root,nas)
                self.assertEqual(status,'corrected');timing.assert_not_called();self.assertGreaterEqual(safe.call_count,2)
            self.assertEqual([b[:2] for b in decode_srt(target.read_bytes())],[b[:2] for b in decode_srt(self.en)])
            self.assertEqual(len(decode_srt(target.read_bytes())),96)
            self.assertEqual((base/'subtitle-sync'/'backups'/rid/(sha(self.bad)+'.srt')).read_bytes(),self.bad)
            self.assertTrue(zip_path.is_file())
            self.assertEqual(receipt_digest(state,rid,sha(self.bad)),sha(target.read_bytes()))
            with closing(sqlite3.connect(base/'history'/'history.sqlite3')) as db:
                record,dirty=db.execute('select payload,dirty from records where id=?',(rid,)).fetchone()
                self.assertEqual(json.loads(record)['subtitle_total'],96);self.assertEqual(dirty,1)
            self.assertEqual(video.read_bytes(),b'movie')

    def test_live_worker_regenerates_corrupt_native_before_accepting(self):
        bitcomet=types.ModuleType('bitcomet_details')
        for key in ('ROOT','completed_details','completed_files','retire_only'):setattr(bitcomet,key,None)
        requests=types.ModuleType('requests');requests.Session=MagicMock()
        for name in ('ConnectionError','Timeout','HTTPError'):setattr(requests,name,type(name,(Exception,),{}))
        spec=importlib.util.spec_from_file_location('integrity_test_worker',Path(__file__).with_name('subtitle_worker.py'))
        module=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,{'bitcomet_details':bitcomet,'requests':requests}):spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);root=base/'media';folder=root/'title';folder.mkdir(parents=True)
            state=base/'state';state.mkdir()
            video=folder/'movie.mp4';video.write_bytes(b'video')
            bad=video.with_suffix('.spa.srt');bad.write_bytes(self.bad)
            en=video.with_suffix('.eng.srt');en.write_bytes(self.en)
            worker=module.SubtitleWorker('dummy');worker.state=state
            self.addCleanup(worker.pool.shutdown)
            identify=lambda blocks:'en' if blocks[0][2]==ENG[0] else 'es'
            with patch.object(module,'ROOT',root),patch.object(module,'completed_details',return_value={'folder':folder,'infohash':'a'*40}),patch.object(module,'completed_files',return_value=[video,bad,en]),patch.object(module,'retire_only') as retire,patch.object(module,'subtitle_language',side_effect=identify),patch('subtitle_job.translate',side_effect=lambda lines:[ESP[ENG.index(t)] for t in lines]):
                worker.run('1')
            self.assertEqual(worker.progress['1']['subtitle_status'],'replaced')
            self.assertEqual(worker.progress['1']['subtitle_total'],96)
            self.assertEqual(len(decode_srt(bad.read_bytes())),96)
            self.assertEqual(next(state.glob('retire/*/rejected.spa.srt')).read_bytes(),self.bad)
            retire.assert_called_once()

    def test_archive_source_checksum_and_private_path_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);root=base/'NAS';root.mkdir();state=base/'state';state.mkdir()
            video=root/'movie.mp4';video.write_bytes(b'video')
            sub=state/'random.eng.srt';sub.write_bytes(self.en)
            with self.assertRaises(ValueError):
                translate_file(video,sub,state,allowed_root=root,output_path=state/'target.srt',archive_digest=sha(self.en))

if __name__=='__main__':unittest.main()
