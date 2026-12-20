import tempfile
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
