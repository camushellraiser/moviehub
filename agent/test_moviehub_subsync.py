import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from moviehub_subsync import process,receipt_digest,digest
from subtitle_sync import Assessment

class TimingIntegration(unittest.TestCase):
    def test_correction_preserves_provenance_and_updates_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);state=root/'subtitles';state.mkdir()
            rid='b'*64; raw=b'1\n00:00:01,000 --> 00:00:02,000\nHola amigo.\n';corrected=b'1\n00:00:02,000 --> 00:00:03,000\nHola amigo.\n'
            target=root/'film.spa.srt';target.write_bytes(raw)
            item={'path':'film.spa.srt','digest':digest(raw),'size':len(raw),'mtime':1,'video':False}
            pair=dict(video=root/'film.mp4',target=target,raw=raw,manifest=[item],item=item,original=digest(raw),task='321',video_h=root/'film.mp4',sub_n=target)
            with closing(sqlite3.connect(root/'synology.sqlite3')) as conn,conn:
                conn.execute('create table media(id text,task_id text,payload text,verified integer,checked_at text)')
                conn.execute('insert into media values(?,?,?,?,?)',(rid,'321',json.dumps([item]),1,'now'))
            with patch('moviehub_subsync.exact_pair',return_value=pair),patch('moviehub_subsync.repair_safe'),patch('moviehub_subsync.analyze',return_value=(Assessment('corrected','OK'),corrected)):
                status,detail=process(state,rid,'repair',None,'',root,root)
            self.assertEqual(status,'corrected')
            self.assertEqual(target.read_bytes(),corrected)
            self.assertEqual((root/'subtitle-sync'/'backups'/rid/(digest(raw)+'.srt')).read_bytes(),raw)
            self.assertEqual(receipt_digest(state,rid,digest(raw)),digest(corrected))
            self.assertEqual(receipt_digest(state,rid,'c'*64),'c'*64)
            with closing(sqlite3.connect(root/'synology.sqlite3')) as conn:
                data,verified=conn.execute('select payload,verified from media').fetchone()
                self.assertEqual(json.loads(data)[0]['digest'],digest(corrected))
                self.assertEqual(verified,0)
    def test_read_only_check_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);video=root/'film.mp4';srt=root/'film.srt';raw=b'1\n00:00:01,000 --> 00:00:02,000\nHola amigo.\n';srt.write_bytes(raw)
            pair={'video':video,'raw':raw,'target':srt}
            with patch('moviehub_subsync.exact_pair',return_value=pair),patch('moviehub_subsync.analyze',return_value=(Assessment('shift','4s'),None)) as analysis:
                status,_=process(root/'state','a'*64,'auto',None,'',root,root)
            self.assertEqual(status,'shift');self.assertEqual(srt.read_bytes(),raw)
            self.assertFalse(analysis.call_args.kwargs['repair'])
if __name__=='__main__':unittest.main()
