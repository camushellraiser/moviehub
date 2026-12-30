"""Regression tests for direct-link receipts and previous empty reservations."""
import base64
import json
import tempfile
import unittest
import sys
import types
from pathlib import Path
from unittest.mock import Mock, patch
try:
    import bs4
except ImportError:
    sys.modules['bs4']=types.SimpleNamespace(BeautifulSoup=Mock())
import bitcomet_details as details
import moviehub_direct as direct
import moviehub_autostart as start
import moviehub_nas_guard as guard

URL='https://example.com/movie.mp4'
NAME='movie.mp4'
def payload():
    return base64.b64encode(direct.PREFIX+json.dumps({'url':URL}).encode()).decode()

class DirectRecoveryTests(unittest.TestCase):
    def test_empty_local_and_nas_directory_are_not_duplicates(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            hp=root/'hp'; hp.mkdir()
            nas=root/'nas'; nas.mkdir()
            folder=hp/'movie'; folder.mkdir()
            (nas/'movie').mkdir()
            local=Mock()
            local.post.return_value.json.return_value={'error_code':'ok','task_id':'12'}
            accepted=dict(type='HTTP',name=NAME,infohash='a'*40,state='running',progress_permillage='1')
            with patch.object(direct,'ROOT',hp),patch.object(direct,'public_host'),patch.object(guard,'check',side_effect=lambda a,b,c,direct: guard.scan_direct(nas,a,b,c)),patch.object(direct,'task_inventory',side_effect=[{}, {}, {'12':accepted}]):
                result=start.add_verified(local,'pw',details.BASE+'/api/task/bt/add',json={'torrent_file':payload(),'file_selection':'1','start_later':True})
            self.assertEqual(start.queue_result(result.json())[0],'done')
            self.assertTrue(folder.is_dir())
            self.assertEqual(local.post.call_count,1)
            self.assertFalse(local.post.call_args.kwargs['json']['start_later'])

    def test_nonempty_hp_folder_never_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            hp=Path(d)
            folder=hp/'movie'; folder.mkdir()
            media=folder/NAME;media.write_bytes(b'existing')
            local=Mock()
            with patch.object(direct,'ROOT',hp),patch.object(direct,'public_host'):
                result=start.add_verified(local,'pw',details.BASE+'/api/task/bt/add',json={'torrent_file':payload(),'file_selection':'1','start_later':True})
            self.assertTrue(start.queue_result(result.json())[1].startswith('LOCAL_COLLISION:'))
            self.assertEqual(media.read_bytes(),b'existing');local.post.assert_not_called()

    def test_empty_folder_owned_by_another_task_not_reused(self):
        with tempfile.TemporaryDirectory() as d:
            hp=Path(d);folder=hp/'movie';folder.mkdir()
            local=Mock()
            with patch.object(direct,'ROOT',hp),patch.object(direct,'public_host'),patch.object(guard,'check',return_value=('clear','')),patch.object(direct,'task_inventory',return_value={'7':{'name':'another.mp4'}}),patch.object(direct,'task_folder',return_value=folder):
                result=start.add_verified(local,'pw',details.BASE+'/api/task/bt/add',json={'torrent_file':payload(),'file_selection':'1','start_later':True})
            self.assertTrue(start.queue_result(result.json())[1].startswith('LOCAL_COLLISION:'))
            local.post.assert_not_called()

    def test_api_error_visible_and_no_automatic_second_post(self):
        with tempfile.TemporaryDirectory() as d:
            hp=Path(d);local=Mock()
            local.post.return_value.json.return_value={'error_code':'INVALID_REQUEST','error_message':'private URL'}
            with patch.object(direct,'ROOT',hp),patch.object(direct,'public_host'),patch.object(guard,'check',return_value=('clear','')),patch.object(direct,'task_inventory',return_value={}):
                result=start.add_verified(local,'pw',details.BASE+'/api/task/bt/add',json={'torrent_file':payload(),'file_selection':'1','start_later':True})
            status,message=start.queue_result(result.json())
            self.assertEqual(status,'review')
            self.assertIn('DIRECT_ERROR: ',message);self.assertIn('INVALID_REQUEST',message)
            self.assertNotIn('private URL',message);self.assertEqual(local.post.call_count,1)
            self.assertTrue(guard.safe_empty_directory(hp/'movie',hp))

    def test_ambiguous_network_error_never_reposts(self):
        with tempfile.TemporaryDirectory() as d:
            hp=Path(d);local=Mock();local.post.side_effect=TimeoutError('private credentials')
            with patch.object(direct,'ROOT',hp),patch.object(direct,'public_host'),patch.object(guard,'check',return_value=('clear','')),patch.object(direct,'task_inventory',return_value={}):
                result=start.add_verified(local,'pw',details.BASE+'/api/task/bt/add',json={'torrent_file':payload(),'file_selection':'1','start_later':True})
            status,message=start.queue_result(result.json())
            self.assertEqual(status,'review');self.assertTrue(message.startswith('DIRECT_UNCONFIRMED:'))
            self.assertNotIn('private credentials',message);self.assertEqual(local.post.call_count,1)

    def test_nas_direct_recovery_never_bypasses_existing_files(self):
        with tempfile.TemporaryDirectory() as d:
            nas=Path(d);folder=nas/'movie';folder.mkdir()
            self.assertEqual(guard.scan_direct(nas,[NAME],'movie')[0],'clear')
            media=folder/NAME;media.write_bytes(b'original')
            self.assertEqual(guard.scan_direct(nas,[NAME],'movie')[0],'collision')
            self.assertEqual(media.read_bytes(),b'original')

    def test_torrent_guard_still_blocks_empty_release_directory(self):
        with tempfile.TemporaryDirectory() as d:
            nas=Path(d);title='Movie (2026)';(nas/title).mkdir()
            self.assertEqual(guard.scan(nas,[title+'.mp4'],title)[0],'collision')
            self.assertEqual(guard.scan_direct(nas,[title+'.mp4'],title)[0],'clear')

if __name__=='__main__':unittest.main()
