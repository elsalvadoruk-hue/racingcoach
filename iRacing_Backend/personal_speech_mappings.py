"""Local, explicit user corrections; command execution still uses the pit guards."""
from contextlib import contextmanager
import json
from pathlib import Path
import re
import sqlite3
import time
import unicodedata
import uuid

from local_question_intents import classify, normalize, _EXAMPLE_CLAUSES, _EXPANDED
from local_question_answers import TOPICS
from local_question_language import complete_phonetic_clause, _FORBIDDEN
from local_question_phonetics import _BLOCKED
import pit_voice_commands
import speech_default_mappings as defaults

GAMES = ('both', 'iracing', 'lmu')
_PROTECTED = (
    r'앞차|앞차량|전방차량|앞쪽차', r'뒤차|뒷차|뒤차량|후방차량|뒤쪽차',
    r'선두|일등|1등', r'지난|최근|직전|방금', r'베스트|최고',
    r'어제|지난주|지난경기', r'다음',
)


def _preserves(source, replacement):
    before, after = normalize(source), normalize(replacement)
    return all(not re.search(pattern, before) or re.search(pattern, after)
               for pattern in _PROTECTED)


def _complete(result):
    text, topic = result.get('normalized_text', ''), result.get('topic')
    return bool(topic and (complete_phonetic_clause(text, topic)
                           or normalize(text) in _EXAMPLE_CLAUSES.get(topic, ())
                           or topic in _EXPANDED and _EXPANDED[topic].fullmatch(normalize(text))))


def apply_mappings(text, game, mappings, revision, *, patterns=None):
    baseline = classify(text, game)
    original_command = pit_voice_commands.parse(text)
    if original_command:
        baseline = {**baseline, 'command': original_command,
                    **pit_voice_commands.recognition_fields(original_command, text)}
    if not isinstance(text, str) or not text or len(text) > 500 or len(normalize(text)) > 200:
        return baseline
    raw = unicodedata.normalize('NFKC', text).strip()
    # A game-specific entry wins over a shared entry with the same source.
    if patterns is None:
        patterns = mapping_patterns(mappings, game)
    # A clipped typo such as 교체체취 must not consume only 취 from an
    # already complete 취소 action. A rule naming the whole action can
    # still change it explicitly, just like numeric and unit mappings.
    cancellation_spans = list(re.finditer(r'취\s*소', raw)) if (
        original_command and not original_command.get('error')
        and original_command['id'].startswith('clear')) else []
    matches = []
    for pattern, row in patterns:
        if not defaults.eligible(row, raw):
            continue
        # A source can be a substring of its own corrected spelling (for
        # example 스트랩 -> 베스트랩).  Do not apply it again to text that
        # already contains the replacement; only the actual typo is a match.
        replacement_pattern = re.compile(
            r'\s*'.join(map(re.escape, normalize(row['replacement']))), re.IGNORECASE)
        matches.extend((match.start(), match.end(), row, match.group())
                       for match in pattern.finditer(raw)
                       if not any(replacement.start() <= match.start()
                                  and replacement.end() >= match.end()
                                  for replacement in replacement_pattern.finditer(raw))
                       and not any(match.start() < action.end() and match.end() > action.start()
                                   and not (match.start() <= action.start() and match.end() >= action.end())
                                   for action in cancellation_spans))
    selected, end = [], -1
    for start, stop, row, original in sorted(matches, key=lambda item: (item[0], -(item[1]-item[0]))):
        if start >= end:
            selected.append((start, stop, row, original))
            end = stop
    if not selected:
        return baseline
    matches_meta = [{'from': original, 'to': row['replacement'], 'mapping_id': row['id'],
                     'kind': 'builtin' if row.get('builtin') else 'personal'}
                    for _, _, row, original in selected]
    evidence = {}
    for kind in ('personal', 'builtin'):
        matched = [match for match in matches_meta if match['kind'] == kind]
        if matched:
            evidence[kind+'_mapping'] = {
                ('revision' if kind == 'personal' else 'version'): revision if kind == 'personal' else defaults.VERSION,
                'ids': [match['mapping_id'] for match in matched], 'status': 'withheld', 'matches': matched}
    withheld = {'topic': None, 'reason': 'unsupported', 'candidates': [],
                'normalized_text': raw, 'corrections': [], 'correction_status': 'withheld',
                **evidence,
                'personal_mapping_note': '개인 매핑을 적용할 질문 문맥이 분명하지 않아 보류했습니다.'}
    if baseline.get('input_guidance'):
        withheld.update(input_guidance=baseline['input_guidance'],
                        correction_note=baseline.get('correction_note',''))
    if len(selected) > 2 or len({row['id'] for _, _, row, _ in selected}) != len(selected):
        return withheld
    pieces, changes, end = [], [], 0
    for start, stop, row, original in selected:
        pieces.extend((raw[end:start], row['replacement']))
        changes.append({'from': original, 'to': row['replacement'], 'kind': 'builtin' if row.get('builtin') else 'personal',
                        'mapping_id': row['id'],
                        ('mapping_version' if row.get('builtin') else 'mapping_revision'): defaults.VERSION if row.get('builtin') else revision,
                        'reason': ('사용자가 확인해 기본 보정에 반영한 표현 · 전체 문장 확인'
                                   if row.get('builtin') else '사용자가 등록한 개인 단어 매핑 · 전체 문장 확인')})
        end = stop
    proposed = ''.join(pieces) + raw[end:]
    withheld['mapping_preview_text'] = proposed
    withheld['mapping_matches'] = matches_meta
    if not _preserves(raw, proposed):
        return withheld
    command = pit_voice_commands.parse(proposed)
    if command and not command.get('error'):
        return {'topic': None, 'reason': 'matched', 'candidates': [], 'command': command,
                **pit_voice_commands.recognition_fields(command, proposed),
                'correction_status': 'corrected',
                'corrections': changes + command.get('corrections', []),
                **{key: {**value, 'status': 'applied'} for key, value in evidence.items()}}
    if (_BLOCKED.search(normalize(proposed)) or _FORBIDDEN.search(normalize(proposed))
            or original_command or command):
        return withheld
    result = classify(proposed, game)
    # Do not silently redirect an already explicit supported question.
    if (baseline.get('topic') and baseline['topic'] != result.get('topic')
            and not any(c['kind'] in ('context', 'anticipated_phonetic') for c in baseline.get('corrections', []))):
        return withheld
    if not _complete(result) or result.get('additional_topics'):
        return withheld
    return {**result, 'correction_status': 'corrected',
            'corrections': changes + result.get('corrections', []),
            **{key: {**value, 'status': 'applied'} for key, value in evidence.items()}}


def mapping_patterns(mappings, game):
    eligible = {}
    for row in sorted(mappings, key=lambda row: row['game'] != 'both'):
        if row['game'] in ('both', game):
            eligible[normalize(row['source'])] = row
    return [(re.compile(r'\s*'.join(map(re.escape, key)), re.IGNORECASE), row)
            for key, row in eligible.items()]


class PersonalSpeechMappings:
    def __init__(self, path):
        self.path = Path(path)

    @staticmethod
    def validate(source, replacement, game):
        if game not in GAMES:
            raise ValueError('적용할 게임을 확인하세요.')
        for value in (source, replacement):
            if (not isinstance(value, str) or len(value) > 200
                    or not 1 <= len(normalize(value)) <= 120
                    or re.search(r'[^가-힣a-zA-Z0-9\s.,!?·]', unicodedata.normalize('NFKC', value))):
                raise ValueError('단어·숫자나 짧은 문장을 입력하세요. 정규식은 사용할 수 없습니다.')
        if normalize(source) == normalize(replacement):
            # A same-spelling entry has no effect and usually means the user
            # selected an already-correct word. Keep it out of the dictionary.
            raise ValueError('인식된 표현과 올바른 표현을 다르게 입력하세요.')
        if not _preserves(source, replacement):
            raise ValueError('명시된 앞뒤 차량·질문 시점을 다른 뜻으로 바꿀 수 없습니다.')
        return {'source': unicodedata.normalize('NFKC', source).strip(),
                'replacement': unicodedata.normalize('NFKC', replacement).strip(), 'game': game}

    @contextmanager
    def _write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                db.execute('CREATE TABLE IF NOT EXISTS metadata (id INTEGER PRIMARY KEY, revision INTEGER NOT NULL)')
                db.execute('INSERT OR IGNORE INTO metadata(id,revision) VALUES (1, 0)')
                db.execute('CREATE TABLE IF NOT EXISTS mappings (id TEXT PRIMARY KEY, source TEXT NOT NULL, '
                           'source_key TEXT NOT NULL, replacement TEXT NOT NULL, game TEXT NOT NULL, '
                           'example TEXT NOT NULL, example_game TEXT NOT NULL, updated_at REAL NOT NULL, '
                           'UNIQUE(source_key, game))')
                db.execute('CREATE TABLE IF NOT EXISTS dismissed_history (note_id TEXT PRIMARY KEY)')
                if 'updated_at' not in {row[1] for row in db.execute('PRAGMA table_info(metadata)')}:
                    db.execute('ALTER TABLE metadata ADD COLUMN updated_at REAL NOT NULL DEFAULT 0')
            # Keep a valid empty schema even when the first edit is rejected.
            with db:
                db.execute('BEGIN IMMEDIATE')
                yield db
        finally:
            db.close()

    @staticmethod
    def _snapshot(db):
        return {'revision': db.execute('SELECT revision FROM metadata WHERE id=1').fetchone()[0],
                'mappings': [dict(row) for row in db.execute(
                    'SELECT id,source,replacement,game,example,example_game,updated_at FROM mappings ORDER BY updated_at DESC,id')]}

    def snapshot(self, *, with_history=False):
        if not self.path.exists():
            return {'revision': 0, 'mappings': [], **({'dismissed_ids': []} if with_history else {})}
        db = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute('BEGIN')
            snapshot = self._snapshot(db)
            if with_history:
                # Older private databases are read without migrating on a GET.
                exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dismissed_history'").fetchone()
                snapshot['dismissed_ids'] = [row[0] for row in db.execute('SELECT note_id FROM dismissed_history')] if exists else []
            return snapshot
        finally:
            db.close()

    def dismiss_history(self, note_id):
        # Keep the original note/command receipt for capture idempotency. This
        # only removes the selected record from the personal mapping review.
        with self._write() as db:
            db.execute('INSERT OR IGNORE INTO dismissed_history(note_id) VALUES (?)', (note_id,))

    def classify(self, text, game):
        try:
            snapshot = self.snapshot()
        except (OSError, sqlite3.Error):
            return {'topic': None, 'reason': 'unsupported', 'candidates': [],
                    'normalized_text': text, 'corrections': [], 'correction_status': 'withheld',
                    'personal_mapping_note': '개인 매핑을 읽지 못했습니다. 단어 매핑 관리에서 저장 상태를 확인하세요.'}
        return apply_mappings(text, game, defaults.with_defaults(snapshot['mappings']), snapshot['revision'])

    def export_snapshot(self):
        """One consistent read-only snapshot for the next completed-drive log."""
        if not self.path.exists():
            return None
        db = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute('BEGIN')
            snapshot = self._snapshot(db)
            columns = {row[1] for row in db.execute('PRAGMA table_info(metadata)')}
            updated = db.execute('SELECT updated_at FROM metadata WHERE id=1').fetchone()[0] if 'updated_at' in columns else 0
            return {**snapshot, 'changed_at': max(updated, max((row['updated_at'] for row in snapshot['mappings']), default=0))}
        finally:
            db.close()

    @staticmethod
    def _draft(snapshot, source, replacement, game, example, example_game, mapping_id=None):
        row = PersonalSpeechMappings.validate(source, replacement, game)
        if example_game not in ('iracing', 'lmu') or game not in ('both', example_game):
            raise ValueError('시험할 게임과 적용할 게임을 맞춰 주세요.')
        if not isinstance(example, str) or not 1 <= len(example) <= 500:
            raise ValueError('매핑을 확인할 인식 문장을 입력하세요.')
        draft = {**row, 'id': mapping_id or 'draft'}
        rows = [item for item in snapshot['mappings'] if item['id'] != mapping_id
                and (normalize(item['source']), item['game']) != (normalize(source), game)]
        result = apply_mappings(example, example_game, defaults.with_defaults([*rows, draft]), snapshot['revision'])
        return row, result

    def preview(self, **values):
        snapshot = self.snapshot()
        _, result = self._draft(snapshot, **values)
        return {**result, 'revision': snapshot['revision']}

    def save(self, *, source, replacement, game, example, example_game, revision, mapping_id=None):
        self.validate(source, replacement, game)
        with self._write() as db:
            snapshot = self._snapshot(db)
            if revision != snapshot['revision']:
                raise ValueError('매핑 목록이 변경됐습니다. 목록을 새로고침한 뒤 다시 저장하세요.')
            if mapping_id and not any(row['id'] == mapping_id for row in snapshot['mappings']):
                raise ValueError('수정할 매핑이 없습니다. 목록을 새로고침하세요.')
            if any(normalize(row['source']) == normalize(source) and row['game'] == game and row['id'] != mapping_id
                   for row in snapshot['mappings']):
                raise ValueError('같은 표현이 이미 등록되어 있습니다. 기존 매핑을 수정하세요.')
            row, preview = self._draft(snapshot, source, replacement, game, example, example_game, mapping_id)
            applied = preview.get('personal_mapping', {})
            if applied.get('status') != 'applied' or (mapping_id or 'draft') not in applied.get('ids', []):
                raise ValueError('이 문장은 매핑 후에도 지원 질문이나 피트 명령으로 연결되지 않습니다. 전체 문장을 확인하세요.')
            db.execute('INSERT INTO mappings VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET '
                       'source=excluded.source,source_key=excluded.source_key,replacement=excluded.replacement,'
                       'game=excluded.game,example=excluded.example,example_game=excluded.example_game,updated_at=excluded.updated_at',
                       (mapping_id or uuid.uuid4().hex, row['source'], normalize(row['source']), row['replacement'],
                        game, example, example_game, time.time()))
            db.execute('UPDATE metadata SET revision=revision+1,updated_at=? WHERE id=1', (time.time(),))
            return self._snapshot(db)

    def delete(self, mapping_id, revision):
        with self._write() as db:
            if self._snapshot(db)['revision'] != revision:
                raise ValueError('매핑 목록이 변경됐습니다. 목록을 새로고침한 뒤 다시 삭제하세요.')
            if not db.execute('DELETE FROM mappings WHERE id=?', (mapping_id,)).rowcount:
                raise ValueError('이미 삭제된 매핑입니다. 목록을 새로고침하세요.')
            db.execute('UPDATE metadata SET revision=revision+1,updated_at=? WHERE id=1', (time.time(),))
            return self._snapshot(db)


def speech_history(path, *, search='', unanswered=False, tests=False, all_records=False,
                   unresolved=False, snapshot=None, before_at=None, before_id='', limit=50):
    """Read every page of local speech notes, without telemetry or cloud questions."""
    path = Path(path)
    snapshot = snapshot or {'revision': 0, 'mappings': []}
    dismissed = set(snapshot.get('dismissed_ids', []))
    stats = {'total': 0, 'unresolved': 0, 'resolved_by_mapping': 0,
             'mappings': len(snapshot['mappings']), 'revision': snapshot['revision']}
    empty = {'notes': [], 'next_cursor': None, 'stats': stats}
    if not path.exists():
        return empty
    clauses = ["source='LOCAL_VOICE'", "text<>''", "json_type(context_json,'$.local_question')='object'"]
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        rows = db.execute("SELECT id,created_at,text,reply,json_extract(context_json,'$.game') AS game,"
            "json_extract(context_json,'$.local_question') AS detail FROM voice_notes WHERE "
            + ' AND '.join(clauses) + ' ORDER BY created_at DESC,id DESC')
        notes, evaluated = [], {}
        mappings = defaults.with_defaults(snapshot['mappings'])
        patterns = {game: mapping_patterns(mappings, game) for game in ('iracing', 'lmu', None)}
        for row in rows:
            if row['id'] in dismissed:
                continue
            detail = json.loads(row['detail'])
            game = row['game'] if row['game'] in ('iracing', 'lmu') else None
            key = (row['text'], game)
            if key not in evaluated:
                current = apply_mappings(row['text'], game, mappings, snapshot['revision'],
                                         patterns=patterns[game])
                command = current.get('command')
                # Recognition is independent of execution conditions (game,
                # vehicle connection or command permission). Review never
                # sends a command to the simulator.
                connected = bool(current.get('topic') or (command and not command.get('error')))
                evaluated[key] = {'resolved': connected, 'normalized_text': current.get('normalized_text'),
                        'topic_name': command['name'] if command else TOPICS[current['topic']][1] if current.get('topic') else '',
                        'is_command': bool(command), 'personal_mapping': current.get('personal_mapping'),
                        'builtin_mapping': current.get('builtin_mapping'),
                        'mapping_preview_text': current.get('mapping_preview_text'),
                        'mapping_matches': current.get('mapping_matches')}
            current = evaluated[key]
            stats['total'] += 1
            stats['unresolved'] += not current['resolved']
            stats['resolved_by_mapping'] += bool(current['resolved'] and
                (current['personal_mapping'] or {}).get('status') == 'applied')
            is_test = detail.get('test') is True
            if ((not all_records and is_test != tests) or (unanswered and (is_test or row['reply']))
                    or (unresolved and current['resolved'])
                    or (search and search.casefold() not in (row['text']+' '+row['reply']).casefold())
                    or (before_at is not None and (row['created_at'], row['id']) >= (before_at, before_id))):
                continue
            if len(notes) > limit:
                continue
            notes.append({'id':row['id'], 'created_at':row['created_at'], 'text':row['text'], 'reply':row['reply'],
                'current_recognition': current,
                'context':{'game':row['game'], 'local_question':{
                    **{key:detail.get(key) for key in ('test', 'result', 'topic_name')},
                    'is_command': bool(detail.get('command'))}}})
        cursor = {'at':notes[limit-1]['created_at'], 'id':notes[limit-1]['id']} if len(notes)>limit else None
        return {'notes':notes[:limit], 'next_cursor':cursor, 'stats':stats}
    finally:
        db.close()
