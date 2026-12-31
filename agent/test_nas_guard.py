import tempfile
import importlib.util
import sys
from types import SimpleNamespace
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
import moviehub_nas_guard as g
from patch_nas_guard import patch as patch_agent

class GuardTests(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory()
        self.root=Path(self.t.name)
        self.name='Meet The Parents (2000) [1080p] [BluRay].mp4'
        self.folder='Meet The Parents (2000) [1080p] [BluRay]'
    def tearDown(self): self.t.cleanup()
    def create(self,relative):
        p=self.root/relative
        p.parent.mkdir(exist_ok=True,parents=True);p.write_bytes(b'test')
    def scan(self,n=None,f=None,a=None):
        return g.scan(self.root,[n or self.name],self.folder if f is None else f,a)
    def test_nas_only(self):
        self.create(self.folder+'/'+self.name)
        self.assertEqual(self.scan()[0],'collision')
        self.assertEqual(self.scan(f='Different folder (2000)')[0],'duplicate')
    def test_no_overwrite_on_permission_failure(self):
        with patch.object(g,'projection',side_effect=PermissionError):
            with patch.object(g,'load_nas',return_value=self.root):
                self.assertEqual(g.check([self.name],self.folder)[0],'unavailable')
    def test_similar_name_different_movie(self):
        self.create('Meet the Fockers (2004)/Meet.The.Fockers.2004.1080p.mp4')
        self.assertEqual(self.scan()[0],'clear')
    def test_new(self):
        self.create('Other (2000)/Other (2000).mp4')
        self.assertEqual(self.scan()[0],'clear')
    def test_version_confirm_and_recheck(self):
        self.create('Meet.The.Parents.2000.720p/Movie.mkv')
        kind,message=self.scan()
        self.assertEqual(kind,'version')
        token=message.split(' | ')[0]
        self.assertEqual(self.scan(a=token)[0],'clear')
        self.create('Meet The Parents (2000) [2160p]/Meet.The.Parents.2000.2160p.mkv')
        self.assertEqual(self.scan(a=token)[0],'version')
        self.create(self.folder+'/'+self.name)
        self.assertEqual(self.scan(a=token)[0],'collision')
    def test_different_year(self):
        self.create('Meet The Parents (1999)/Meet The Parents (1999).mp4')
        self.assertEqual(self.scan()[0],'clear')
    def test_punctuation(self):
        self.assertEqual(g.identity('Face.Off.1997.1080p.mp4'),g.identity('Face-Off (1997) [BluRay].mkv'))
    def test_nested_collection(self):
        self.create('Collection/Meet The Parents (2000)/Meet.The.Parents.2000.720p.mp4')
        self.assertEqual(self.scan()[0],'version')
    def test_generated_subtitle_collision(self):
        self.create(self.name.removesuffix('.mp4')+'.spa.srt')
        self.assertEqual(self.scan()[0],'collision')
    def test_unavailable(self):
        with patch.object(g,'load_nas',return_value=self.root/'missing'):
            self.assertEqual(g.check([self.name],self.folder)[0],'unavailable')
    def test_unknown_year(self):
        self.assertEqual(self.scan('Movie.mp4','Unknown')[0],'unknown')
    def test_folder_fallback(self):
        self.create('Meet The Parents (2000) [720p]/Older release.mkv')
        self.assertEqual(self.scan('Movie.mp4')[0],'version')
    def test_traversal(self):
        with self.assertRaises(ValueError): self.scan('../Meet The Parents (2000).mp4')
    def test_block_precedes_bitcomet(self):
        fake_inventory=Mock()
        with patch.dict(sys.modules,{'bs4':SimpleNamespace(BeautifulSoup=Mock()),
                'bitcomet_details':SimpleNamespace(BASE='local',task_inventory=fake_inventory)}):
            spec=importlib.util.spec_from_file_location('autostart_test',Path(__file__).with_name('moviehub_autostart.py'))
            module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        local=Mock()
        with patch.object(module,'manifest',return_value=([self.name],'hash',self.folder,{self.name:100})):
            with patch.object(g,'check',return_value=('duplicate','Already present')):
                result=module.add_verified(local,'password','/mock',json={'start_later':True,'torrent_file':'x','file_selection':'1'}).json()
        self.assertEqual(module.queue_result(result),('review','NAS_DUPLICATE: Already present'))
        local.post.assert_not_called()
        fake_inventory.assert_not_called()
    def test_patch(self):
        body="""def process_queue():
    items=fetch(params={'select':'id,torrent_file,file_selection'})
    for job in items:
        r=add_verified(local,password, '/api/task/bt/add', json={'torrent_file':job['torrent_file'],'file_selection':job['file_selection'], 'start_later':True})
"""
        out=patch_agent(body)
        self.assertIn("nas_approval=job.get('nas_approval')",out)
        self.assertIn("id,torrent_file,file_selection,nas_approval",out)
        self.assertEqual(patch_agent(out),out)

if __name__=='__main__':unittest.main()
