"""Independent U11: actual prepared callbacks and slip radio policy boundaries.

Uses isolated copies of eight public fixed recordings from the 2.7.0 release when available.
No SDK startup, microphone, synthesis, physical playback or product writes.
"""
import base64
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from builtin_radio import PACKS
from live_telemetry import LiveTelemetry
from radio_policy import information_fits,quiet_window,speech_ok
from slip_audio import LINES
from test_slip_coaching import prepared
from test_driving_observations import CORNERS,IDENTITY
from test_slip_pipeline import NOW
from voice_coach import VoiceCoach


class SlipCompletionRadioEdgesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        manifest = root / 'releases/voice-2.7.0.json'
        if not manifest.is_file():
            raise unittest.SkipTest('Local approved recordings are unavailable.')
        if manifest.resolve(strict=True) != manifest:
            raise ValueError('Unexpected release location')
        inventory = manifest.read_bytes()
        if hashlib.sha256(inventory).hexdigest() != 'e2f99f35eff789984158d0b7557741d8a4363c6aa939b152305ad24e1ff181fa':
            raise ValueError('Unexpected voice release')
        released = json.loads(inventory)['files']
        # Independent duration expectations from the original replacement test.
        seconds = {'slip_turnin_brake_lower': 3.504, 'slip_entry_speed_lower': 3.888}
        cls.actions=('slip_turnin_brake_lower','slip_entry_speed_lower')
        cls.audio_root = Path(cls.enterClassContext(tempfile.TemporaryDirectory(prefix='slip-release-')))
        copies = cls.audio_root / 'provider-audio'
        copies.mkdir()
        cls.recordings = {}
        if set(LINES) != {
            'slip_recent_observation',
            'slip_recent_above',
            'slip_recent_within',
            'slip_recent_below',
            'slip_reference_review',
            'slip_recent_unavailable',
            'slip_turnin_brake_lower',
            'slip_entry_speed_lower',
        }:
            raise AssertionError('Unexpected slip catalog')
        for key, (role, text) in LINES.items():
            if role != 'coach':
                raise AssertionError(key)
            binding = json.dumps(['ko-KR-Chirp3-HD-Algenib', text], ensure_ascii=False)
            name = hashlib.sha256(binding.encode()).hexdigest() + '.mp3'
            relative = 'data/radio_audio/' + name
            digest = released[relative]
            source = root / relative
            if not source.is_file():
                raise unittest.SkipTest('The complete local approved recording fixture is unavailable.')
            if source.resolve(strict=True) != source:
                raise ValueError('Unexpected clip location')
            raw = source.read_bytes()
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError('Unexpected public clip content')
            (copies / name).write_bytes(raw)
            cls.recordings[key] = dict(filename=name, sha256=digest, seconds=seconds.get(key))

    @contextmanager
    def fixture(self,action='slip_turnin_brake_lower',style='default'):
        with tempfile.TemporaryDirectory(prefix='completion-radio-edges-') as folder:
            root=Path(folder)
            with patch.dict(os.environ,{'IRACING_RADIO_AUDIO_DIR':str(root/'audio')}):
                live=LiveTelemetry(clock=lambda:NOW)
                service,shadow,producer,rows,safety=prepared()
                live.driving_learning.close();live.driving_learning=service
                try:
                    if action=='slip_entry_speed_lower':
                        for row in rows:row['metrics'].update(brake_at_turnin=.2,entry_speed=38 if row['lap']%2 else 43)
                        shadow.rows={row['id']:row for row in rows};shadow.processed+=1
                        service.slip_coaching._trials={}
                        service.slip_coaching.process(shadow,producer,service.definitions,now=NOW)
                    live.run_id='run';live.radio.run_id='run';live.radio.last_sample=NOW
                    live.corners.definitions=CORNERS;live.corners.focus={'id':'C1'}
                    live.radio.metadata['track_length_m']=1000
                    sample=dict(service.current[1],steering_rad=0.,brake=0.,throttle=1.,speech_hold_s=1.,
                                workload_in_s=12.,brief_workload_in_s=12.)
                    live.radio.latest=sample
                    live.radio.driving_valid=lambda token,now:service.valid(token,now)
                    speech=Mock();speech.synthesize.side_effect=AssertionError('Synthesis forbidden')
                    coach=VoiceCoach(live,SimpleNamespace(path=root/'notes.sqlite3'),speech=speech)
                    for key in self.actions:
                        row=self.recordings[key];raw=(self.audio_root/'provider-audio'/row['filename']).read_bytes()
                        self.assertEqual(hashlib.sha256(raw).hexdigest(),row['sha256'])
                        path=coach.fixed_audio.path(*LINES[key]);path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw)
                    self.select(coach,style)
                    yield SimpleNamespace(live=live,service=service,shadow=shadow,producer=producer,rows=rows,
                                          safety=safety,sample=sample,coach=coach,speech=speech,action=action)
                    speech.synthesize.assert_not_called()
                finally:service.close()

    def select(self,coach,style):
        selected=next(key for key,(role,_) in PACKS.items() if role=='coach') if style=='short' else 'private-missing@1'
        coach.custom_packs.selections={} if style=='default' else {'coach':selected}
        coach.custom_packs.loaded={} if style=='default' else {selected:({'name':'Isolated empty pack','entries':[]},{})}

    def test_actual_prepared_action_duration_reaches_live_coaching_callback(self):
        for action in self.actions:
            for style in ('default','short'):
                with self.subTest(action=action,style=style),self.fixture(action,style) as f:
                    text=LINES[action][1]
                    self.assertTrue(f.live.driving_audio_ready(text))
                    self.assertEqual(f.live.radio.prepared_seconds('coach',text,text),self.recordings[action]['seconds'])

    def test_strict_brief_and_hold_cross_product_through_actual_coaching_radio(self):
        # These are real policy inputs, not invented user settings. The generic
        # radio may label a short prepared sentence brief; the slip candidate
        # must still satisfy its stricter quiet-window contract.
        modes=(('strict',0.,1.,12.,True),('brief_only',.2,1.,12.,False),
               ('hold_boundary',0.,12.,12.,False),('short_strict_window',0.,1.,3.,False),
               ('hold_disabled',0.,-1.,3.,True),('hold_disabled_turning',.2,-1.,12.,False))
        for action in self.actions:
            for style in ('default','short','private_missing'):
                for mode,steer,hold,lead,permitted in modes:
                    with self.subTest(action=action,style=style,mode=mode),self.fixture(action,style) as f:
                        f.sample.update(steering_rad=steer,speech_hold_s=hold,workload_in_s=lead)
                        if mode=='brief_only':
                            self.assertFalse(quiet_window(f.sample));self.assertTrue(quiet_window(f.sample,brief=True))
                        if mode=='hold_boundary':self.assertFalse(speech_ok(f.sample))
                        if mode=='short_strict_window':
                            self.assertTrue(speech_ok(f.sample));self.assertFalse(information_fits(f.sample,6.))
                        if hold<0:self.assertTrue(speech_ok(f.sample))
                        f.live._coach_driving(IDENTITY,f.sample,'SOLO',NOW)
                        events=[e for e in f.live.radio.pending if e['key']=='learned_technique']
                        self.assertEqual(len(events),int(permitted and style!='private_missing'),
                                         f.service.slip_coaching.reason)
                        self.assertIsNone(f.service.assessment)
                        if not events:
                            self.assertFalse(f.service.pending_calls)
                            continue
                        event=events[0]
                        self.assertEqual(event['condition'][0],'driving_learning')
                        self.assertTrue(event['prepared_only']);self.assertTrue(event['brief'])
                        self.assertEqual(event['engineer'],'coach')
                        self.assertEqual(event['speech_text'],LINES[action][1])
                        self.assertTrue(f.live.radio.valid(event,NOW))
                        self.assertTrue(f.coach.prepared_report_ready(event))
                        raw=base64.b64decode(f.coach.fixed_audio.read_prepared('coach',event['speech_text']))
                        self.assertEqual(hashlib.sha256(raw).hexdigest(),self.recordings[action]['sha256'])
                        f.service.delivery(event['id'],'started')
                        self.assertIsNone(f.service.assessment)
                        f.service.delivery(event['id'],'completed')
                        self.assertEqual(f.service.assessment['state'],'OBSERVING')

    def test_queued_slip_rechecks_strict_hold_and_selected_audio_before_delivery(self):
        for action in self.actions:
            for style in ('default','short'):
                for change in ('brief_only','hold_boundary','private_missing','clip_removed'):
                    with self.subTest(action=action,style=style,change=change),self.fixture(action,style) as f:
                        f.live._coach_driving(IDENTITY,f.sample,'SOLO',NOW)
                        events=[e for e in f.live.radio.pending if e['key']=='learned_technique']
                        self.assertEqual(len(events),1,f.service.slip_coaching.reason)
                        event=events[0]
                        self.assertTrue(f.live.radio.valid(event,NOW))
                        if change=='brief_only':f.service.current[1]['steering_rad']=.2
                        elif change=='hold_boundary':f.service.current[1]['speech_hold_s']=12.
                        elif change=='private_missing':self.select(f.coach,'private_missing')
                        else:f.coach.fixed_audio.path(*LINES[action]).unlink()  # Isolated test copy only.
                        self.assertFalse(f.live.radio.valid(event,NOW))
                        self.assertIsNone(f.live.radio.get(event['id'],NOW))
                        self.assertIsNone(f.service.assessment)
                        if change in ('private_missing','clip_removed'):
                            self.assertFalse(f.coach.prepared_report_ready(event))

    def test_all_eight_exact_takes_default_short_and_missing_private_pack(self):
        for style in ('default','short','private_missing'):
            with self.subTest(style=style),self.fixture(style=style) as f:
                for key,(role,text) in LINES.items():
                    row=self.recordings[key]
                    raw=(self.audio_root/'provider-audio'/row['filename']).read_bytes()
                    f.coach.fixed_audio.path(role,text).write_bytes(raw)
                    with self.subTest(key=key):
                        self.assertEqual(f.live.driving_audio_ready(text),style!='private_missing')
                        if style=='private_missing':
                            with self.assertRaises(FileNotFoundError):f.coach.fixed_audio.read_prepared(role,text)
                            with self.assertRaises(FileNotFoundError):f.coach.fixed_audio.phrase(role,text)
                        else:
                            self.assertEqual(base64.b64decode(f.coach.fixed_audio.read_prepared(role,text)),raw)
                            self.assertEqual(base64.b64decode(f.coach.fixed_audio.phrase(role,text)),raw)

    def test_empty_malformed_and_over_four_seconds_cannot_create_slip_candidate(self):
        for style in ('default','short'):
            for action in self.actions:
                for corruption in ('empty','malformed','over_four_seconds'):
                    with self.subTest(style=style,action=action,corruption=corruption),self.fixture(action,style) as f:
                        path=f.coach.fixed_audio.path(*LINES[action])
                        if corruption=='empty':raw=b''
                        elif corruption=='malformed':raw=b'not an audio recording'*30
                        else:raw=(self.audio_root/'provider-audio'/self.recordings['slip_recent_observation']['filename']).read_bytes()
                        path.write_bytes(raw)
                        duration=f.live.radio.prepared_seconds('coach',LINES[action][1],LINES[action][1])
                        if corruption=='over_four_seconds':self.assertGreater(duration,4.)
                        else:self.assertIsNone(duration)
                        f.live._coach_driving(IDENTITY,f.sample,'SOLO',NOW)
                        self.assertFalse([e for e in f.live.radio.pending if e['key']=='learned_technique'])
                        self.assertFalse(f.service.pending_calls);self.assertIsNone(f.service.assessment)

    def test_same_path_replacement_remeasures_bytes_and_revokes_queued_candidate(self):
        for style in ('default','short'):
            with self.subTest(style=style),self.fixture(style=style) as f:
                text=LINES[f.action][1];path=f.coach.fixed_audio.path('coach',text)
                original=path.stat()
                self.assertEqual(f.live.radio.prepared_seconds('coach',text,text),3.504)
                f.live._coach_driving(IDENTITY,f.sample,'SOLO',NOW)
                event=next(e for e in f.live.radio.pending if e['key']=='learned_technique')
                self.assertTrue(f.live.radio.valid(event,NOW))
                replacement=self.recordings['slip_entry_speed_lower']
                path.write_bytes((self.audio_root/'provider-audio'/replacement['filename']).read_bytes())
                os.utime(path,ns=(original.st_atime_ns,original.st_mtime_ns))
                self.assertEqual(f.live.radio.prepared_seconds('coach',text,text),3.888)
                self.assertFalse(f.live.radio.valid(event,NOW))
                path.write_bytes(b'corrupt but large enough to pass the cache existence threshold'*4)
                os.utime(path,ns=(original.st_atime_ns,original.st_mtime_ns))
                self.assertIsNone(f.live.radio.prepared_seconds('coach',text,text))
                self.assertFalse(f.live.radio.valid(event,NOW));self.assertIsNone(f.service.assessment)

    def test_private_available_prepared_clip_duration_and_integrity_use_selected_pack(self):
        import soundfile as sf
        from custom_voice_pack_format import check_audio
        for action in self.actions:
            with self.subTest(action=action),self.fixture(action,'private_missing') as f:
                recorded=self.recordings[action]
                # Decode the already approved take to the private-pack WAV
                # format; no voice generation or altered sentence is involved.
                samples,rate=sf.read(self.audio_root/'provider-audio'/recorded['filename'],dtype='int16')
                buffer=io.BytesIO();sf.write(buffer,samples,rate,format='WAV',subtype='PCM_16');raw=buffer.getvalue()
                checksum=hashlib.sha256(raw).hexdigest();duration=len(samples)/rate
                role,text=LINES[action]
                row=dict(id=action,role=role,sourceText=text,text=text,spoken=text,
                         audio=f'clips/{checksum}.wav',sha256=checksum,duration=duration)
                check_audio(row,raw)
                packs=f.coach.custom_packs;key=packs.selections['coach']
                path=packs._folder(key)/row['audio'];path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw)
                packs.loaded[key]=({'name':'Approved take in isolated private-pack fixture','entries':[row]}, {(role,text):row})
                self.assertTrue(f.live.driving_audio_ready(text))
                self.assertEqual(f.live.radio.prepared_seconds(role,text,text),duration)
                encoded=f.coach.fixed_audio.read_prepared(role,text)
                self.assertTrue(encoded.startswith('data:audio/wav;base64,'))
                self.assertEqual(base64.b64decode(encoded.split(',',1)[1]),raw)
                f.live._coach_driving(IDENTITY,f.sample,'SOLO',NOW)
                event=next(e for e in f.live.radio.pending if e['key']=='learned_technique')
                self.assertTrue(f.live.radio.valid(event,NOW))
                path.write_bytes(raw[:-2]+b'XX')
                self.assertIsNone(f.live.radio.prepared_seconds(role,text,text))
                self.assertFalse(f.live.radio.valid(event,NOW))
                with self.assertRaises(ValueError):f.coach.fixed_audio.read_prepared(role,text)


if __name__=='__main__':unittest.main()
