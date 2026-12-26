"""A share must retain the public audio dependency closure and omit private extras."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from make_share_copy import copy_public_voice_assets, scan
from app_update import VoiceSync


class ShareVoiceAssetTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source, self.out = self.root/'source', self.root/'share'
        self.folders = {prefix: self.source/prefix for prefix in (
            'data/radio_audio/', 'data/spotter_audio/', 'data/short_radio/', 'data/reviewed_radio/')}
        self.out.mkdir()
        (self.source/'releases').mkdir(parents=True)
        self.entries = {
            'data/radio_audio/whole.mp3': b'whole',
            'data/radio_audio/pieces/number.ogg': b'OggS pieces',
            'data/radio_audio/pieces/legacy.wav': b'RIFF legacy',
            'data/radio_audio/race-radio/call.ogg': b'OggS race',
            'iRacing_Backend/spotter_audio/blue.mp3': b'blue',
            'data/short_radio/pack@1/manifest.json': b'{"entries":[]}',
            'data/short_radio/pack@1/clips/short.ogg': b'OggS short',
            'data/reviewed_radio/manifest.json': b'{"public":true}',
            'data/reviewed_radio/take.ogg': b'OggS reviewed',
        }
        source = VoiceSync(lambda:self.folders, self.source)
        for name, value in self.entries.items():
            target = source.target(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(value)
        self.files = {name:hashlib.sha256(data).hexdigest() for name,data in self.entries.items()}
        self.manifest = self.source/'releases/voice-2.6.3.json'
        self.save_manifest()

    def save_manifest(self):
        self.manifest.write_text(json.dumps({'version':'2.6.3','files':self.files}), encoding='utf8')

    def test_public_formats_and_aliases_survive_receiver_scan_without_private_files(self):
        (self.source/'data/reviewed_radio/private-notes.json').write_text('private', encoding='utf8')
        (self.source/'data/radio_audio/private.mp3').write_bytes(b'private')
        copied = copy_public_voice_assets(self.source,self.out,self.folders)
        self.assertEqual(copied,7)
        receiver = VoiceSync(lambda:{p:self.out/p for p in self.folders}, self.out,
                             fetch=lambda _:self.fail('A complete local manifest must not fetch a newer list'))
        receiver.rescan(wait=True)
        self.assertEqual(receiver.status()['missing'],0)
        self.assertFalse(receiver.status()['error'])
        for name,data in self.entries.items():
            self.assertEqual(receiver.target(name).read_bytes(),data)
        self.assertFalse((self.out/'iRacing_Backend/spotter_audio').exists())
        self.assertFalse((self.out/'data/reviewed_radio/private-notes.json').exists())
        self.assertFalse((self.out/'data/radio_audio/private.mp3').exists())

    def test_missing_local_public_files_remain_missing_for_receiver_download(self):
        (self.source/'data/radio_audio/whole.mp3').unlink()
        self.assertEqual(copy_public_voice_assets(self.source,self.out,self.folders),6)
        receiver=VoiceSync(lambda:{p:self.out/p for p in self.folders},self.out)
        receiver.rescan(wait=True)
        self.assertEqual(receiver.status()['missing'],1)

    def test_same_size_corruption_cannot_enter_shared_audio(self):
        (self.source/'data/radio_audio/whole.mp3').write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError,'공개 목록과 다른'):
            copy_public_voice_assets(self.source,self.out,self.folders)

    def test_unknown_resource_path_cannot_silently_disappear(self):
        self.files['data/unknown/file.ogg']='0'*64
        self.save_manifest()
        with self.assertRaisesRegex(ValueError,'연결되지 않은'):
            copy_public_voice_assets(self.source,self.out,self.folders)

    def test_private_storage_cannot_be_approved_by_a_voice_manifest(self):
        self.files['data/radio_audio/personal-engineer/notes.jsonl'] = '0' * 64
        self.save_manifest()
        with self.assertRaisesRegex(ValueError, '개인 파일'):
            copy_public_voice_assets(self.source, self.out, self.folders)

    def test_public_project_references_do_not_hide_private_markers(self):
        from app_update import REPO
        owner, repository = REPO.split('/', 1)
        public = f'https://github.com/{REPO}/releases https://{owner}.github.io/{repository}/ "{REPO}"'
        page = self.out/'guide.txt'
        page.write_text(public, encoding='utf8')
        marker = owner[:6]
        self.assertEqual(scan(self.out, {'로그인 이름': marker}), [])
        private_path = '/'.join(('C:', 'Users', marker, 'private.txt'))
        page.write_text(public+' '+private_path, encoding='utf8')
        self.assertEqual(scan(self.out, {'로그인 이름': marker}), [('guide.txt', '로그인 이름')])
        page.write_text(public, encoding='utf8')
        self.assertEqual(scan(self.out, {'Google 키 ID': marker}), [('guide.txt', 'Google 키 ID')])


if __name__=='__main__':
    unittest.main()
