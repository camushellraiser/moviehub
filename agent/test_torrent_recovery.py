"""Regression tests for a cancelled torrent with partial video and completed SRTs."""
import base64
import hashlib
import tempfile
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

try:
    import bs4
except ImportError:
    sys.modules['bs4']=types.SimpleNamespace(BeautifulSoup=Mock())

import moviehub_nas_guard as guard
import moviehub_autostart as start
import bitcomet_details as details

FOLDER='Example Film (2025) [1080p]'
VIDEO='Example.Film.2025.1080p.mp4'
SPANISH='Subs/Latin American.spa.srt'
ENGLISH='Subs/English.srt'
SELECTED=[VIDEO,SPANISH,ENGLISH]
SIZES={VIDEO:1000,SPANISH:8,ENGLISH:10}

def bencode(value):
    if isinstance(value,bytes): return str(len(value)).encode()+b':'+value
    if isinstance(value,int): return b'i'+str(value).encode()+b'e'
    if isinstance(value,list): return b'l'+b''.join(map(bencode,value))+b'e'
    if isinstance(value,dict): return b'd'+b''.join(bencode(k)+bencode(v) for k,v in sorted(value.items()))+b'e'
    raise TypeError(value)

def make_payload():
    info={b'name':FOLDER.encode(),b'files':[
        {b'path':[p.encode() for p in name.split('/')],b'length':size}
        for name,size in SIZES.items()]}
    return base64.b64encode(bencode({b'info':info})).decode(),hashlib.sha1(bencode(info)).hexdigest()

class Recovery(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.folder=self.root/FOLDER
        self.folder.mkdir()
    def make(self,name,data):
        p=self.folder/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(data);return p
    def scan(self,selected=SELECTED):
        return guard.scan(self.root,selected,FOLDER,torrent_sizes=SIZES)
    def test_nested_empty(self):
        (self.folder/'Subs'/'Other').mkdir(parents=True)
        self.assertEqual(self.scan()[0],'clear')
    def test_existing_spanish_partial_video_missing_english(self):
        spanish=self.make(SPANISH,b'spanish!')
        partial=self.make(VIDEO+'.bc!',b'\0'*1000)
        boundary=self.make(FOLDER+'.piece_part.bc!',b'partial')
        self.assertEqual(self.scan()[0],'clear')
        self.assertEqual(spanish.read_bytes(),b'spanish!')
        self.assertEqual(partial.stat().st_size,1000)
        self.assertTrue(boundary.exists())
        self.assertFalse((self.folder/ENGLISH).exists())
    def test_short_unsuffixed_video(self):
        p=self.make(VIDEO,b'x'*40)
        self.make(SPANISH,b'spanish!')
        self.assertEqual(self.scan()[0],'clear')
        self.assertEqual(p.read_bytes(),b'x'*40)
        p.write_bytes(b'x'*1000)
        self.assertEqual(self.scan()[0],'collision')
    def test_final_video_even_with_partial_sibling(self):
        self.make(VIDEO,b'x'*1000)
        self.make(VIDEO+'.bc!',b'part')
        self.assertEqual(self.scan()[0],'collision')
    def test_larger_video(self):
        self.make(VIDEO,b'x'*1001)
        self.assertEqual(self.scan()[0],'collision')
    def test_different_subtitle_size_preserved(self):
        p=self.make(SPANISH,b'edited subtitle')
        self.make(VIDEO+'.bc!',b'part')
        self.assertEqual(self.scan()[0],'collision')
        self.assertEqual(p.read_bytes(),b'edited subtitle')
    def test_unrelated_file_is_not_reused(self):
        for name in ('unrelated.bc!','movie.spa.srt','other.mp4','notes.txt'):
            with self.subTest(name=name):
                p=self.make(name,b'data')
                self.assertEqual(self.scan()[0],'collision')
                p.unlink()
    def test_partial_file_must_fit_manifest(self):
        self.make(VIDEO+'.bc!',b'x'*1001)
        self.assertEqual(self.scan()[0],'collision')
    def test_rounded_temporaries_match_observed_cancelled_download(self):
        sizes={VIDEO:2099325370,SPANISH:148922,ENGLISH:150000}
        # Test the observed video size without creating a multi-GB file.
        self.assertTrue(guard.fits_temporary_size(2099325440,sizes[VIDEO]))
        self.make(VIDEO+'.bc!',b'partial video')
        boundary=self.make(FOLDER+'.piece_part.bc!',b'z'*2050136)
        spanish=self.make(SPANISH,b's'*148922)
        stale=self.make(SPANISH+'.bc!',b'x'*148992)
        self.assertEqual(guard.scan(self.root,SELECTED,FOLDER,torrent_sizes=sizes)[0],'clear')
        self.assertEqual(spanish.read_bytes(),b's'*148922)
        self.assertEqual(stale.stat().st_size,148992)
        self.assertFalse((self.folder/ENGLISH).exists())
        # Scale down the boundary file along with the synthetic video size.
        # Otherwise the boundary itself is invalid and the first reported
        # conflict depends on directory enumeration order (e.g. NTFS).
        boundary.write_bytes(b'pieces')
        # A final-sized video still blocks recovery even with both temporaries.
        self.make(VIDEO,b'x'*1000)
        kind,message=guard.scan(self.root,SELECTED,FOLDER,torrent_sizes={**sizes,VIDEO:1000})
        self.assertEqual(kind,'collision')
        self.assertIn('archivo no temporal existente',message)
    def test_temporary_rounding_is_bounded_and_exact(self):
        for n in (148922,1001,4097):
            for sector in (512,4096):
                padded=((n+sector-1)//sector)*sector
                self.assertTrue(guard.fits_temporary_size(padded,n))
                self.assertFalse(guard.fits_temporary_size(padded+1,n))
        self.assertFalse(guard.fits_temporary_size(4096,0))
        self.assertFalse(guard.fits_temporary_size(10000000,148922))
    def test_blocking_file_is_identified_without_modification(self):
        p=self.make(SPANISH+'.bc!',b'x'*9000)
        kind,message=self.scan()
        self.assertEqual(kind,'collision')
        self.assertIn('Latin American.spa.srt.bc!',message)
        self.assertIn('9000 bytes; esperado 8',message)
        self.assertEqual(p.stat().st_size,9000)
    def test_final_subtitle_cannot_use_temporary_padding(self):
        p=self.make(SPANISH,b'x'*512)
        self.make(VIDEO+'.bc!',b'part')
        self.assertEqual(self.scan()[0],'collision')
        self.assertEqual(p.stat().st_size,512)
    def test_other_edition_and_duplicates_still_checked(self):
        self.make(VIDEO+'.bc!',b'part')
        other=self.root/'Example Film (2025) [720p]'
        other.mkdir()
        (other/'Example.Film.2025.720p.mp4').write_bytes(b'data')
        self.assertEqual(self.scan()[0],'version')
        (other/VIDEO).write_bytes(b'other')
        self.assertEqual(self.scan()[0],'duplicate')
    def test_root_level_existing_file_still_blocked(self):
        (self.root/VIDEO).write_bytes(b'data')
        self.assertEqual(self.scan()[0],'collision')
    def test_symlink_not_followed(self):
        try:
            (self.folder/'link').symlink_to(self.root,target_is_directory=True)
        except (OSError,NotImplementedError):
            self.skipTest('symlink creation not available')
        self.assertEqual(self.scan()[0],'collision')
    def test_unselected_existing_spanish_not_removed(self):
        p=self.make(SPANISH,b'spanish!')
        self.make(VIDEO+'.bc!',b'part')
        self.assertEqual(self.scan([VIDEO,ENGLISH])[0],'clear')
        self.assertTrue(p.exists())
    def test_exact_size_video_without_manifest_never_reused(self):
        self.make(VIDEO,b'x')
        self.assertEqual(guard.scan(self.root,SELECTED,FOLDER)[0],'collision')
    def test_manifest_metadata_and_exact_selection_reach_native_post(self):
        payload,infohash=make_payload()
        self.assertEqual(start.manifest(payload,with_root=True,with_sizes=True),
                         (SELECTED,infohash,FOLDER,SIZES))
        self.make(VIDEO+'.bc!',b'part')
        self.make(SPANISH,b'spanish!')
        local=Mock()
        local.post.return_value.json.return_value={'error_code':'ok','task_id':'17'}
        row=dict(infohash=infohash,type='BT',state='running',progress_permillage='23',created_time='1')
        with patch.object(guard,'load_nas',return_value=self.root),patch.object(start,'task_inventory',side_effect=[{}, {'17':row}]):
            result=start.add_verified(local,'password','/test',json={
                'start_later':True,'torrent_file':payload,'file_selection':'111','save_folder':'E:/Peliculas'})
        self.assertEqual(start.queue_result(result.json())[0],'done')
        local.post.assert_called_once()
        self.assertEqual(local.post.call_args.kwargs['json']['file_selection'],'111')
        self.assertFalse(local.post.call_args.kwargs['json']['start_later'])
        self.assertEqual(local.post.call_args.kwargs['json']['save_folder'],'E:/Peliculas')
    def test_existing_active_task_never_created_again(self):
        payload,infohash=make_payload()
        self.make(VIDEO+'.bc!',b'part')
        local=Mock()
        with patch.object(guard,'load_nas',return_value=self.root),patch.object(start,'task_inventory',return_value={'17':{'infohash':infohash}}):
            with self.assertRaises(ValueError):
                start.add_verified(local,'password','/test',json={'start_later':True,'torrent_file':payload,'file_selection':'111'})
        local.post.assert_not_called()

if __name__=='__main__':unittest.main()
