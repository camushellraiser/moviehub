import tempfile
import hashlib
import json
import unittest
from pathlib import Path
from unittest.mock import patch
from subtitle_quality import reasons, known_annotation, QualityError, validate_pairs
import subtitle_translate
from subtitle_job import process,prepare_language_pair,finish_language_pair,decode_srt
from audit_subtitles import audit

def srt(text): return ('1\n00:00:01,000 --> 00:00:03,000\n'+text+'\n').encode()
def identify(blocks): return 'en' if blocks[0][2]=='Hello!' else 'es'

class Tests(unittest.TestCase):
    def setUp(self):
        patcher=patch.object(subtitle_translate,'fallback_candidates',return_value=None)
        self.fallback_mock=patcher.start()
        self.addCleanup(patcher.stop)

    def test_repetition(self):
        self.assertIn('repetition',reasons('Anna!','Anna, '*100))
        self.assertFalse(reasons('Go! Go! Go!','¡Vamos! ¡Vamos! ¡Vamos!'))
        self.assertIn('annotation_lost',reasons('[tense music]','¿Qué es eso?'))
        self.assertIn('generic_question',reasons('Anna?','¿Qué es eso?'))
        self.assertIn('duplicated_short_cue',reasons('Why?','¿Por qué? ¿Por qué?'))
        self.assertEqual(known_annotation('[dramatic music]'),'[música dramática]')
    def test_retry(self):
        with patch.object(subtitle_translate,'_translate_once',side_effect=[['Anna, '*100],['¡Anna!']]) as m:
            self.assertEqual(subtitle_translate.translate(['Anna!']),['¡Anna!'])
            self.assertTrue(m.call_args.kwargs['retry'])
        with patch.object(subtitle_translate,'_translate_once',return_value=['Anna, '*100]):
            with self.assertRaises(QualityError): subtitle_translate.translate(['Anna!'])
        with patch.object(subtitle_translate,'_translate_once') as m:
            self.assertEqual(subtitle_translate.translate(['[dramatic music]']),['[música dramática]'])
            m.assert_not_called()
    def test_publication_gate(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); v=p/'movie.mp4';v.write_bytes(b'video')
            e=p/'movie.srt';e.write_bytes(srt('Anna!'))
            with patch('subtitle_job.translate',return_value=['Anna, '*100]):
                with self.assertRaises(QualityError): process(v,e,p/'state')
            self.assertFalse(v.with_suffix('.es-MX.srt').exists())
            self.assertEqual(e.read_bytes(),srt('Anna!'))
            # Bad old checkpoint is detected and retried, never published.
            with patch('subtitle_job.translate',return_value=['¡Anna!']):
                process(v,e,p/'state')
            self.assertEqual(decode_srt(v.with_suffix('.es-MX.srt').read_bytes())[0][2],'¡Anna!')
    def test_questions_still_rejected(self):
        self.assertIn('extra_question',reasons('Anna!','¿Qué es eso?'))
        self.assertIn('generic_question',reasons('Anna!','¿Qué es eso?'))
        # Accepted first and third results survive a failed middle cue.
        with patch.object(subtitle_translate,'_translate_once',side_effect=[
            ['¿Qué es eso?'],['¿Qué es eso?'],['¿Qué es eso?']]):
            with self.assertRaises(subtitle_translate.BatchQualityError) as ctx:
                subtitle_translate.translate(['Hello!','Anna!','Goodbye.'])
        self.assertEqual(ctx.exception.results,['¡Hola!',None,'Adiós.'])
        self.assertIn('extra_question',ctx.exception.issues[1])

    def test_sparse_checkpoint_and_retry(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); v=root/'film.mp4'; v.write_bytes(b'video')
            e=root/'film.srt'; state=root/'state'
            # 30 cues allow a rejected middle cue in a batch and later batches.
            a=[(str(i+1),f'00:00:{i:02d},000 --> 00:00:{i+1:02d},000',
                'Anna!' if i==4 else 'Hello!') for i in range(30)]
            e.write_text('\n\n'.join('\n'.join(b) for b in a)+'\n',encoding='utf-8')
            original=e.read_bytes()
            # Old checkpoints stay usable.
            state.mkdir()
            ck=state/(hashlib.sha256(str(e.resolve()).encode()).hexdigest()+'.json')
            ck.write_text(json.dumps(dict(digest=hashlib.sha256(original).hexdigest(),translated=['¡Hola!']*3)),encoding='utf-8')
            reports=[]
            def partially(batch):
                result=['¡Hola!' if x=='Hello!' else None for x in batch]
                issues={i:['extra_question','generic_question'] for i,x in enumerate(batch) if x=='Anna!'}
                if issues: raise subtitle_translate.BatchQualityError(result,issues)
                return result
            with patch('subtitle_job.translate',side_effect=partially):
                with self.assertRaisesRegex(QualityError,'1 de 30'):
                    process(v,e,state,report=lambda *args: reports.append(args))
            saved=json.loads(ck.read_text(encoding='utf-8'))
            self.assertEqual(saved['version'],2)
            self.assertEqual(sum(x is not None for x in saved['slots']),29)
            self.assertIsNone(saved['slots'][4])
            self.assertEqual(saved['translated'],['¡Hola!']*4)
            self.assertEqual(reports[-1],('error',29,30))
            self.assertFalse(v.with_suffix('.es-MX.srt').exists())
            self.assertEqual(e.read_bytes(),original)
            review=next((state/'quality-review').glob('*.json'))
            report=json.loads(review.read_text(encoding='utf-8'))
            self.assertEqual(report['cues'],[dict(index=5,cue='5',timing=a[4][1],source='Anna!',reasons=['extra_question','generic_question'])])
            with patch('subtitle_job.translate',return_value=['¡Anna!']) as translator:
                process(v,e,state)
                translator.assert_called_once_with(['Anna!'])
            result=decode_srt(v.with_suffix('.es-MX.srt').read_bytes())
            validate_pairs(a,result)
            self.assertEqual(result[4][2],'¡Anna!')
            self.assertFalse(ck.exists())
            self.assertFalse(review.exists())

    def test_reviewed_correction_is_bound_to_source(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);state=root/'state';v=root/'film.mp4';v.write_bytes(b'video')
            e=root/'film.srt';e.write_bytes(srt('Anna!'))
            with patch('subtitle_job.translate',return_value=['¿Qué es eso?']):
                with self.assertRaises(QualityError):
                    process(v,e,state)
            review=next((state/'quality-review').glob('*.json'))
            report=json.loads(review.read_text(encoding='utf-8'))
            dest=state/'quality-corrections'/review.name;dest.parent.mkdir()
            data=dict(digest='wrong',cues=[dict(index=1,source='Anna!',translation='¡Anna!')])
            dest.write_text(json.dumps(data),encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'original source'):
                process(v,e,state)
            self.assertFalse(v.with_suffix('.es-MX.srt').exists())
            data['digest']=report['digest']
            dest.write_text(json.dumps(data),encoding='utf-8')
            with patch('subtitle_job.translate') as translator:
                process(v,e,state)
                translator.assert_not_called()
            self.assertEqual(decode_srt(v.with_suffix('.es-MX.srt').read_bytes())[0][2],'¡Anna!')
            self.assertEqual(e.read_bytes(),srt('Anna!'))

    def test_malformed_batch_isolated(self):
        with patch.object(subtitle_translate,'_translate_once',side_effect=[ValueError('bad batch'),['¡Anna!']]):
            self.assertEqual(subtitle_translate.translate(['Hello!','Anna!']),['¡Hola!','¡Anna!'])

    def test_network_failure_preserves_checkpoint(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);v=root/'film.mp4';v.write_bytes(b'video')
            e=root/'film.srt';state=root/'state'
            e.write_text('\n\n'.join(f'{i+1}\n00:00:{i:02d},000 --> 00:00:{i+1:02d},000\nHello!' for i in range(15))+'\n',encoding='utf-8')
            with patch('subtitle_job.translate',side_effect=[['¡Hola!']*12,RuntimeError('connection interrupted')]):
                with self.assertRaises(RuntimeError):
                    process(v,e,state)
            ck=next(state.glob('*.json'))
            saved=json.loads(ck.read_text(encoding='utf-8'))
            self.assertEqual(sum(x is not None for x in saved['slots']),12)
            with patch('subtitle_job.translate',return_value=['¡Hola!']*3) as translator:
                process(v,e,state)
                translator.assert_called_once_with(['Hello!']*3)

    def fixture(self,p):
        root=p/'media';folder=root/'Movie';folder.mkdir(parents=True)
        state=p/'state';state.mkdir()
        v=folder/'movie.mp4';v.write_bytes(b'video')
        e=folder/'movie.srt';e.write_bytes(srt('Hello!'))
        sp=folder/'Spanish.srt';sp.write_bytes(srt('¡Hola!'))
        return root,folder,state,v,e,sp
    def test_pair_native(self):
        with tempfile.TemporaryDirectory() as d:
            root,folder,state,v,e,sp=self.fixture(Path(d))
            j=prepare_language_pair(v,e,sp,folder,root,state,'1','a'*40,identify)
            self.assertEqual(e.read_bytes(),srt('Hello!'))
            calls=[]
            finish_language_pair(j,root,lambda *args:calls.append(args))
            self.assertTrue(calls)
            self.assertEqual(v.with_suffix('.spa.srt').read_bytes(),srt('¡Hola!'))
            self.assertEqual(v.with_suffix('.eng.srt').read_bytes(),srt('Hello!'))
            self.assertEqual(v.read_bytes(),b'video')
            self.assertFalse(e.exists());self.assertFalse(sp.exists())
            self.assertTrue(j.with_name('complete.json').is_file())
            self.assertEqual((j.parent/'original.srt').read_bytes(),srt('Hello!'))
            out=Path(d)/'report.csv'
            summary=audit(root,state,out)
            self.assertEqual(summary['flagged'],0)
            self.assertGreaterEqual(summary['paired'],1)
    def test_pair_generated_and_conflict(self):
        with tempfile.TemporaryDirectory() as d:
            root,folder,state,v,e,sp=self.fixture(Path(d))
            staged=state/'generated.srt';staged.write_bytes(sp.read_bytes());sp.unlink()
            v.with_suffix('.spa.srt').write_bytes(srt('Diferente'))
            with self.assertRaises(ValueError):
                prepare_language_pair(v,e,staged,folder,root,state,'1','a'*40,identify,True)
            self.assertEqual(e.read_bytes(),srt('Hello!'))
            v.with_suffix('.spa.srt').unlink()
            j=prepare_language_pair(v,e,staged,folder,root,state,'1','a'*40,identify,True)
            with self.assertRaises(RuntimeError): finish_language_pair(j,root,lambda *args: (_ for _ in ()).throw(RuntimeError('offline')))
            self.assertTrue(e.exists())
            self.assertFalse(v.with_suffix('.eng.srt').exists())
            finish_language_pair(j,root,lambda *args:None)
            self.assertEqual(v.with_suffix('.eng.srt').read_bytes(),srt('Hello!'))
            self.assertEqual(v.with_suffix('.spa.srt').read_bytes(),srt('¡Hola!'))
    def test_audit_bad_pair(self):
        with tempfile.TemporaryDirectory() as d:
            root,folder,state,v,e,sp=self.fixture(Path(d))
            e.rename(v.with_suffix('.eng.srt'));sp.unlink()
            v.with_suffix('.spa.srt').write_bytes(srt('Hola, '*100))
            out=Path(d)/'report.csv'
            summary=audit(root,state,out)
            self.assertEqual(summary['flagged'],1)
            self.assertIn('repetition',out.read_text(encoding='utf-8-sig'))

    def test_short_cue_autonomous_recovery(self):
        phrases=[
            'Mm-hm.','Whoa!','Oh.','Mm-hm.',
            'Yeah.\n- Okay. All right.','- Hey. Hey.\n- Whoa. Whoa. Hey. Come on.',
            'Hello.','What happened?','Thanks.','Thank you.','Okay. Okay.',
            'Okay. All right.','Hoho!','Whoa!','What are you talking about?',
            "I don't know.",'Mm-hm.','What are you talking about?','Ryan.','Ryan.',
            'Get in, get in.','Emma...',"Okay. It's okay. Okay.",'Oh.',
            'Come on! Come on!','Help!','Thank you.','Ricky.','Ricky.'
        ]
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); video=root/'film.mp4'; video.write_bytes(b'video')
            source=root/'English.eng.srt'; state=root/'state'; state.mkdir()
            # Spread unresolved slots across the file, retaining 1626 accepted cues.
            pending={i*55+20:text for i,text in enumerate(phrases)}
            a=[]
            for i in range(1655):
                second=i%60; minute=i//60
                a.append((str(i+1),f'00:{minute:02d}:{second:02d},000 --> 00:{minute:02d}:{second:02d},900',
                          pending.get(i,'Hello!')))
            source.write_text('\n\n'.join('\n'.join(x) for x in a)+'\n',encoding='utf-8')
            original=source.read_bytes()
            ck=state/(hashlib.sha256(str(source.resolve()).encode()).hexdigest()+'.json')
            slots=[None if i in pending else '¡Hola!' for i in range(len(a))]
            ck.write_text(json.dumps(dict(version=2,digest=hashlib.sha256(original).hexdigest(),
                translated=slots[:20],slots=slots,review={})),encoding='utf-8')
            reports=[]
            with patch.object(subtitle_translate,'_translate_once',side_effect=AssertionError('model must not be needed')):
                process(video,source,state,report=lambda *args:reports.append(args))
            result=decode_srt(video.with_suffix('.es-MX.srt').read_bytes())
            self.assertEqual(len(result),1655)
            self.assertEqual(reports[-1],('ready',1655,1655))
            validate_pairs(a,result)
            self.assertEqual(source.read_bytes(),original)
            self.assertEqual(video.read_bytes(),b'video')
            self.assertTrue(all(result[i][2]=='¡Hola!' for i in range(len(a)) if i not in pending))
            self.assertFalse(ck.exists())
            for i in pending:
                self.assertEqual(result[i][2],subtitle_translate.deterministic_cue(a[i][2]))

    def test_segmented_fallback_preserves_speakers(self):
        source='- Turn left.\n- Not now.'
        with patch.object(subtitle_translate,'_translate_once',return_value=['Gira a la izquierda.','Ahora no.']) as model:
            self.assertEqual(subtitle_translate.translate([source]),['- Gira a la izquierda.\n- Ahora no.'])
            model.assert_called_once_with(['Turn left.','Not now.'])
        self.assertFalse(reasons('Get in, get in.','Entra, entra.'))
        self.assertIn('duplicated_short_cue',reasons('Thank you.','Gracias. Gracias.'))
        self.assertIsNone(subtitle_translate.deterministic_cue('Run.'))
        self.assertIsNone(subtitle_translate.deterministic_cue('May.'))

    def test_still_invalid_reports_candidate(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); v=root/'film.mp4'; v.write_bytes(b'video')
            e=root/'film.srt'; original=srt('Anna!'); e.write_bytes(original)
            with patch.object(subtitle_translate,'_translate_once',return_value=['¿Qué es eso?']):
                with self.assertRaises(QualityError): process(v,e,root/'state')
            report=json.loads(next((root/'state'/'quality-review').glob('*.json')).read_text(encoding='utf-8'))
            self.assertEqual(report['cues'][0]['rejected_candidate'],'¿Qué es eso?')
            self.assertFalse(v.with_suffix('.es-MX.srt').exists())

    def test_quality_worker_autoretry_backoff(self):
        import importlib.util, sys, types
        # Isolate worker scheduling from the local BitComet service and network.
        bitcomet=types.ModuleType('bitcomet_details')
        for key in ('ROOT','completed_details','completed_files','retire_only'):
            setattr(bitcomet,key,None)
        requests=types.ModuleType('requests')
        for name in ('ConnectionError','Timeout','HTTPError'):
            setattr(requests,name,type(name,(Exception,),{}))
        spec=importlib.util.spec_from_file_location('test_isolated_worker',Path(__file__).with_name('subtitle_worker.py'))
        module=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,{'bitcomet_details':bitcomet,'requests':requests}):
            spec.loader.exec_module(module)
        worker=module.SubtitleWorker('dummy')
        worker.report('1','error',29,30)
        try:
            with patch.object(worker,'run',side_effect=QualityError('unresolved')),patch.object(module.logging,'warning'),patch.object(module.logging,'exception'):
                for delay in (60,120,900,3600,14400,21600,21600):
                    worker.seen.add('1')
                    with patch.object(module.time,'monotonic',return_value=100):
                        worker.safe_run('1')
                    self.assertNotIn('1',worker.seen)
                    self.assertEqual(worker.progress['1']['subtitle_status'],'queued_retry')
                    self.assertEqual(worker.retry_at['1'],100+delay)
                self.assertEqual(worker.quality_retries['1'],len(module.QUALITY_RETRY_DELAYS))
                self.assertEqual(worker.progress['1']['subtitle_done'],29)
                # A still-unresolved film cannot block a second film.
                with patch.object(module.time,'monotonic',return_value=100),patch.object(worker.pool,'submit') as submit:
                    worker.tick([{'task_id':'1','progress':100},{'task_id':'2','progress':100}])
                    submit.assert_called_once_with(worker.safe_run,'2')
        finally:
            worker.pool.shutdown()


    def test_independent_fallback_recovers_rejected_only(self):
        sources=['Hello!','The train is late.','Do you remember me?','Thank you.']
        self.fallback_mock.return_value=[
            ['¿Qué es eso?', 'El tren se retrasó.'],
            ['¿Te acuerdas de mí? ¿Te acuerdas de mí?', '¿Te acuerdas de mí?']
        ]
        with patch.object(subtitle_translate,'_translate_once',side_effect=[
            ['¿Qué es eso?','¿Qué es eso?'],
            ['¿Qué es eso?'],['¿Qué es eso?'],
            ['¿Qué es eso?'],['¿Qué es eso?']
        ]):
            result=subtitle_translate.translate(sources)
        self.assertEqual(result,['¡Hola!','El tren se retrasó.','¿Te acuerdas de mí?','Gracias.'])
        self.fallback_mock.assert_called_once_with(sources[1:3])

    def test_fallback_never_bypasses_quality_gate(self):
        self.fallback_mock.return_value=[['¿Qué es eso?','palabra '*100]]
        with patch.object(subtitle_translate,'_translate_once',return_value=['¿Qué es eso?']):
            with self.assertRaises(subtitle_translate.BatchQualityError) as ctx:
                subtitle_translate.translate(['A quiet word.'])
        self.assertEqual(ctx.exception.results,[None])

    def test_fallback_client_uninstalled_or_bad_reply(self):
        import subtitle_fallback
        import subprocess
        with patch.object(subtitle_fallback,'installed',return_value=False),patch.object(subprocess,'run') as runner:
            self.assertIsNone(subtitle_fallback.candidates(['Hi.']))
            runner.assert_not_called()
        with patch.object(subtitle_fallback,'installed',return_value=True),patch.object(subprocess,'run',return_value=subprocess.CompletedProcess([],0,stdout='oops')):
            self.assertIsNone(subtitle_fallback.candidates(['Hi.']))

    def test_fallback_resumes_sparse_checkpoint(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); video=root/'film.mp4'; video.write_bytes(b'video')
            source=root/'English.eng.srt'; state=root/'state'; state.mkdir()
            a=[(str(i+1),f'00:00:{i:02d},000 --> 00:00:{i:02d},900',
                'The train is late.' if i==4 else 'Hello!') for i in range(10)]
            source.write_text('\n\n'.join('\n'.join(x) for x in a)+'\n',encoding='utf-8')
            original=source.read_bytes()
            ck=state/(hashlib.sha256(str(source.resolve()).encode()).hexdigest()+'.json')
            slots=['¡Hola!']*10; slots[4]=None
            ck.write_text(json.dumps(dict(version=2,digest=hashlib.sha256(original).hexdigest(),translated=slots[:4],slots=slots,review={})),encoding='utf-8')
            self.fallback_mock.return_value=[['El tren viene tarde.']]
            with patch.object(subtitle_translate,'_translate_once',return_value=['¿Qué es eso?']):
                process(video,source,state)
            result=decode_srt(video.with_suffix('.es-MX.srt').read_bytes())
            self.assertEqual(result[4][2],'El tren viene tarde.')
            self.assertEqual(source.read_bytes(),original)
            self.assertEqual(video.read_bytes(),b'video')
            self.assertFalse(ck.exists())
            self.fallback_mock.assert_called_once_with(['The train is late.'])


    def test_primary_outage_fails_over_without_repeated_primary_calls(self):
        self.fallback_mock.return_value=[['El tren se retrasó.']]
        with patch.object(subtitle_translate,'_translate_once',side_effect=subtitle_translate.PrimaryUnavailable(RuntimeError('offline'))) as primary:
            self.assertEqual(subtitle_translate.translate(['The train is late.']),['El tren se retrasó.'])
        primary.assert_called_once()

    def test_primary_outage_retains_partial_backup_progress(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); v=root/'movie.mp4';v.write_bytes(b'video')
            e=root/'movie.srt'
            e.write_text('1\n00:00:01,000 --> 00:00:02,000\nThe train is late.\n\n2\n00:00:03,000 --> 00:00:04,000\nThe door is open.\n',encoding='utf-8')
            self.fallback_mock.return_value=[['El tren se retrasó.'],['¿Qué es eso?']]
            with patch.object(subtitle_translate,'_translate_once',side_effect=subtitle_translate.PrimaryUnavailable(RuntimeError('offline'))):
                with self.assertRaisesRegex(RuntimeError,'offline'):
                    process(v,e,root/'state')
            ck=next((root/'state').glob('*.json'))
            saved=json.loads(ck.read_text(encoding='utf-8'))
            self.assertEqual(saved['slots'],['El tren se retrasó.',None])
            self.assertFalse(v.with_suffix('.es-MX.srt').exists())


    def test_safetensors_verified_and_legacy_weights_not_used(self):
        import subtitle_fallback
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d); py=folder/'python.exe'; py.touch()
            with patch.object(subtitle_fallback,'MODEL',folder),patch.object(subtitle_fallback,'PYTHON',py):
                for name in subtitle_fallback.MODEL_FILES:
                    if name!='model.safetensors': (folder/name).touch()
                (folder/'pytorch_model.bin').write_bytes(b'legacy')
                self.assertFalse(subtitle_fallback.installed())
                safe=folder/'model.safetensors'
                safe.write_bytes(b'valid-test-weights')
                self.assertTrue(subtitle_fallback.installed())
                with patch.object(subtitle_fallback,'WEIGHTS_SHA256',hashlib.sha256(safe.read_bytes()).hexdigest()):
                    subtitle_fallback.verify_weights()
                    safe.write_bytes(b'corrupted')
                    with self.assertRaisesRegex(RuntimeError,'checksum mismatch'):
                        subtitle_fallback.verify_weights()


    def test_equivalent_short_repetitions_are_preserved(self):
        from subtitle_quality import known_equivalent_sequence
        examples={
            'Hi, hello, hi.':'Hola, hola, hola.',
            'Hello, hi.':'Hola, hola.',
            'Yes, yeah, yep!':'¡Sí, sí, sí!',
            'Thanks, thank you.':'Gracias, gracias.',
            'Okay, alright, ok.':'Está bien, está bien, está bien.',
            '- Hi, hello?':'- ¿Hola, hola?',
            'No, nope.':'No, no.',
            'Bye, goodbye.':'Adiós, adiós.',
        }
        for en,es in examples.items():
            self.assertEqual(known_equivalent_sequence(en),es)
            self.assertFalse(reasons(en,es),(en,es,reasons(en,es)))
        with patch.object(subtitle_translate,'_translate_once',side_effect=AssertionError('deterministic cue should not need model')):
            self.assertEqual(subtitle_translate.translate(list(examples)),list(examples.values()))
        self.fallback_mock.assert_not_called()
        self.assertIn('missing_short_equivalent',reasons('Hi, hello, hi.','Hola, hola.'))
        self.assertIn('duplicated_short_cue',reasons('Hi, hello, hi.','Hola, hola, hola, hola.'))
        self.assertIn('duplicated_short_cue',reasons('Hi.','Hola, hola.'))
        self.assertIn('duplicated_short_cue',reasons('Hi, hello, hi.','¿Qué es eso? ¿Qué es eso?'))
        self.assertIsNone(known_equivalent_sequence('Hi, goodbye.'))
        self.assertIsNone(known_equivalent_sequence('[Hi, hello]'))
        self.assertIsNone(known_equivalent_sequence('Hi, hello, John.'))

    def test_last_greeting_resumes_without_touching_other_cues(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); v=root/'film.mp4'; v.write_bytes(b'video')
            source=root/'English.srt'; state=root/'state'; state.mkdir()
            # A realistic sparse final checkpoint, the rest previously accepted.
            lines=[(str(i+1),f'00:{i//60:02d}:{i%60:02d},000 --> 00:{i//60:02d}:{i%60:02d},900',
                'Hi, hello, hi.' if i==257 else 'Hello!') for i in range(1360)]
            source.write_text('\n\n'.join('\n'.join(x) for x in lines)+'\n',encoding='utf-8')
            original=source.read_bytes()
            ck=state/(hashlib.sha256(str(source.resolve()).encode()).hexdigest()+'.json')
            slots=['¡Hola!']*1360; slots[257]=None
            ck.write_text(json.dumps(dict(version=2,digest=hashlib.sha256(original).hexdigest(),translated=slots[:257],slots=slots,review={})),encoding='utf-8')
            with patch.object(subtitle_translate,'_translate_once',side_effect=AssertionError('No remote model needed')):
                process(v,source,state)
            result=decode_srt(v.with_suffix('.es-MX.srt').read_bytes())
            self.assertEqual(len(result),1360)
            self.assertEqual(result[257][2],'Hola, hola, hola.')
            self.assertTrue(all(x[2]=='¡Hola!' for i,x in enumerate(result) if i!=257))
            self.assertEqual(source.read_bytes(),original)
            self.assertFalse(ck.exists())

    def test_prefixed_implicit_questions_without_inventing_questions(self):
        from subtitle_quality import implicit_prefixed_question
        valid=[
            ("So what's this secret", "Entonces, ¿cuál es este secreto?"),
            ("So what’s this secret", "Entonces, ¿cuál es este secreto?"),
            ("Well, what happened", "Bueno, ¿qué pasó?"),
            ("Hey, where are you", "Oye, ¿dónde estás?"),
            ("Okay, why did you", "Bien, ¿por qué lo hiciste?"),
            ("But what about me", "Pero ¿y yo?"),
            ("And who are you", "¿Y quién eres?"),
            ("Well, can you help", "Bueno, ¿puedes ayudar?"),
            ("So why not", "Entonces, ¿por qué no?"),
            ("I mean, what happened", "Digo, ¿qué pasó?"),
            ("So, are you ready", "Entonces, ¿estás listo?"),
            ("David, who are you", "David, ¿quién eres?"),
            ("Mary Jane, where are we", "Mary Jane, ¿dónde estamos?"),
        ]
        for source,target in valid:
            with self.subTest(source=source):
                self.assertTrue(implicit_prefixed_question(source))
                self.assertNotIn('extra_question',reasons(source,target))
                self.assertIn('extra_question',reasons(source,target+' ¿Y tú?'))
        invalid=[
            'So I know what','So what I mean','Well do it now',
            'So what happened was','So what’s done is',
            'Well, I am ready','Hey, Anna!', 'So this is secret',
            '[so what happened]','Well what happened.',
            'David, who you are','Mary, I am here','Mary, what happened was',
            'Mary, do it','Mary, Anna','Mary, where we are',
            'Mary, who are you.',
        ]
        for source in invalid:
            with self.subTest(source=source):
                self.assertFalse(implicit_prefixed_question(source))
                self.assertIn('extra_question',reasons(source,'¿Qué es eso?'))
        self.assertIn('generic_question',reasons('So are you ready','¿Qué es eso?'))
        self.assertIn('invented_question',reasons('[tense music]','¿Música?'))
        with patch.object(subtitle_translate,'_translate_once',return_value=[valid[0][1]]):
            self.assertEqual(subtitle_translate.translate([valid[0][0]]),[valid[0][1]])

    def test_recover_last_question_from_exact_review_without_model(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); video=root/'film.mp4';video.write_bytes(b'video')
            source=root/'English.srt';state=root/'state';state.mkdir()
            phrase="David, who are you";candidate="David, ¿quién eres?"
            lines=[(str(i+1),f'00:{i//60:02d}:{i%60:02d},000 --> 00:{i//60:02d}:{i%60:02d},900',
                    phrase if i==1619 else 'Hello!') for i in range(2207)]
            source.write_text('\n\n'.join('\n'.join(x) for x in lines)+'\n',encoding='utf-8')
            raw=source.read_bytes();digest=hashlib.sha256(raw).hexdigest()
            key=hashlib.sha256(str(source.resolve()).encode()).hexdigest()
            ck=state/(key+'.json');slots=['¡Hola!']*2207;slots[1619]=None
            ck.write_text(json.dumps(dict(version=2,digest=digest,translated=slots[:1619],slots=slots,review={})),encoding='utf-8')
            review=state/'quality-review'/(key+'.json');review.parent.mkdir()
            report=dict(digest=digest,checkpoint=key,source_name=source.name,total=2207,accepted=2206,
                cues=[dict(index=1620,cue=lines[1619][0],timing=lines[1619][1],source=phrase,
                           reasons=['extra_question'],rejected_candidate=candidate)])
            review.write_text(json.dumps(report),encoding='utf-8')
            with patch('subtitle_job.translate',side_effect=AssertionError('No model needed')):
                process(video,source,state)
            output=decode_srt(video.with_suffix('.es-MX.srt').read_bytes())
            self.assertEqual(len(output),2207)
            self.assertEqual(output[1619][2],candidate)
            self.assertTrue(all(x[2]=='¡Hola!' for i,x in enumerate(output) if i!=1619))
            self.assertEqual(source.read_bytes(),raw)
            self.assertFalse(review.exists());self.assertFalse(ck.exists())

    def test_recovery_ignores_mismatched_or_multiply_flagged_report(self):
        for tamper in ('digest','timing','reason','candidate','source'):
            with self.subTest(tamper=tamper),tempfile.TemporaryDirectory() as d:
                root=Path(d);video=root/'film.mp4';video.write_bytes(b'video')
                source=root/'English.srt';state=root/'state';state.mkdir()
                phrase="So what's this secret";candidate="Entonces, ¿cuál es este secreto?"
                raw=srt(phrase);source.write_bytes(raw);digest=hashlib.sha256(raw).hexdigest()
                key=hashlib.sha256(str(source.resolve()).encode()).hexdigest()
                (state/(key+'.json')).write_text(json.dumps(dict(version=2,digest=digest,translated=[],slots=[None],review={})),encoding='utf-8')
                review=state/'quality-review'/(key+'.json');review.parent.mkdir()
                original=decode_srt(raw)[0]
                fix=dict(index=1,cue=original[0],timing=original[1],source=phrase,
                         reasons=['extra_question'],rejected_candidate=candidate)
                report=dict(digest=digest,checkpoint=key,source_name=source.name,total=1,accepted=0,cues=[fix])
                if tamper=='digest': report['digest']='wrong'
                if tamper=='timing': fix['timing']='wrong'
                if tamper=='reason': fix['reasons']=['extra_question','repetition']
                if tamper=='candidate': fix['rejected_candidate']=candidate+' ¿Y tú?'
                if tamper=='source': fix['source']='wrong'
                review.write_text(json.dumps(report),encoding='utf-8')
                with patch('subtitle_job.translate',return_value=[candidate]) as translator:
                    process(video,source,state)
                    translator.assert_called_once_with([phrase])


    def test_worker_recovers_checkpoint_after_language_detection_failure(self):
        import importlib.util,sys,types
        from unittest.mock import MagicMock
        bitcomet=types.ModuleType('bitcomet_details')
        for key in ('ROOT','completed_details','completed_files','retire_only'):
            setattr(bitcomet,key,None)
        requests=types.ModuleType('requests');requests.Session=MagicMock()
        for name in ('ConnectionError','Timeout','HTTPError'):
            setattr(requests,name,type(name,(Exception,),{}))
        spec=importlib.util.spec_from_file_location('test_resume_worker',Path(__file__).with_name('subtitle_worker.py'))
        module=importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules,{'bitcomet_details':bitcomet,'requests':requests}):
            spec.loader.exec_module(module)
        # Exercise both an old marker already lost by the previous worker and
        # a new marker whose source is cryptographically bound.
        for mode in ('lost_marker','legacy_marker','bound_marker','omitted_from_listing','changed_source','different_torrent','conflicting_language'):
            with self.subTest(mode=mode),tempfile.TemporaryDirectory() as d:
                root=Path(d)/'movies';folder=root/'movie';folder.mkdir(parents=True)
                video=folder/'film.mp4';video.write_bytes(b'video')
                source=folder/'Subs'/'English.srt';source.parent.mkdir()
                state=Path(d)/'state';state.mkdir()
                phrase="So what's this secret";candidate="Entonces, ¿cuál es este secreto?"
                original=[('1','00:00:01,000 --> 00:00:02,000','Hello!'),
                          ('2','00:00:02,000 --> 00:00:03,000',phrase),
                          ('3','00:00:03,000 --> 00:00:04,000','Goodbye.')]
                source.write_text('\n\n'.join('\n'.join(b) for b in original)+'\n',encoding='utf-8')
                raw=source.read_bytes();digest=hashlib.sha256(raw).hexdigest()
                key=hashlib.sha256(str(source.resolve()).encode()).hexdigest()
                ck=state/(key+'.json');slots=['¡Hola!',None,'Adiós.']
                ck.write_text(json.dumps(dict(version=2,digest=digest,translated=slots[:1],slots=slots,review={})),encoding='utf-8')
                report=state/'quality-review'/(key+'.json');report.parent.mkdir()
                report.write_text(json.dumps(dict(digest=digest,checkpoint=key,source_name=source.name,total=3,accepted=2,
                    cues=[dict(index=2,cue=original[1][0],timing=original[1][1],source=phrase,
                               reasons=['extra_question'],rejected_candidate=candidate)])),encoding='utf-8')
                worker=module.SubtitleWorker('dummy');worker.state=state
                self.addCleanup(worker.pool.shutdown)
                if mode!='lost_marker':
                    worker.mark_resume('1','a'*40,source if mode!='legacy_marker' else None)
                if mode=='changed_source': source.write_bytes(raw.replace(b'Hello!',b'Changed'))
                fingerprint='b'*40 if mode=='different_torrent' else 'a'*40
                listed=[video] if mode=='omitted_from_listing' else [video,source]
                def identify(blocks):
                    if blocks[0][2]=='¡Hola!': return 'es'
                    return 'fr' if mode=='conflicting_language' else None
                with patch.object(module,'ROOT',root),patch.object(module,'completed_details',return_value={'folder':folder,'infohash':fingerprint}),patch.object(module,'completed_files',return_value=listed),patch.object(module,'retire_only') as retire,patch.object(module,'subtitle_language',side_effect=identify) as detector,patch('subtitle_job.translate',side_effect=AssertionError('No retranslation required')):
                    worker.seen.add('1');worker.run('1')
                    if mode in ('lost_marker','legacy_marker'):
                        self.assertEqual(worker.progress['1'],{'subtitle_status':'queued_retry','subtitle_done':2,'subtitle_total':3})
                        self.assertTrue(ck.exists());self.assertTrue(source.exists());retire.assert_not_called()
                        self.assertNotIn('1',worker.seen)
                        detector.side_effect=lambda blocks:'es' if blocks[0][2]=='¡Hola!' else 'en'
                        worker.run('1')
                    elif mode in ('changed_source','different_torrent','conflicting_language'):
                        self.assertEqual(worker.progress['1']['subtitle_status'],'queued_retry')
                        self.assertTrue(source.exists());self.assertTrue(ck.exists());retire.assert_not_called()
                        self.assertFalse(video.with_suffix('.spa.srt').exists())
                        continue
                    self.assertEqual(worker.progress['1'],{'subtitle_status':'replaced','subtitle_done':3,'subtitle_total':3})
                    self.assertEqual(decode_srt(video.with_suffix('.spa.srt').read_bytes())[1][2],candidate)
                    self.assertEqual(video.with_suffix('.eng.srt.backup').read_bytes(),raw)
                    self.assertFalse(ck.exists());self.assertFalse(report.exists());self.assertFalse(worker.resume_marker('1').exists())
                    retire.assert_called_once()


    def test_conversational_grammar_general(self):
        from subtitle_quality import known_conversational_dialogue
        cases={
            'Yeah, yeah, yeah. Um...':'Sí, sí, sí. Eh...',
            '- Wha--?\n- Um...':'- ¿Qué...?\n- Eh...',
            'Wha--?':'¿Qué...?',
            'Who--?':'¿Quién...?',
            'Wher--?':'¿Dónde...?',
            'No, nope, no. Uh…':'No, no, no. Eh...',
            'Oh, hi!':'¡Ah, hola!',
            'Thanks, bye.':'Gracias, adiós.',
            '- Hmm...\n- Okay.':'- Mmm...\n- Está bien.',
        }
        for src,target in cases.items():
            with self.subTest(source=src):
                self.assertEqual(known_conversational_dialogue(src),target)
                self.assertFalse(reasons(src,target))
        with patch.object(subtitle_translate,'_translate_once',side_effect=AssertionError('Fully known dialogue needs no model')):
            self.assertEqual(subtitle_translate.translate(list(cases)),list(cases.values()))
        self.assertIsNone(known_conversational_dialogue('Yeah, I have no idea.'))
        self.assertIsNone(known_conversational_dialogue('Whe--?')) # ambiguous fragment
        self.assertIn('speaker_turn_lost',reasons('- Wha--?\n- Um...','¿Qué...?'))
        self.assertIn('speaker_turn_lost',reasons("- I can't find socks!\n- Coming!",'- No encuentro calcetines.'))
        self.assertIn('speaker_turn_lost',reasons("It's late.\n- I'm going home.",'Es tarde.'))
        self.assertIn('generic_question',reasons('Wha--?','¿Qué es eso?'))
        self.assertIn('repetition',reasons('Yeah, yeah, yeah. Um...','Sí, '*100))
        self.assertIn('duplicated_short_cue',reasons('Yeah, yeah, yeah. Um...','Sí, sí, sí, sí.'))
        self.assertFalse(reasons('Yeah, yeah, yeah. Um...','Sí, sí, sí.'))
        self.assertIn('generic_question',reasons('Anna!','¿Qué es eso?'))
        self.assertFalse(reasons('- Turn left.\n- Not now.','- Gira a la izquierda.\n- Ahora no.'))
        self.assertFalse(reasons('Turn left.\n- Not now.','Gira a la izquierda.\n- Ahora no.'))

    def test_speaker_pretranslation_uses_independent_fallback(self):
        source='- Close the window.\n- The light is on.'
        def primary(batch,retry=False):
            return ['mal '*100 if line=='The light is on.' else 'Cierra la ventana.' for line in batch]
        self.fallback_mock.return_value=[['La luz está encendida.']]
        with patch.object(subtitle_translate,'_translate_once',side_effect=primary) as model:
            output=subtitle_translate.translate([source])
        self.assertEqual(output,['- Cierra la ventana.\n- La luz está encendida.'])
        self.fallback_mock.assert_called_once_with(['The light is on.'])
        self.assertTrue(all(source not in c.args[0] for c in model.call_args_list))

    def test_general_segment_and_variant_after_both_direct_engines(self):
        source='Open the door. Please leave now.'
        parts=['Open the door.','Please leave now.']
        def primary(batch,retry=False):
            return ['mal '*100 if x in (source,parts[1]) else 'Abre la puerta.' for x in batch]
        def secondary(batch):
            return [['mal '*100] if x==source else ['Por favor, vete ahora.'] for x in batch]
        self.fallback_mock.side_effect=secondary
        with patch.object(subtitle_translate,'_translate_once',side_effect=primary):
            self.assertEqual(subtitle_translate.translate([source]),['Abre la puerta. Por favor, vete ahora.'])
        self.assertEqual([c.args[0] for c in self.fallback_mock.call_args_list],[[source],[parts[1]]])
        source="I don’t remember."
        with patch.object(subtitle_translate,'_translate_once',side_effect=lambda batch,retry=False:['No lo recuerdo.' if x=="I don't remember." else 'mal '*100 for x in batch]):
            self.fallback_mock.side_effect=None;self.fallback_mock.return_value=None
            self.assertEqual(subtitle_translate.translate([source]),['No lo recuerdo.'])

    def test_two_current_dialogues_resume_without_full_retranslation(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);v=root/'film.mp4';v.write_bytes(b'video')
            source=root/'English.srt';state=root/'state';state.mkdir()
            pending={280:('Yeah, yeah, yeah. Um...','Sí, sí, sí. Eh...'),
                     1304:('- Wha--?\n- Um...','- ¿Qué...?\n- Eh...')}
            original=[(str(i+1),f'00:{i//60:02d}:{i%60:02d},000 --> 00:{i//60:02d}:{i%60:02d},900',
                       pending.get(i,('Hello!','¡Hola!'))[0]) for i in range(1615)]
            source.write_text('\n\n'.join('\n'.join(x) for x in original)+'\n',encoding='utf-8')
            raw=source.read_bytes()
            key=hashlib.sha256(str(source.resolve()).encode()).hexdigest()
            ck=state/(key+'.json')
            slots=[None if i in pending else '¡Hola!' for i in range(1615)]
            ck.write_text(json.dumps(dict(version=2,digest=hashlib.sha256(raw).hexdigest(),translated=slots[:280],slots=slots,review={})),encoding='utf-8')
            with patch.object(subtitle_translate,'_translate_once',side_effect=AssertionError('No whole-film retranslation')):
                process(v,source,state)
            translated=decode_srt(v.with_suffix('.es-MX.srt').read_bytes())
            validate_pairs(original,translated)
            self.assertEqual(len(translated),1615)
            self.assertTrue(all(row[2]==pending.get(i,('Hello!','¡Hola!'))[1] for i,row in enumerate(translated)))
            self.assertEqual(source.read_bytes(),raw)
            self.assertFalse(ck.exists())

if __name__=='__main__':unittest.main()
