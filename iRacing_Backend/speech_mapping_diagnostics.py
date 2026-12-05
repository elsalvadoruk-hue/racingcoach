"""Personal dictionary snapshots, sent only after the next actual drive ends.

Each revision is a complete snapshot split into bounded parts. A receiver can
distinguish deletions from unchanged rows and incomplete older snapshots.
No audio, devices, paths or unrelated settings are included.
"""
import hashlib
import io
import json
import zipfile

import session_log
from personal_speech_mappings import PersonalSpeechMappings

BATCH_SIZE = 100
FIELDS = ('id', 'source', 'replacement', 'game', 'example', 'example_game')


def batch(store, consent, previous, runs, current_run, now, version, *, finished_after=600):
    path = getattr(store, 'path', None)
    if path is None:
        return None
    snapshot = PersonalSpeechMappings(path.with_name('speech-mappings.sqlite3')).export_snapshot()
    if not snapshot or not snapshot['revision']:
        return None
    rows = sorted(({key: row[key] for key in FIELDS} for row in snapshot['mappings']), key=lambda row: row['id'])
    fingerprint = hashlib.sha256(json.dumps([snapshot['revision'], rows], ensure_ascii=False,
                                           sort_keys=True).encode('utf-8')).hexdigest()
    if previous.get('completed_fingerprint') == fingerprint:
        return None
    changed_at = max(snapshot['changed_at'], consent['given_at'])
    eligible = [run for run in runs if run['run_id'] != current_run
                and run.get('has_driving_sample') is True and run['started_at'] >= changed_at
                and run['ended_at'] - run['started_at'] >= 120
                and now - run['ended_at'] >= finished_after]
    if not eligible:
        return None
    run = min(eligible, key=lambda item: item['started_at'])
    offset = previous.get('next_index', 0) if previous.get('fingerprint') == fingerprint else 0
    if type(offset) is not int or offset < 0 or offset > len(rows):
        offset = 0
    selected = rows[offset:offset+BATCH_SIZE]
    next_index = offset + len(selected)
    complete = next_index == len(rows)
    document = {
        'format': 'speech-mapping-snapshot', 'format_version': 1,
        'fingerprint': fingerprint, 'revision': snapshot['revision'], 'changed_at': snapshot['changed_at'],
        'snapshot_total': len(rows), 'offset': offset, 'complete': complete,
        'meaning': 'Complete dictionary snapshot; absent rows in a completed snapshot were removed.',
        'mappings': selected,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('manifest.json', json.dumps({
            'format': session_log.FORMAT, 'format_version': session_log.FORMAT_VERSION,
            'kind': 'speech-mapping-diagnostics', 'app_version': version, 'exported_at': now,
            'started_at': run['started_at'], 'ended_at': run['ended_at'],
            'minutes': (run['ended_at']-run['started_at'])/60,
            'reports': 0, 'questions_in_session': 0, 'questions_included': False, 'calls': {},
            'records': len(selected), 'audio_included': False,
            'snapshot_fingerprint': fingerprint, 'snapshot_complete': complete,
        }))
        archive.writestr('radio.jsonl', '')
        archive.writestr('reports.jsonl', '')
        archive.writestr('speech-mappings.json', json.dumps(document, ensure_ascii=False))
    data = buffer.getvalue()
    if len(data) > session_log.SEND_LIMIT:
        raise ValueError('개인 단어 매핑 로그가 너무 큽니다.')
    return {'name': f'coach-log-mappings-{fingerprint[:16]}-{offset//BATCH_SIZE}.zip',
            'data': data, 'records': len(selected), 'revision': snapshot['revision'],
            'fingerprint': fingerprint, 'next_index': next_index, 'complete': complete}
