"""Read one complete run at a time. Never extract ZIPs or access question/report files."""
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from hashlib import sha256
import gzip
import json
import lzma
from pathlib import Path
import re
import sqlite3
from zipfile import ZipFile

GAMES = ('iracing', 'lmu')
ROOT = Path(__file__).resolve().parents[2]
LIMIT = 128 * 1024**2


def identity(run, game):
    if game not in GAMES or not re.fullmatch(r'[a-fA-F0-9]{8}-(?:[a-fA-F0-9]{4}-){3}[a-fA-F0-9]{12}', run or ''):
        raise ValueError('invalid run identity')
    return game, run


def _stamp(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size


@contextmanager
def database(path):
    path = path.resolve(strict=True)
    wal, shm, journal = (Path(str(path) + suffix) for suffix in ('-wal', '-shm', '-journal'))
    before = _stamp(path), _stamp(wal), _stamp(journal)
    if before[2] and before[2][-1]:
        raise ValueError('pending database journal')
    active = bool(before[1] and before[1][-1])
    if active and not shm.is_file():
        raise ValueError('WAL without shared memory')
    # A plain read-only connection can create sidecars even on a closed WAL database.
    uri = path.as_uri() + '?mode=ro' + ('' if active else '&immutable=1')
    with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db:
        db.execute('pragma query_only=1')
        db.execute('pragma trusted_schema=off')
        yield db
    if not active and before != (_stamp(path), _stamp(wal), _stamp(journal)):
        raise ValueError('database changed during immutable read')


def member(z, name):
    if z.getinfo(name).file_size > LIMIT:
        raise ValueError('oversized member')
    return z.read(name)


def _error(path, exc):
    return dict(input=sha256(str(path).encode()).hexdigest()[:12], error=type(exc).__name__)


def _check_identity(data, run, game):
    if data.get('run_id', run) != run or data.get('game', game) != game:
        raise ValueError('foreign source')


def local_runs(folder, counts, errors=None):
    files = defaultdict(dict)
    info = {}
    for kind in ('traffic', 'timing'):
        for path in sorted((folder / (kind + '-logs')).glob('*.jsonl.gz')):
            try:
                with gzip.open(path, 'rb') as stream:
                    head = json.loads(stream.readline(1024 * 1024))
                meta = head.get('identity') or head
                key = identity(head['run_id'], meta.get('game'))
                validate((head, []), kind, key[1], key[0])
                if kind in files[key]:
                    raise ValueError('duplicate local log')
            except Exception as exc:
                if errors is None:
                    raise
                errors.append(_error(path, exc))
                continue
            files[key][kind] = path
            info.setdefault(key, {}).update(meta)
    store = folder / 'iracing_tuner.sqlite3'
    unassigned = set()
    if store.is_file():
        with database(store) as db:
            db.execute('begin')
            for run, raw in db.execute('select run_id, identity_json from session_health'):
                try:
                    meta = json.loads(raw)
                    key = identity(run, meta.get('game'))
                    info[key] = meta
                except (ValueError,TypeError,AttributeError) as exc:
                    if errors is None:
                        raise
                    errors.append(_error((store,run),exc))
            broken = db.execute("""select count(*) from radio_delivery
                                   where run_id is not null and run_id != ''
                                   and not coalesce(json_valid(event_json),0)""").fetchone()[0]
            if broken:
                if errors is None:
                    raise ValueError('invalid radio JSON')
                errors.append(dict(_error(store,ValueError()),rows=broken))
            for run, game, session in db.execute(
                    """select distinct run_id,json_extract(event_json,'$.session.game'),
                    json_extract(event_json,'$.session.session_type') from radio_delivery
                    where run_id is not null and run_id != '' and json_valid(event_json)"""):
                if game in GAMES:
                    info.setdefault(identity(run, game), dict(session_type=session))
                else:
                    unassigned.add(run)
    games_per_run = Counter(run for _, run in info)
    counts['unassigned_local'] = sum(games_per_run[run] != 1 for run in unassigned)
    for key, meta in info.items():
        yield dict(game=key[0], run=key[1], session=meta.get('session_type'), local=folder,
                   ambiguous=games_per_run[key[1]] > 1, files=files[key],
                   track=meta.get('track_name') or meta.get('track'))


def _reduced(entry, kinds):
    # Discovery runs before log_pack is on the import path. Inspect only overlapping streams.
    with ZipFile(entry['archive']) as z:
        for kind in kinds:
            name = kind + '.packed.xz'
            if name not in z.namelist():
                continue
            doc = json.loads(expanded(member(z, name)).partition(b'\n')[0])
            head = doc['header'] if doc.get('format') == 'iracing-coach-packed-log' else doc
            validate((head, []), kind, entry['run'], entry['game'])
            selection = head.get('export_selection')
            if (selection is not None and selection.get('complete_history') is not True
                    and selection.get('omitted_rows') != 0):
                return True
    return False


def discover(inputs, local=None):
    files = sorted({p.resolve() for item in inputs
                    for p in (item.rglob('*.zip') if item.is_dir() else [item])})
    counts = Counter(zip_files=len(files))
    errors, chosen = [], {}
    alternatives = defaultdict(list)
    for path in files:
        try:
            with ZipFile(path) as z:
                names = set(z.namelist())
                if len(names) != len(z.namelist()):
                    raise ValueError('duplicate archive entry')
                m = json.loads(member(z, 'manifest.json'))
                if m.get('kind') in ('local-speech-diagnostics', 'speech-mapping-diagnostics'):
                    counts['excluded_diagnostics'] += 1
                    continue
                if m.get('format') != 'iracing-coach-log' or m.get('format_version') != 1:
                    raise ValueError('unsupported format')
                key = identity(m.get('run_id'), m.get('game'))
                rank = (sum(n in names for n in ('traffic.packed.xz','timing.packed.xz')),
                        z.getinfo('radio.jsonl').file_size, len(names))
                if key in chosen:
                    counts['duplicate_zip'] += 1
                    if chosen[key]['rank'] >= rank:
                        alternatives[key].append(dict(game=key[0],run=key[1],archive=path))
                        continue
                    alternatives[key].append(chosen[key])
                chosen[key] = dict(game=key[0], run=key[1], session=m.get('session_type'), track=m.get('track'),
                                   archive=path, rank=rank)
        except Exception as exc:
            errors.append(_error(path, exc))
    if local:
        if not local.is_dir() or not any((local / k).exists() for k in ('traffic-logs','timing-logs','iracing_tuner.sqlite3')):
            raise ValueError('invalid local data directory')
        try:
            local_entries = list(local_runs(local, counts, errors))
        except (OSError,sqlite3.Error,ValueError,TypeError) as exc:
            errors.append(_error(local,exc))
            local_entries = []
        for entry in local_entries:
            key = entry['game'], entry['run']
            # Prefer sealed snapshots unless the exporter trimmed an available local stream.
            if key in chosen and chosen[key]['rank'][0] >= len(entry['files']):
                try:
                    if not _reduced(chosen[key], entry['files']):
                        counts['duplicate_local'] += 1
                        alternatives[key].append(entry)
                        continue
                except Exception as exc:
                    errors.append(_error(chosen[key]['archive'], exc))
            if key in chosen:
                counts['duplicate_zip'] += 1
                alternatives[key].append(chosen[key])
            chosen[key] = entry
    for key, others in alternatives.items():
        chosen[key]['alternates'] = others
    return list(chosen.values()), counts, errors


def automatic(event, run, game):
    if event.get('run_id') != run or (event.get('session') or {}).get('game') not in (None, '', game):
        raise ValueError('foreign radio')
    if event.get('button_request') or event.get('key') == 'answer' or not re.fullmatch('[a-zA-Z0-9_]{1,100}', event.get('key') or ''):
        return None
    return {k: event[k] for k in (
        'key','event_id','run_id','status','engineer','at','recorded_at','session_time','lap_number','reason',
        'feedback_context','waiting','connection','playback','observation','diagnostics_dropped','diagnostics_unconfirmed',
        'frontend_version','frontend_asset','backend_version','lap_delivery_key','dropped_parts') if k in event}


def expanded(data):
    decoder = lzma.LZMADecompressor(memlimit=256 * 1024**2)
    raw = decoder.decompress(data, max_length=LIMIT)
    if not decoder.eof or decoder.unused_data:
        raise ValueError('invalid xz')
    return raw


def unpack(data):
    import log_pack
    raw = expanded(data)
    if raw.startswith(b'{"format":"iracing-coach-packed-log"'):
        packed = json.loads(raw)
        if packed['version'] != 1 or not 0 <= packed['rows'] <= 1000000:
            raise ValueError('bad packed log')
        return log_pack._decode(packed)
    header, *rows = map(json.loads, raw.splitlines())
    return header, rows


def validate(pair, kind, run, game):
    head, rows = pair
    if not head and not rows:
        return
    _check_identity(head, run, game)
    _check_identity(head.get('identity') or {}, run, game)
    if head.get('run_id') != run or head.get('format') != 'iracing-coach-' + kind:
        raise ValueError('foreign track data')
    if any(not 0 <= row['t'] < 1e8 or (i and row['t'] <= rows[i-1]['t']) for i,row in enumerate(rows)):
        raise ValueError('nonmonotonic time')


def _health(document, run, game):
    _check_identity(document, run, game)
    _check_identity(document.get('identity') or {}, run, game)
    return document['samples']


def _load_one(entry):
    run, game = entry['run'], entry['game']
    pair = {kind: ({}, []) for kind in ('timing','traffic')}
    events, health, tires = [], [], []
    version = None
    if 'archive' in entry:
        with ZipFile(entry['archive']) as z:
            m = json.loads(member(z,'manifest.json'))
            if identity(m['run_id'], m['game']) != (game,run):
                raise ValueError('archive changed')
            version = m.get('app_version')
            if z.getinfo('radio.jsonl').file_size > LIMIT:
                raise ValueError('oversized radio')
            for line in z.open('radio.jsonl'):
                if line.strip() and (row := automatic(json.loads(line),run,game)):
                    events.append(row)
            if 'session-health.json' in z.namelist():
                h = json.loads(member(z,'session-health.json'))
                health = _health(h, run, game)
            for kind in pair:
                name = kind + '.packed.xz'
                if name in z.namelist():
                    pair[kind] = unpack(member(z,name))
            if 'tires.json.xz' in z.namelist():
                record = json.loads(expanded(member(z,'tires.json.xz')))
                if record.get('run_id') != run or record.get('game') != game:
                    raise ValueError('foreign tires')
                tires = record['observations']
    else:
        folder = entry['local']
        import log_pack
        for kind,path in entry['files'].items():
            pair[kind] = log_pack.read_lines(path)
        store = folder / 'iracing_tuner.sqlite3'
        if store.is_file():
            with database(store) as db:
                db.execute('begin')
                for meta, raw in db.execute('select identity_json, health_json from session_health where run_id=?', (run,)):
                    source = json.loads(meta)
                    if source.get('game') == game:
                        _check_identity(source, run, game)
                        health = _health(json.loads(raw), run, game)
                for created, raw in db.execute('select created_at, event_json from radio_delivery where run_id=? and json_valid(event_json) order by id', (run,)):
                    event = json.loads(raw)
                    event_game = (event.get('session') or {}).get('game')
                    if event_game != game and (event_game or entry.get('ambiguous')):
                        continue
                    event['recorded_at'] = created
                    if row := automatic(event,run,game):
                        events.append(row)
        store = folder / 'overlay' / game / 'tires-history.sqlite3'
        if store.is_file():
            with database(store) as db:
                tires = [dict(recorded_at=t,data=json.loads(raw)) for t,raw in db.execute(
                    'select created,data from tire_observations where coach_run=? order by created',(run,))]
    for kind, values in pair.items():
        validate(values,kind,run,game)
    if any(r.get('data',{}).get('game',game) != game for r in tires):
        raise ValueError('foreign tire data')
    for sample in health:
        _check_identity(sample, run, game)
        pipeline = sample.get('pipeline') or {}
        if pipeline.get('run_id',run) != run or pipeline.get('game',game) != game:
            raise ValueError('foreign health pipeline')
    return pair['timing'],pair['traffic'],events,health,tires,version



def _quality(i, data):
    if i < 2:
        head, rows = data
        selection = head.get('export_selection') or {}
        reduced = selection.get('complete_history') is not True and selection.get('omitted_rows',1) != 0
        return bool(rows), not (selection and reduced), len(rows)
    if i == 4:
        return len(data), sum(bool(row.get('data',{}).get('source_ok')) for row in data)
    return len(data),


def load(entry):
    # Choose whole streams from the same validated game and run. Never splice timelines.
    best = list(_load_one(entry))
    if not entry.get('alternates'):
        return tuple(best)
    names = ('timing','traffic','events','health','tires')
    selected = [0] * len(names)
    sizes = []
    for j, source in enumerate([entry, *entry['alternates']]):
        if (source['game'],source['run']) != (entry['game'],entry['run']):
            raise ValueError('foreign duplicate')
        streams = _load_one(source) if j else best
        counts = {}
        for i, name in enumerate(names):
            data = streams[i]
            counts[name] = len(data[1]) if i < 2 else len(data)
            if j and _quality(i,data) > _quality(i,best[i]):
                best[i] = data
                selected[i] = j
        sizes.append(dict(source='zip' if 'archive' in source else 'local', **counts))
    entry['selection'] = dict(inputs=sizes, chosen=dict(zip(names,selected)))
    return tuple(best)
