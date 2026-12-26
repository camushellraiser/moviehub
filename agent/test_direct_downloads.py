import base64
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

# Production HP installs BeautifulSoup. The tests isolate service responses;
# parsing real XML uses the standard library.
try:
    import bs4
except ImportError:
    sys.modules['bs4']=types.SimpleNamespace(BeautifulSoup=Mock())
import bitcomet_details as details
import moviehub_autostart as start
import moviehub_direct as direct
import moviehub_nas_guard as guard
import task_controls as controls

URL='https://example.com/Film%20Alternate%20Cut.mp4'
NAME='Film Alternate Cut.mp4'
def row(**overrides):
    result=dict(type='HTTP',name=NAME,created_time='1234567890',finish_time='1234567899',
                progress_permillage='1000',state='stopped',size='5')
    result.update(overrides)
    result['infohash']=details.http_identity('12',result)
    return result
def payload(url):
    return base64.b64encode(direct.PREFIX+json.dumps({'url':url}).encode()).decode()

class DirectTests(unittest.TestCase):
    def test_decode_and_validate(self):
        self.assertEqual(direct.decode(payload(URL)),(URL,NAME))
        self.assertIsNone(direct.decode(base64.b64encode(b'd4:info...').decode()))
        for url in ('https://example.com/a%2Fb.mp4','https://example.com/%2e%2e%5Cb.mp4',
                    'https://x@y.example/Film.mp4','https://example.com/CON.mp4',
                    'https://example.com/index.html','https://example.com/Film.mp4#bad'):
            with self.subTest(url=url),self.assertRaises(ValueError):
                direct.decode(payload(url))
    def test_direct_duplicate_guard_without_year(self):
        with tempfile.TemporaryDirectory() as d:
            nas=Path(d)
            self.assertEqual(guard.scan_direct(nas,[NAME],Path(NAME).stem)[0],'clear')
            other=nas/'Old';other.mkdir();(other/NAME).write_bytes(b'video')
            self.assertEqual(guard.scan_direct(nas,[NAME],Path(NAME).stem)[0],'duplicate')
    def test_direct_add_uses_native_http_api_and_existing_queue(self):
        with tempfile.TemporaryDirectory() as d:
            local=Mock();resp=local.post.return_value
            resp.json.return_value={'error_code':'ok','task_id':'12'}
            expected=row(state='running',progress_permillage='500')
            with patch.object(direct,'ROOT',Path(d)),patch.object(direct,'public_host'),patch.object(guard,'check',return_value=('clear','')),patch.object(direct,'task_inventory',side_effect=[{}, {'12':expected}]):
                out=start.add_verified(local,'pw',details.BASE+'/api/task/bt/add',json={'torrent_file':payload(URL), 'start_later':True,'file_selection':'1'})
            self.assertEqual(out.json()['moviehub_start_status'],'done')
            local.post.assert_called_once()
            args,kwargs=local.post.call_args
            self.assertEqual(args[0],details.BASE+'/api/task/http/add')
            self.assertEqual(kwargs['json'],{'url':URL,'save_folder':str(Path(d)/Path(NAME).stem),'start_later':False})
            self.assertTrue((Path(d)/Path(NAME).stem).is_dir())
    def test_http_fingerprint_distinguishes_tasks_and_reused_ids(self):
        a=row();b=row(created_time='1234567891')
        self.assertTrue(a['infohash'])
        self.assertNotEqual(controls.fingerprint('device','12',a),controls.fingerprint('device','12',b))
        self.assertNotEqual(controls.fingerprint('device','12',a),controls.fingerprint('device','13',a))
        self.assertIsNone(controls.fingerprint('device','12',row(name='https://example.com/x')))
    def test_manual_sidecar_in_verified_folder_only(self):
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d)/'Movie';folder.mkdir()
            video=folder/NAME;video.write_bytes(b'video')
            manual=folder/'Spanish.srt';manual.write_bytes(b'srt')
            unrelated=Path(d)/'Other.srt';unrelated.write_bytes(b'other')
            info=dict(folder=folder,video=video,infohash=details.http_identity('12',row()))
            with patch.object(details,'task_inventory',return_value={'12':row()}),patch.object(details,'completed_details',return_value=info):
                self.assertEqual(details.completed_files(Mock(),'pw','12',folder),[video,manual])
                (folder/'Another.mp4').write_bytes(b'video')
                with self.assertRaises(ValueError):details.completed_files(Mock(),'pw','12',folder)

if __name__=='__main__':unittest.main()
