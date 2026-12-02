import hashlib
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest import mock

path=Path(__file__).resolve().parents[1]/'ops/download_dolt.py'
spec=importlib.util.spec_from_file_location('tested_dolt_download',path)
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)

class DoltDownloadTest(unittest.TestCase):
    def test_rate_limited_api_falls_back_to_the_same_verified_release(self):
        data=b'pinned release';expected=hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as temporary:
            target=Path(temporary)/'dolt.tar.gz'
            failure=urllib.error.HTTPError('https://api.github.com/asset',403,'rate limit exceeded',{},None)
            with mock.patch.dict(module.RELEASES,{'test':('https://api.github.com/asset',expected)}), \
                    mock.patch.dict(module.FALLBACK_URLS,{'test':'https://github.com/official/asset'}), \
                    mock.patch.object(module.urllib.request,'urlopen',side_effect=[failure,io.BytesIO(data)]) as fetch, \
                    mock.patch.object(module.time,'sleep'):
                module.download('test',target)
            self.assertEqual(target.read_bytes(),data)
            self.assertEqual([c.args[0].full_url for c in fetch.call_args_list],
                             ['https://api.github.com/asset','https://github.com/official/asset'])

    def test_fallback_cannot_bypass_the_original_checksum(self):
        with tempfile.TemporaryDirectory() as temporary:
            target=Path(temporary)/'dolt.tar.gz'
            with mock.patch.dict(module.RELEASES,{'test':('https://api.github.com/asset','0'*64)}), \
                    mock.patch.dict(module.FALLBACK_URLS,{'test':'https://github.com/official/asset'}), \
                    mock.patch.object(module.urllib.request,'urlopen',side_effect=lambda *a,**k:io.BytesIO(b'wrong')) as fetch, \
                    mock.patch.object(module.time,'sleep'):
                with self.assertRaisesRegex(ValueError,'checksum mismatch'):module.download('test',target)
            self.assertEqual(fetch.call_count,3)
            self.assertFalse(target.exists())

    def test_verified_asset_can_be_downloaded(self):
        data=b'pinned release';expected=hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as temporary:
            target=Path(temporary)/'dolt.tar.gz'
            with mock.patch.dict(module.RELEASES,{'test':('https://example.test/asset',expected)}),mock.patch.object(module.urllib.request,'urlopen',return_value=io.BytesIO(data)):
                module.download('test',target)
            self.assertEqual(target.read_bytes(),data)

    def test_wrong_release_bytes_are_rejected_and_removed(self):
        with tempfile.TemporaryDirectory() as temporary:
            target=Path(temporary)/'dolt.tar.gz'
            with mock.patch.dict(module.RELEASES,{'test':('https://example.test/asset','0'*64)}),mock.patch.object(module.urllib.request,'urlopen',side_effect=lambda *a,**k:io.BytesIO(b'wrong')),mock.patch.object(module.time,'sleep'):
                with self.assertRaisesRegex(ValueError,'checksum mismatch'):module.download('test',target)
            self.assertFalse(target.exists())

if __name__=='__main__':unittest.main()
