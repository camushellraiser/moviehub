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
            ['¡Hola!','¿Qué es eso?','Adiós.'],['¿Qué es eso?'],['¿Qué es eso?']]):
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
        with patch.object(subtitle_translate,'_translate_once',side_effect=[ValueError('bad batch'),['¡Hola!'],['¡Anna!']]):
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
if __name__=='__main__':unittest.main()
