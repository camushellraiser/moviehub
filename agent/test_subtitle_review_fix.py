import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from subtitle_review_fix import stage_fix
from subtitle_job import process, decode_srt

class ReviewFixTests(unittest.TestCase):
    def test_one_missing_cue_resumes_without_model(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); folder=root/('a'*64); folder.mkdir()
            source_dir=folder/'verified-english';source_dir.mkdir()
            video=root/'video.mp4';video.write_bytes(b'video')
            raw=('1\n00:00:00,000 --> 00:00:01,000\nHello!\n\n'
                '2\n00:00:01,000 --> 00:00:02,000\nDavid, who are you\n\n'
                '3\n00:00:02,000 --> 00:00:03,000\nif you do not come?\n').encode()
            digest=hashlib.sha256(raw).hexdigest()
            source=source_dir/(digest+'.eng.srt');source.write_bytes(raw)
            key=hashlib.sha256(str(source.resolve()).encode()).hexdigest()
            checkpoint=folder/(key+'.json')
            saved=dict(version=2,digest=digest,translated=['Hola!'],slots=['Hola!',None,'si no vienes?'])
            checkpoint.write_text(json.dumps(saved),encoding='utf-8')
            review_path=folder/'quality-review'/(key+'.json');review_path.parent.mkdir()
            original=decode_srt(raw)
            review=dict(digest=digest,source_name=source.name,checkpoint=key,total=3,accepted=2,
                cues=[dict(index=2,cue='2',timing=original[1][1],source=original[1][2],reasons=['extra_question'])])
            review_path.write_text(json.dumps(review),encoding='utf-8')
            with self.assertRaises(ValueError): stage_fix(root,digest,1,'Hola')
            review['cues'][0]['timing']='wrong'
            review_path.write_text(json.dumps(review),encoding='utf-8')
            with self.assertRaises(ValueError): stage_fix(root,digest,2,'David, ¿quién eres')
            review['cues'][0]['timing']=original[1][1]
            review_path.write_text(json.dumps(review),encoding='utf-8')
            fix=stage_fix(root,digest,2,'David, ¿quién eres')
            self.assertTrue(fix.is_file());self.assertEqual(json.loads(checkpoint.read_text()),saved)
            with patch('subtitle_job.translate',side_effect=AssertionError('No new translation needed')):
                target=folder/'staged'/'result.srt'
                process(video,source,folder,allowed_root=root,output_path=target,archive_digest=digest)
            generated=decode_srt(target.read_bytes())
            self.assertEqual([x[:2] for x in generated],[x[:2] for x in original])
            self.assertEqual([x[2] for x in generated],['Hola!','David, ¿quién eres','si no vienes?'])
            self.assertEqual(source.read_bytes(),raw)
