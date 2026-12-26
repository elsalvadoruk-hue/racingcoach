"""Bounded, read-only prepared sources for completed-lap radio calls."""
import base64
import hashlib
import io
import json
import re

import numpy as np

from builtin_radio import PACKS
from custom_voice_pack_format import radio_style
import number_splice
import radio_phrases
from race_engineer import role_voice


KEYS = frozenset(('lap_time', 'personal_best', 'lap_time_deferred', 'personal_best_deferred'))


def is_lap(item):
    return item.get('key') in KEYS


def lap_number(text, key):
    """Only the existing lap/PB templates; no SOF or other numeric capability."""
    kind = 'personal_best_read' if key.startswith('personal_best') else 'lap_time_read'
    for template in radio_phrases.wordings(kind)[1]:
        before, _, after = template.partition('{lap}')
        match = re.fullmatch(re.escape(before) + number_splice.LAP_NUMBER + re.escape(after), text)
        if match:
            minute, second, tenth = int(match[1] or 0), int(match[2]), int(match[3])
            if 0 <= minute < 60 and 0 <= second < 60 and minute * 60 + second + tenth / 10 > 0:
                return minute, second, tenth
    return None


def compact_text(number, key):
    minute, second, tenth = number
    lap = (f'{minute}분 ' if minute else '') + f'{second}초 {tenth}'
    kind = 'personal_best_read' if key.startswith('personal_best') else 'lap_time_read'
    return radio_phrases.wordings(kind)[1][0].replace('{lap}', lap)


def stamp(path):
    info = path.stat()
    if path.is_symlink() or not path.is_file():
        raise ValueError('준비된 음성 파일을 확인하세요.')
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino


def decode_piece(data, suffix):
    """Use identical format and completeness checks for offline checks and live rendering."""
    import soundfile as sf
    with sf.SoundFile(io.BytesIO(data)) as audio:
        if (audio.channels != 1 or audio.samplerate != number_splice.RATE
                or audio.subtype not in ('PCM_16', 'OPUS') or not 0 < audio.frames <= 120 * number_splice.RATE):
            raise ValueError('Invalid prepared numeric piece')
        count = audio.frames
        sample = (number_splice.read_wav(data)[0] if suffix == '.wav'
                  else audio.read(dtype='float32'))
    if len(sample) != count or not np.isfinite(sample).all():
        raise ValueError('Incomplete prepared numeric piece')
    return sample


class LapRadioAudio:
    """One preparation owns a selection generation, plans, files and rendition text.

    No live lock is acquired here. Callers must check the generation around each
    await and revalidate files after timing, outside the telemetry lock.
    """
    def __init__(self, coach, item):
        self.coach, self.cache, self.packs = coach, coach.fixed_audio, coach.custom_packs
        self.role, self.key = item.get('engineer', 'spotter'), item['key']
        self.parts = tuple(item.get('speech_parts') or [item.get('speech_text')])
        self.generation = coach.brief_audio_generation(self.role)
        self.voice, self.selected = role_voice(self.role), self.packs.selections.get(self.role)
        self.plans, self.binding_state, self.files = None, None, {}
        self.alternatives = ()
        if self.selected and self.role == 'spotter' and len(self.parts) == 1 and isinstance(self.parts[0], str):
            text = self.parts[0]
            number = lap_number(text, self.key)
            if number:
                kind = 'personal_best_read' if self.key.startswith('personal_best') else 'lap_time_read'
                lap = re.search(number_splice.LAP_NUMBER, text)[0]
                self.alternatives = tuple(t.replace('{lap}', lap) for t in radio_phrases.wordings(kind)[1]
                                          if t.replace('{lap}', lap) != text)
        self.initial_state = self._state(include_reviewed=False)

    def _state(self, include_reviewed=True):
        entry = self.packs.loaded.get(self.selected)
        if entry is None:
            return None
        manifest, bindings = entry
        reviewed = self.packs.reviewed
        # Capture only this bounded call's bindings, plus the short-style identity.
        requests = self.parts + self.alternatives
        rows = [bindings.get((self.role, text)) for text in requests]
        groups = []
        voice = self.packs._reviewed_voice(self.role) if include_reviewed else None
        if voice:
            for text in requests:
                group = reviewed.bindings.get((self.role, voice, text))
                groups.append(reviewed.groups.get(group))
        return (entry, manifest, bindings, json.dumps([
            manifest.get('packId'), manifest.get('version'), manifest.get('targets'),
            manifest.get('radioStyle'), rows, groups], ensure_ascii=False, sort_keys=True))

    def current(self):
        if self.generation != self.coach.brief_audio_generation(self.role):
            return False
        try:
            if not self._same_state(self.initial_state, self._state(include_reviewed=False)):
                return False
            if self.binding_state is None:
                return True
            state = self._state()
        except (KeyError, TypeError, ValueError, RuntimeError):
            return False
        return self._same_state(self.binding_state, state)

    @staticmethod
    def _same_state(before, after):
        if before is None or after is None:
            return before is after
        return all(a is b for a, b in zip(before[:3], after[:3])) and before[3] == after[3]

    def require_current(self):
        if not self.current():
            raise ValueError('Voice selection changed during lap preparation')

    def _builtin_numeric(self):
        mapped = PACKS.get(self.selected)
        if not (self.role == 'spotter' and self.packs.is_builtin(self.selected)
                and mapped == (self.role, self.voice.removeprefix('ko-KR-Chirp3-HD-'))):
            return False
        entry = self.packs.loaded.get(self.selected)
        if not entry:
            return False
        manifest = entry[0]
        # The registered root and validated on-disk builtin metadata are required;
        # arbitrary custom metadata or merely matching the TTS voice is insufficient.
        path = self.packs._folder(self.selected) / 'manifest.json'
        before = stamp(path)
        disk = self.packs._manifest(self.selected)
        raw = path.read_bytes()
        if stamp(path) != before or json.loads(raw) != disk:
            raise ValueError('Builtin metadata changed during preparation')
        self.files[path] = before, hashlib.sha256(raw).hexdigest()
        expected = {'length': 'short', 'voice': mapped[1]}
        return (f"{manifest.get('packId')}@{manifest.get('version')}" == self.selected
                and manifest.get('targets') == [self.role]
                and radio_style(manifest) == radio_style(disk) == expected)

    def _plan(self, text):
        if not isinstance(text, str) or not text:
            return None
        if self.selected and self.packs.has(self.role, text):
            return ('selected', text, None)
        number = lap_number(text, self.key) if self.role == 'spotter' else None
        if number:
            if self.selected and not self._builtin_numeric():
                # Only a different approved wording of this same number in
                # the selected pack. Never bypass a broken exact binding.
                if not self.packs.has_binding(self.role, text):
                    for other in self.alternatives:
                        if self.packs.has(self.role, other):
                            return ('alternate', other, None)
                return None
            spoken = compact_text(number, self.key) if self.selected else text
            exact = self._numeric_plan(spoken, number_splice.plan(spoken))
            if exact or number[0] not in number_splice.LONG_LAP_MINUTES:
                return exact
            # Preserve old compact takes before trying the shared minute and short seconds.
            compact = compact_text(number, self.key)
            if spoken != compact:
                prepared = self._numeric_plan(compact, number_splice.plan(compact))
                if prepared:
                    return prepared
            if number[1] < 10 or self.key.startswith('personal_best'):
                return self._numeric_plan(compact, number_splice.long_lap_plan(compact))
            return None
        if not self.selected and self.cache.cached(self.role, text):
            return ('prepared', text, None)
        return None

    def _numeric_plan(self, spoken, plan):
        if not plan:
            return None
        files = []
        store = self.cache.pieces()
        for piece in plan[0]:
            path = store.stored(store.path(self.role, piece.key, voice=self.voice))
            if path is None:
                return None
            before = stamp(path)
            if before[0] > 16 * 1024 * 1024:
                raise ValueError('Prepared numeric piece is too large')
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if stamp(path) != before:
                raise ValueError('Prepared numeric piece changed during readiness')
            files.append((path, before, digest))
        return ('numeric', spoken, (plan, files))

    def ready(self):
        try:
            self.require_current()
            if self.plans is None:
                if not 1 <= len(self.parts) <= 32:
                    return False
                self.plans = [self._plan(text) for text in self.parts]
                self.binding_state = self._state()
            self.require_current()
            return self.plans[0] is not None
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def _numeric(self, detail, long_lap):
        (pieces, gaps), files = detail
        samples = []
        for path, expected_stamp, expected_digest in files:
            self.require_current()
            if stamp(path) != expected_stamp:
                raise ValueError('Prepared numeric piece changed')
            data = path.read_bytes()
            if hashlib.sha256(data).hexdigest() != expected_digest:
                raise ValueError('Prepared numeric piece changed after readiness')
            sample = decode_piece(data, path.suffix)
            if (long_lap and not sample.any()) or stamp(path) != expected_stamp:
                raise ValueError('Incomplete prepared numeric piece')
            self.files[path] = expected_stamp, expected_digest
            self.require_current()
            samples.append(sample)
        joined = number_splice.join(samples, gaps) if len(samples) > 1 else samples[0]
        return 'data:audio/wav;base64,' + base64.b64encode(number_splice.write_wav(joined)).decode('ascii')

    def rendition(self, index):
        self.require_current()
        if not self.ready() or self.plans[index] is None:
            raise FileNotFoundError('Prepared lap audio is missing')
        kind, text, detail = self.plans[index]
        number = lap_number(text, self.key)
        long_lap = number is not None and number[0] in number_splice.LONG_LAP_MINUTES
        if kind in ('selected', 'alternate'):
            result = self.packs.rendition(self.role, text)
            path = result.pop('path'); digest = result.pop('sha256')
            self.files[path] = stamp(path), digest
        else:
            audio = self._numeric(detail, long_lap) if kind == 'numeric' else self.cache.read_prepared(self.role, text)
            result = {'audio_base64': audio, 'spoken_text': text,
                      'source': 'prepared_numeric' if kind == 'numeric' else 'prepared_sentence'}
        self.require_current()
        # Exact-selected or reviewed bindings may deliberately contain different
        # words. Only the approved same-value template qualifies for P5 numeric use.
        result['numeric'] = number is not None and lap_number(result['spoken_text'], self.key) == number
        if kind == 'alternate' and not result['numeric']:
            raise ValueError('Selected recording does not match the official lap')
        if long_lap and not result['numeric']:
            for minute, second, tenth in re.findall(number_splice.LAP_NUMBER, result['spoken_text']):
                if (int(minute or 0), int(second), int(tenth)) != number:
                    raise ValueError('Selected recording contradicts the official lap')
        return result

    def validate_files(self):
        self.require_current()
        for path, (expected_stamp, digest) in self.files.items():
            if stamp(path) != expected_stamp or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise ValueError('Prepared lap audio changed during preparation')
        self.require_current()
