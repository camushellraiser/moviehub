import json
import sqlite3
import tempfile
import unittest
import sys
import types
from pathlib import Path
from contextlib import closing
from unittest.mock import patch
from moviehub_plex_backup import migrate, archive_path, archived, sha, store
from subtitle_job import prepare_language_pair, finish_language_pair

def srt(text):
    return ('1\n00:00:00,000 --> 00:00:01,000\n'+text+'\n').encode('utf-8')
EN=srt('Hello, my friend. How are you today?')
ES=srt('Hola, amigo. ¿Cómo estás hoy?')
def identify(blocks):
    return 'es' if 'Hola' in blocks[0][2] else 'en' if 'Hello' in blocks[0][2] else None

class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name)
        self.root=self.base/'HP';self.nas=self.base/'NAS';self.state=self.base/'state'
        self.rel=Path('Movie (2025)')/'Movie (2025).mp4'
        self.lv=self.root/self.rel;self.nv=self.nas/self.rel
        for p in (self.lv,self.nv):
            p.parent.mkdir(parents=True)
            p.write_bytes(b'video')
        self.es=self.nv.with_suffix('.spa.srt');self.es.write_bytes(ES)
        self.en=self.nv.with_suffix('.eng.srt');self.en.write_bytes(EN)
        self.state.mkdir()
    def migrate(self,**kw):
        return migrate(self.nas,self.root,self.rel,5,identify,kw.pop('can_modify',lambda _:True),**kw)
    def test_nas_only_idempotent(self):
        self.lv.unlink()
        self.assertEqual(self.migrate(),'archived')
        self.assertTrue(archived(self.nas,self.rel,sha(EN),len(EN)))
        self.assertFalse(self.en.exists())
        self.assertEqual(self.es.read_bytes(),ES)
        self.assertEqual(self.nv.read_bytes(),b'video')
        self.assertEqual(self.migrate(),'no_english')
        self.en.write_bytes(EN) # delayed Synology copy
        self.assertEqual(self.migrate(),'archived')
        self.assertFalse(self.en.exists())
    def test_no_spanish_no_removal(self):
        self.es.unlink()
        self.assertEqual(self.migrate(),'waiting_spanish')
        self.assertEqual(self.en.read_bytes(),EN)
        self.assertFalse(archive_path(self.nas,self.rel,sha(EN)).exists())
    def test_active_or_uncertain_no_removal(self):
        self.assertEqual(self.migrate(can_modify=lambda _:False),'active_or_unconfirmed')
        self.assertTrue(self.en.exists())
    def test_bad_archive_no_removal(self):
        p=archive_path(self.nas,self.rel,sha(EN))
        p.parent.mkdir(parents=True);p.write_bytes(b'corrupt')
        with self.assertRaises(ValueError): self.migrate()
        self.assertTrue(self.en.exists())
        self.assertEqual(p.read_bytes(),b'corrupt')
    def test_old_raw_source_on_nas_and_local(self):
        raw_local=self.lv.parent/'English.srt';raw_local.write_bytes(EN)
        raw_nas=self.nv.parent/'English.srt';raw_nas.write_bytes(EN)
        unrelated=self.nv.parent/'Commentary.eng.srt';unrelated.write_bytes(EN)
        receipt={'english_digest':sha(EN),'inputs':[{'path':str(raw_local),'digest':sha(EN)}]}
        self.assertEqual(self.migrate(receipt=receipt),'archived')
        self.assertFalse(raw_local.exists());self.assertFalse(raw_nas.exists());self.assertFalse(self.en.exists())
        self.assertTrue(unrelated.exists())
    def test_unrelated_wrong_video_and_language(self):
        self.en.write_bytes(ES)
        self.assertEqual(self.migrate(),'review_language')
        self.assertTrue(self.en.exists())
        self.assertEqual(migrate(self.nas,self.root,self.rel,100,identify,lambda _:True),'waiting_video')
    def test_new_pair_and_private_backup(self):
        e=self.lv.parent/'English.srt';e.write_bytes(EN)
        sp=self.lv.parent/'Spanish.srt';sp.write_bytes(ES)
        j=prepare_language_pair(self.lv,e,sp,self.lv.parent,self.root,self.state,'1','a'*40,identify,archive_english=True)
        finish_language_pair(j,self.root,lambda *args:None)
        self.assertFalse(e.exists())
        self.assertFalse(self.lv.with_suffix('.eng.srt').exists())
        staged=self.lv.with_suffix('.eng.srt.backup')
        self.assertEqual(staged.read_bytes(),EN)
        receipt=json.loads(j.with_name('complete.json').read_text())
        self.assertEqual(self.migrate(receipt=receipt,receipt_dir=j.parent),'archived')
        self.assertFalse(staged.exists())
        self.assertEqual((j.parent/'original.srt').read_bytes(),EN)
        self.assertTrue(archived(self.nas,self.rel,sha(EN),len(EN)))
    def test_archive_write_failure_and_unrelated(self):
        with patch('moviehub_plex_backup.publish_verified',side_effect=PermissionError('read-only')):
            with self.assertRaises(PermissionError): self.migrate()
        self.assertTrue(self.en.is_file())
        self.assertTrue(self.es.is_file())

class MonitorTests(unittest.TestCase):
    def monitor(self):
        import importlib
        # Test the genuine monitor with only the external service modules stubbed
        # in the sandbox; HP already has these runtime dependencies installed.
        try:
            import moviehub_synology as monitor
            return monitor
        except ModuleNotFoundError:
            bit=types.ModuleType('bitcomet_details')
            bit.ROOT=Path('E:/Peliculas')
            for name in ('completed_details','completed_files','task_inventory','task_folder'):
                setattr(bit,name,lambda *args:None)
            worker=types.ModuleType('subtitle_worker');worker.subtitle_language=identify
            with patch.dict(sys.modules,{'bitcomet_details':bit,'subtitle_worker':worker}):
                return importlib.import_module('moviehub_synology')
    def test_archive_counts_as_verified_and_failure_does_not(self):
        m=self.monitor()
        with tempfile.TemporaryDirectory() as d:
            nas=Path(d);rel=Path('Movie')/'Movie.mp4';v=nas/rel
            v.parent.mkdir();v.write_bytes(b'video')
            s=v.with_suffix('.spa.srt');s.write_bytes(ES)
            items=m.media_manifest([v,s],nas)
            items.append(dict(path=str(rel.with_suffix('.eng.srt.backup')),size=len(EN),
                mtime=0,digest=sha(EN),video=False,english_archive=True))
            self.assertEqual(m.result_for(items,nas,'replaced')['files_verified'],2)
            store(nas,rel,EN,'English.srt')
            self.assertEqual(m.result_for(items,nas,'replaced')['sync_status'],'verified')
    def test_history_manifest_nas_only(self):
        m=self.monitor()
        with tempfile.TemporaryDirectory() as d:
            r=Path(d);root=r/'HP';root.mkdir();nas=r/'NAS';nas.mkdir()
            rel=Path('Movie')/'Movie.mp4';v=nas/rel
            v.parent.mkdir();v.write_bytes(b'video')
            v.with_suffix('.spa.srt').write_bytes(ES)
            en=v.with_suffix('.eng.srt');en.write_bytes(EN)
            db=sqlite3.connect(':memory:')
            self.addCleanup(db.close)
            db.execute('create table media(id text, payload text)')
            db.execute('create table plex_archive(id text primary key, checked_at text, status text)')
            db.execute('insert into media values(?,?)',('abc',json.dumps([{'path':str(rel),'size':5,'video':True}])))
            records=[('abc','1','a'*40,None,json.dumps({'title':'Movie','subtitle_status':'spanish'}))]
            with patch.object(m,'ROOT',root),patch.object(m,'task_inventory',return_value={}),patch.object(m,'subtitle_language',identify):
                m.archive_cycle(db,records,{},nas,None,None,{})
            self.assertFalse(en.exists())
            self.assertTrue(archived(nas,rel,sha(EN),len(EN)))
            self.assertEqual(db.execute('select status from plex_archive').fetchone()[0],'archived')

    def test_retired_stale_nas_state_reconciles_only_exact_spanish(self):
        m=self.monitor()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);nas=root/'NAS';nas.mkdir()
            video=nas/'Film.mp4';video.write_bytes(b'video')
            sp=video.with_suffix('.spa.srt');sp.write_bytes(ES)
            items=m.media_manifest([video],nas)
            history=root/'history.sqlite3'
            with closing(sqlite3.connect(history)) as hist, hist:
                hist.execute('create table records(id text primary key,task_id text,receipt text,payload text,dirty integer)')
                hist.execute('insert into records values(?,?,?,?,?)',('abc','1',None,json.dumps({'subtitle_status':'not_checked','title':'Film'}),0))
            with closing(sqlite3.connect(':memory:')) as db, db:
                db.execute('create table media(id text primary key,task_id text,payload text,subtitle_status text,checked_at text,verified integer default 0)')
                m.save_manifest(db,'abc','1',items,'not_checked')
                before=m.result_for(items,nas,'not_checked')
                self.assertEqual((before['sync_status'], before['files_verified']),('waiting_subtitles',1))
                sp.write_bytes(EN)
                self.assertIsNone(m.reconcile_retired(db,history,'abc','1',items,'not_checked',nas,identify))
                sp.write_bytes(ES)
                video.write_bytes(b'wrong video')
                self.assertIsNone(m.reconcile_retired(db,history,'abc','1',items,'not_checked',nas,identify))
                video.write_bytes(b'video')
                result=m.reconcile_retired(db,history,'abc','1',items,'not_checked',nas,identify)
                self.assertEqual(result['sync_status'],'verified')
                self.assertEqual(result['files_verified'],2)
                self.assertEqual(db.execute('select subtitle_status from media').fetchone()[0],'spanish')
            with closing(sqlite3.connect(history)) as hist, hist:
                payload,dirty=hist.execute('select payload,dirty from records').fetchone()
                self.assertEqual(json.loads(payload)['subtitle_status'],'spanish')
                self.assertEqual(dirty,1)
            self.assertEqual(video.read_bytes(),b'video')
            self.assertEqual(sp.read_bytes(),ES)

    def test_retired_history_final_status_not_downgraded(self):
        m=self.monitor()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);nas=root/'NAS';nas.mkdir()
            video=nas/'Movie.mp4';video.write_bytes(b'video')
            sp=video.with_suffix('.spa.srt');sp.write_bytes(ES)
            items=m.media_manifest([video,sp],nas)
            history=root/'history.sqlite3'
            payload=json.dumps({'subtitle_status':'replaced','title':'Movie'})
            with closing(sqlite3.connect(history)) as hist, hist:
                hist.execute('create table records(id text primary key,task_id text,receipt text,payload text,dirty integer)')
                hist.execute('insert into records values(?,?,?,?,?)',('abc','1',None,payload,0))
            with closing(sqlite3.connect(':memory:')) as db, db:
                db.execute('create table media(id text primary key,task_id text,payload text,subtitle_status text,checked_at text,verified integer default 0)')
                m.save_manifest(db,'abc','1',items,'not_checked')
                self.assertIsNone(m.reconcile_retired(db,history,'abc','2',items,'not_checked',nas,identify))
                self.assertEqual(m.reconcile_retired(db,history,'abc','1',items,'not_checked',nas,identify)['sync_status'],'verified')
                self.assertEqual(db.execute('select subtitle_status from media').fetchone()[0],'replaced')
            with closing(sqlite3.connect(history)) as hist, hist:
                self.assertEqual(hist.execute('select payload,dirty from records').fetchone(),(payload,0))

    def test_retired_reconciliation_closes_history_connection(self):
        m=self.monitor()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);nas=root/'NAS';nas.mkdir()
            video=nas/'Film.mp4';video.write_bytes(b'video')
            video.with_suffix('.spa.srt').write_bytes(ES)
            items=m.media_manifest([video],nas)
            history=root/'history.sqlite3'
            with closing(sqlite3.connect(history)) as hist, hist:
                hist.execute('create table records(id text primary key,task_id text,receipt text,payload text,dirty integer)')
                hist.execute('insert into records values(?,?,?,?,?)',('abc','1',None,json.dumps({'subtitle_status':'not_checked'}),0))
            with closing(sqlite3.connect(':memory:')) as db, db:
                db.execute('create table media(id text primary key,task_id text,payload text,subtitle_status text,checked_at text,verified integer default 0)')
                m.save_manifest(db,'abc','1',items,'not_checked')
                original_connect=sqlite3.connect
                connections=[]
                def track_connection(*args,**kwargs):
                    connection=original_connect(*args,**kwargs)
                    connections.append(connection)
                    return connection
                with patch.object(m.sqlite3,'connect',side_effect=track_connection):
                    self.assertIsNone(m.reconcile_retired(db,history,'abc','2',items,'not_checked',nas,identify))
                    self.assertEqual(m.reconcile_retired(db,history,'abc','1',items,'not_checked',nas,identify)['sync_status'],'verified')
                self.assertEqual(len(connections),2)
                # POSIX can unlink open databases; Windows cannot. Assert
                # closure explicitly so both platforms catch the regression.
                for connection in connections:
                    with self.assertRaises(sqlite3.ProgrammingError):
                        connection.execute('select 1')
            history.unlink()
            self.assertFalse(history.exists())


    def test_automatic_retired_recovery_is_exact_and_never_redownloads(self):
        from moviehub_retired import candidates, exact_pair, recover
        import subtitle_job
        m=self.monitor()
        with tempfile.TemporaryDirectory() as d:
            base=Path(d);root=base/'HP';nas=base/'NAS';state=base/'state'
            rel=Path('Movie')/'Film.mp4'
            video=root/rel;source=video.with_suffix('.srt')
            video.parent.mkdir(parents=True);video.write_bytes(b'video')
            source.write_bytes(EN)
            (nas/rel).parent.mkdir(parents=True)
            (nas/rel).write_bytes(b'video');(nas/rel.with_suffix('.srt')).write_bytes(EN)
            items=m.media_manifest([video,source],root)
            state.mkdir();(state/'history').mkdir()
            history=state/'history'/'history.sqlite3'
            with closing(sqlite3.connect(history)) as hist, hist:
                hist.execute('create table records(id text primary key,task_id text,infohash text,receipt text,payload text,dirty integer)')
                hist.execute('insert into records values(?,?,?,?,?,?)',('abc','12','a'*40,None,json.dumps({'subtitle_status':'error'}),0))
            with closing(sqlite3.connect(state/'synology.sqlite3')) as db,db:
                db.execute('create table media(id text primary key, task_id text,payload text,subtitle_status text)')
                db.execute('insert into media values(?,?,?,?)',('abc','12',json.dumps(items),'error'))
            def staged(*args,**kwargs):
                output=kwargs['output_path'];output.parent.mkdir(parents=True,exist_ok=True);output.write_bytes(ES)
            with patch.dict(sys.modules,{'moviehub_synology':m}),patch.object(m,'read_config',return_value=nas),patch.object(subtitle_job,'process',side_effect=staged) as translate:
                self.assertEqual(candidates(state,{}),[('abc','12')])
                self.assertEqual(candidates(state,{'12':{}}),[])
                self.assertEqual(exact_pair(state,'abc',root,identify)[2:4],(video,source))
                with self.assertRaises(ValueError):
                    recover(state,'abc',root,identify,lambda:{'12':{}},lambda *args:None)
                translate.assert_not_called()
                # A manually supplied sidecar wins over speculative recovery.
                manual=video.with_suffix('.es.srt');manual.write_bytes(ES)
                with self.assertRaises(ValueError): exact_pair(state,'abc',root,identify)
                self.assertEqual(manual.read_bytes(),ES);manual.unlink()
                # A task returning while translating must not create a journal.
                import unittest.mock as mock
                with self.assertRaises(ValueError):
                    recover(state,'abc',root,identify,mock.Mock(side_effect=[{}, {'12':{}}]),lambda *args:None)
                self.assertEqual(list((state/'subtitles'/'retire').glob('*/pending.json')),[])
                journal=recover(state,'abc',root,identify,lambda:{},lambda *args:None)
                self.assertTrue(json.loads(journal.read_text())['retired_recovery'])
                self.assertEqual(video.read_bytes(),b'video')
                self.assertEqual(source.read_bytes(),EN)
                # The normal publication journal performs the only subtitle replacement.
                finish_language_pair(journal,root,lambda *_:None)
                self.assertEqual(video.with_suffix('.spa.srt').read_bytes(),ES)
                self.assertEqual(video.with_suffix('.eng.srt.backup').read_bytes(),EN)
                self.assertEqual(video.read_bytes(),b'video')
                self.assertEqual((nas/rel).read_bytes(),b'video')

    def test_automatic_retired_recovery_rejects_missing_or_changed_files(self):
        from moviehub_retired import exact_pair
        m=self.monitor()
        with tempfile.TemporaryDirectory() as d:
            base=Path(d);root=base/'HP';state=base/'state';nas=base/'NAS'
            video=root/'Movie'/'Film.mp4';video.parent.mkdir(parents=True);video.write_bytes(b'video')
            source=video.with_suffix('.srt');source.write_bytes(EN)
            items=m.media_manifest([video,source],root)
            (state/'history').mkdir(parents=True)
            with closing(sqlite3.connect(state/'history'/'history.sqlite3')) as hist,hist:
                hist.execute('create table records(id text,task_id text,infohash text,receipt text,payload text)')
                hist.execute('insert into records values(?,?,?,?,?)',('abc','12','a'*40,None,json.dumps({'subtitle_status':'error'})))
            with closing(sqlite3.connect(state/'synology.sqlite3')) as db,db:
                db.execute('create table media(id text,task_id text,payload text,subtitle_status text)')
                db.execute('insert into media values(?,?,?,?)',('abc','12',json.dumps(items),'error'))
            with patch.dict(sys.modules,{'moviehub_synology':m}),patch.object(m,'read_config',return_value=nas):
                with self.assertRaises(ValueError): exact_pair(state,'abc',root,identify)
                with patch.object(m,'result_for',return_value={'files_verified':2,'files_total':2}):
                    source.write_bytes(ES)
                    with self.assertRaises(ValueError): exact_pair(state,'abc',root,identify)
                    source.write_bytes(EN);video.unlink()
                    with self.assertRaises(ValueError): exact_pair(state,'abc',root,identify)
                self.assertEqual(source.read_bytes(),EN)

if __name__=='__main__': unittest.main()
