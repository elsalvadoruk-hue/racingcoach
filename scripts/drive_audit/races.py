"""Replay today's fuel advice over a recorded race, when its raw telemetry still exists."""
from hashlib import file_digest, sha256
from pathlib import Path
import sys

from . import fuel, telemetry

LEARNED = ('pit-knowledge.json', 'corner-definitions.json')


def _unknown(reason):
    return dict(fuel=[dict(kind='fuel', t=None, status='unknown', reason=reason, details={})])


def evidence(recording, folder):
    """The race and everything the app had learned. Knowledge grows with every drive, so it is pinned apart."""
    pins = []
    for path in (recording.path, *(folder / name for name in LEARNED)):
        if path.is_file():
            with path.open('rb') as stream:
                pins.append(file_digest(stream, 'sha256').hexdigest())
        else:
            pins.append('')
    return sha256('|'.join(pins).encode()).hexdigest()


def analyze(entry, session, timing):
    if session != 'Race':
        return dict(fuel=[])
    if entry['game'] != 'iracing':
        return _unknown('LMU 경기는 아직 연료 추천을 재생하지 못합니다.')
    folder = entry.get('learned')
    if not folder:
        return _unknown('학습 자료 폴더(--local)를 지정하지 않아 재생하지 않았습니다.')
    source = next((x['files']['timing'] for x in (entry, *entry.get('alternates', ()))
                   if 'timing' in x.get('files', ())), None)
    path = source and telemetry.find(source, entry.get('telemetry'))
    if not path or not timing[1]:
        return _unknown('이 경기의 원본 텔레메트리(.ibt)나 순위 기록이 없어 확인하지 못했습니다.')
    try:
        recording = telemetry.Recording(path)
    except (OSError, ValueError) as exc:
        return _unknown(f'원본 텔레메트리를 읽지 못했습니다({type(exc).__name__}).')
    if recording.kind != 'Race' or not telemetry.matches(recording, timing[0], timing[1]):
        return _unknown('같은 시각의 원본 텔레메트리가 이 경기와 맞지 않습니다.')
    header, ticks = timing
    result = dict(replay_evidence=evidence(recording, folder))
    try:
        result['fuel'] = list(fuel.analyze(recording, header, ticks, entry['run'], folder))
    except Exception as exc:
        # Keep the rest of the race available for inspection, but fail the audit.
        import traceback
        trace = traceback.extract_tb(sys.exc_info()[2])[-1]
        result['fuel'] = [dict(kind='fuel', t=None, status='error', reason='재생이 오류로 끝났습니다.',
                               details=dict(error=type(exc).__name__, location=f'{Path(trace.filename).name}#{trace.lineno}'))]
    return result


def compare(before, after):
    """Changes between two replays of one race with identical inputs."""
    if not before.get('replay_evidence') and not after.get('replay_evidence'):
        return
    if before.get('replay_evidence') != after.get('replay_evidence'):
        yield dict(change='replay_incomparable')
        return

    def results(run):
        return {(r['details'].get('source'), r['details'].get('condition')): r for r in run.get('fuel', ())}

    old, new = results(before), results(after)
    for key in sorted(old.keys() | new.keys(), key=str):
        a, b = old.get(key, {}), new.get(key, {})
        prev, now = (r.get('details', {}).get('recommended_l') for r in (a, b))
        if a.get('status') != b.get('status') or prev != now:
            yield dict(change='replay_changed', kind='fuel', case=key[1], source=key[0],
                       status=b.get('status'), before=prev, now=now)


def failures(run):
    """What today's code did wrong. The notes of an old drive describe an old version."""
    return [r for r in run.get('fuel', ())
            if r['status'] == 'review' and r['details'].get('source') != 'history']


def broken(run):
    return any(r['status'] == 'error' for r in run.get('fuel', ()))
