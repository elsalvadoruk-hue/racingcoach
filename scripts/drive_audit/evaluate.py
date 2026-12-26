"""Full-session offline audit and same-input regression comparison."""
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from . import candidate, delivery, expectations, races, road, sources

SCHEMA = 3


def digest(obj):
    raw = json.dumps(obj,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(',',':'))
    return sha256(raw.encode()).hexdigest()


def evaluate(entry):
    game = entry['game']
    result = dict(game=game,run=entry['run'])
    try:
        timing,traffic,events,health,tires,version = sources.load(entry)
        if entry.get('alternates'):
            result['selection'] = entry['selection']
            fingerprint = digest([timing,traffic,events,health,tires])
        elif 'archive' in entry:
            # A change to even the packed telemetry must invalidate a comparison.
            with entry['archive'].open('rb') as stream:
                from hashlib import file_digest
                fingerprint = file_digest(stream, 'sha256').hexdigest()
        else:
            fingerprint = digest([timing,traffic,events,health,tires])
        result['source'] = 'combined' if entry.get('alternates') else ('zip' if 'archive' in entry else 'local')
        result['session'] = entry.get('session') if entry.get('session') in (
            'Race','Practice','Lone Qualify','Open Qualify','Offline Testing','Warmup') else 'unknown'
        result['track'] = re.sub(r'[^\w .()\-]', '',str(entry.get('track') or ''))[:80]
        # Older streams sometimes only identify the race in the run metadata.
        # Never replace an explicit session type from a recorded stream.
        if (result['session']=='Race' and timing[1] and traffic[1]
                and not (timing[0].get('identity') or {}).get('session_type')
                and not timing[0].get('session_type') and not traffic[0].get('session_type')
                and not (traffic[0].get('identity') or {}).get('session_type')):
            traffic = (dict(traffic[0],session_type='Race'),traffic[1])
            fingerprint = digest([fingerprint,'Race'])
            result['session_from_manifest'] = 'archive' in entry
        result['evidence'] = fingerprint
        fields = traffic[0].get('own_fields',[])
        steering = [fields.index(name) for name in ('steering_rad','steering_lock_ratio') if name in fields]
        result['coverage'] = dict(timing=len(timing[1]),traffic=len(traffic[1]),events=len(events),
                                  steering=sum(any(road.number(row['own'][i]) for i in steering) for row in traffic[1]),
                                  health=len(health),tires=len(tires))
        result['versions'] = sorted({s for e in [*health,*events] for s in [
            e.get('backend_version'),e.get('frontend_version'),e.get('frontend_asset')]
            if isinstance(s,str) and re.fullmatch(r'(?:main\.[a-f0-9]+\.js|[0-9.]{3,20})',s)})
        result['feedback'] = dict(Counter(e['status'] for e in events if e.get('status') in
            ('started','completed','failed','expired','muted','cancelled','interrupted','observed')))
        result['delivery'] = delivery.analyze(game,timing,traffic,events,health)
        result['expected'] = expectations.analyze(game,timing,traffic,events,health)
        result['expected'] += road.analyze(game,timing,traffic,events,tires)
        result['simulation'] = candidate.analyze(game,timing,traffic,events,health)
        link(result)
        result.update(races.analyze(entry,result['session'],timing))
        json.dumps(result,allow_nan=False)
        return result
    except Exception as exc:
        import traceback
        trace = traceback.extract_tb(sys.exc_info()[2])[-1]
        return dict(game=game,run=entry['run'],error=type(exc).__name__,
                    location=f'{Path(trace.filename).name}#{trace.lineno}')


def link(run):
    """Pair the independent road screen with the replay without overwriting any historical verdict."""
    slots = defaultdict(list)
    failed = False
    for row in run['simulation']:
        if row['kind']=='simulation' and row['status']=='unknown' and not row['details'].get('rows'):
            failed = True
        if row['t'] is not None:
            slots[row['kind']].append(row)
    for row in sorted(run['expected'],key=lambda x:x['t'] or 0):
        key, t, facts = row['kind'], row['t'], row['details']
        if key == 'tires_ok' or t is None:
            continue
        if failed or not (run['coverage']['timing'] and run['coverage']['traffic']):
            facts['model'] = 'unknown'
            continue
        if key == 'formation':
            # Scoring state can include short gaps. Count only enqueues within this episode.
            upper = facts.get('end_s',t)
            hits = [r for r in slots[key] if r['status']=='candidate' and t <= r['t'] < upper]
            facts.update(model='candidate' if hits else 'not_seen', model_count=len(hits))
            for hit in hits:
                slots[key].remove(hit)
            continue
        if key == 'lap_time':
            match = next((v for v in slots[key] if v['details'].get('lap') == facts.get('lap')
                          and abs(v['details'].get('line_s',v['t'])-t) <= 2),None)
        else:
            upper = facts.get('end_s',t+1.5)
            match = next((v for v in slots[key] if t <= v['t'] < upper),None)
        if match:
            slots[key].remove(match)
            facts.update(model=match['status'],model_t=match['t'])
        else:
            facts.update(model='not_seen')


def opportunities(run):
    # Candidate occurrences are paired by lap or within a bounded time window.
    # Deliberately silent outputs are not independently declared defects.
    for row in run['simulation']:
        if row['status'] in ('candidate','conditional') and road.number(row['t']):
            key = row['kind'] if row['status']=='candidate' else 'conditional_'+row['kind']
            yield key,row['details'].get('lap'),row['t']
    for row in run['expected']:
        if row['kind']=='tires_ok' and row['details'].get('ready_allows_ok') is False:
            yield 'tires_ok_veto',None,row['t'] if road.number(row['t']) else None


def compare(old, current):
    if old.get('schema') != SCHEMA or not old.get('runs') or old.get('errors'):
        raise ValueError('기준 결과가 비어 있거나 형식 또는 입력 오류가 있습니다.')
    prior = {(r['game'],r['run']):r for r in old['runs']}
    if len(prior) != len(old['runs']):
        raise ValueError('기준 결과에 중복 실행이 있습니다.')
    changes = []
    for r in current:
        game,run = r['game'],r['run']
        prev = prior.pop((game,run),None)
        def add(change,**kwargs):
            changes.append(dict(game=game,run=run,change=change,**kwargs))
        if prev is None:
            add('new_run')
            continue
        if ('error' in prev or 'error' in r or not prev.get('evidence') or prev['evidence'] != r.get('evidence')):
            add('incomparable')
            continue
        for change in races.compare(prev,r):
            add(**change)
        slots = defaultdict(list)
        for kind,lap,t in opportunities(r):
            slots[kind,lap].append(t)
        # Reserve exact matches before applying tolerance. An earlier repeated
        # warning must not consume the only surviving warning at its exact time.
        unmatched = []
        for kind,lap,t in opportunities(prev):
            times = slots[kind,lap]
            if t in times:
                times.remove(t)
            else:
                unmatched.append((kind,lap,t))
        # Earliest feasible pairing on each timeline preserves later matches.
        for times in slots.values():
            times.sort(key=lambda t: (t is None, t))
        for kind,lap,t in sorted(unmatched,key=lambda row: (row[2] is None, row[2])):
            times = slots[kind,lap]
            near = next((i for i,now in enumerate(times) if now is not None and t is not None
                         and abs(now-t) <= (2 if kind=='lap_time' else .6)),None)
            if near is None:
                add('lost',kind=kind,lap=lap,t=t)
            else:
                now = times.pop(near)
                if kind == 'lap_time' and now-t >= .25:
                    add('later',kind=kind,lap=lap,t=t,now=now)
        for (kind,lap),times in slots.items():
            for t in times:
                add('added',kind=kind,lap=lap,t=t)
        for section in ('delivery','expected','simulation'):
            def signals(item):
                counts = Counter()
                for x in item[section]:
                    if x['status'] not in ('review','conflict','unknown'):
                        continue
                    details = x['details']
                    key = x['kind'],x['status'],x['t'],details.get('trigger'),details.get('category')
                    counts[key] += details.get('count',1)
                return counts
            before,after = signals(prev),signals(r)
            for change,delta in [('new_signal',after-before),('removed_signal',before-after)]:
                for (kind,status,t,trigger,category),count in delta.items():
                    add(change,kind=kind,status=status,t=t,count=count,trigger=trigger,category=category)
    changes.extend(dict(game=g,run=u,change='missing_run') for g,u in prior)
    return changes


def exit_code(report):
    if report['errors'] or not report['runs'] or any('error' in r or races.broken(r) for r in report['runs']):
        return 2
    if any(x['change'] not in ('new_run','replay_incomparable') for x in report['changes']):
        return 1
    if any(races.failures(r) for r in report['runs']):
        return 1
    return 0

