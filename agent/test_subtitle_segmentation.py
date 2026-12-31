"""Native ES segmentation is not itself evidence of corruption."""
import sys
import types
import unittest
from unittest.mock import patch
import moviehub_subsync as sync
from subtitle_integrity import Integrity, inspect
from subtitle_sync import stamp

def blocks(count, duration, text):
    return [(str(i+1),stamp(i*duration)+' --> '+stamp((i+1)*duration),text) for i in range(count)]

class NativeSegmentation(unittest.TestCase):
    def setUp(self):
        self.es=blocks(20,3,'Hola a todos')
        self.en=blocks(30,2,'Hello to everyone here today')
        result=inspect(self.es,self.en)
        self.assertEqual((result.status,result.severe),('different',0))

    def run_case(self, subtitle_status='spanish', mode='auto', structural=None):
        pair=dict(raw=b'es',subtitle_status=subtitle_status,manifest=[],video='video')
        def decode(raw):return self.es if raw==b'es' else self.en
        with patch.dict(sys.modules,{'subtitle_job':types.SimpleNamespace(decode_srt=decode)}), \
             patch.object(sync,'exact_pair',return_value=pair), \
             patch.object(sync,'verified_english',return_value=b'en'), \
             patch.object(sync,'inspect_integrity',side_effect=lambda *args:structural or inspect(*args)), \
             patch.object(sync,'regenerate') as regen, \
             patch.object(sync,'repair_safe') as safe, \
             patch.object(sync,'analyze') as analysis, \
             patch.object(sync,'replace_verified') as replace:
            result=sync.process('state','id',mode,None,None,None,None)
            for m in (regen,safe,analysis,replace):m.assert_not_called()
        return result

    def test_native_different_is_inconclusive_for_auto_and_explicit_repair(self):
        for mode in ('auto','repair'):
            status,detail=self.run_case(mode=mode)
            self.assertEqual(status,'inconclusive')
            self.assertIn('Español original conservado',detail)
            self.assertIn('audio no comprobada',detail)

    def test_generated_still_requires_review(self):
        self.assertEqual(self.run_case(subtitle_status='replaced')[0],'review')

    def test_native_probable_loss_still_requires_review(self):
        self.assertEqual(self.run_case(structural=Integrity('different','possible loss',20,30,severe=1))[0],'review')

    def test_native_suspect_and_corrupt_still_require_review(self):
        for status in ('suspect','corrupt'):
            self.assertEqual(self.run_case(structural=Integrity(status,'possible damage',20,30))[0],'review')

if __name__=='__main__':unittest.main()
