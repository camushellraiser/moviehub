import tempfile
import unittest
from pathlib import Path
import numpy as np
from subtitle_sync import assess,mask,retime,cues,stamp,replace_verified

def content(intervals):
    return ''.join(f'{i+1}\r\n{stamp(a)} --> {stamp(b)}\r\nDiálogo {i+1}\r\n\r\n' for i,(a,b) in enumerate(intervals)).encode()

class SubtitleTimingTests(unittest.TestCase):
    def setUp(self):
        rng=np.random.default_rng(314); a=85;self.intervals=[]
        while a<1800:
            b=a+rng.uniform(.8,4);self.intervals.append((a,b));a=b+rng.uniform(1,11)
    def test_aligned(self):
        self.assertEqual(assess(mask(self.intervals,19000),self.intervals).status,'aligned')
    def test_fixed_shift(self):
        activity=mask([(a+4,b+4) for a,b in self.intervals],19000)
        res=assess(activity,self.intervals)
        self.assertEqual(res.status,'shift');self.assertAlmostEqual(res.offset,4,places=1)
        raw=content(self.intervals);new=retime(raw,res.offset,res.slope,1900)
        self.assertEqual(assess(activity,cues(new)).status,'aligned')
        self.assertEqual(raw.count(b'Di\xc3\xa1logo'),new.count(b'Di\xc3\xa1logo'))
        self.assertEqual(raw.count(b'\r\n'),new.count(b'\r\n'))
    def test_drift(self):
        activity=mask([(a*1.004+2,b*1.004+2) for a,b in self.intervals],19000)
        result=assess(activity,self.intervals)
        self.assertEqual(result.status,'shift');self.assertAlmostEqual(result.slope,.004,delta=.001)
    def test_irregular(self):
        activity=mask([(a+(4 if a<850 else -8),b+(4 if a<850 else -8)) for a,b in self.intervals],19000)
        self.assertEqual(assess(activity,self.intervals).status,'review')
    def test_silence(self):
        self.assertEqual(assess(np.zeros(19000),self.intervals).status,'inconclusive')
    def test_backup_and_concurrent_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'film.spa.srt';raw=content(self.intervals);p.write_bytes(raw)
            new=retime(raw,1,0,1900)
            backup=replace_verified(p,raw,new,Path(tmp)/'backup')
            self.assertEqual(backup.read_bytes(),raw);self.assertEqual(p.read_bytes(),new)
            with self.assertRaises(ValueError): replace_verified(p,raw,new,Path(tmp)/'backup')
    def test_no_unsafe_retime(self):
        with self.assertRaises(ValueError): retime(content(self.intervals),-100,0,1900)
        with self.assertRaises(ValueError): cues(b'1\n00:00:01,000 --> bad\nHola')
if __name__=='__main__':unittest.main()
