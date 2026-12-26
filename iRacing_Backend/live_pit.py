"""Pit stops as measured: what a stop costs on each track, and whether new tyres are worth it.

Everything here comes from stops that were actually driven (the history seeded by
scripts/learn_pit_history.py and the stops of the session in progress):

- transit loss per track: the time a stop costs besides standing in the stall
  (slowing for the entry, the pit lane, getting back up to speed);
- fuelling rate and tread wear per lap, per car and track;
- how long tyres take, and what a cold set costs on the laps after the stop.

The tyre advice is one short sentence. In a long race it weighs, in seconds, what a change
costs at this stop against what a worn set may lose over the next stint, both from the
driver's own records; a set is never asked to do a third stint.
"""
import hashlib
import json
import math
import statistics
import threading
from collections import deque
from pathlib import Path

# Measured in the driver's own races (BMW M4 GT3, McLaren 720S GT3; 33 stops). First values, not laws.
TYRE_STALL_S = 21.          # stall time when four tyres are changed and fuelling is shorter (tyres done at 16 s, car released at 21)
SEQUENTIAL_EXTRA_S = 21.4   # extra standing time where tyres only start after fuelling (seven stops, all 21.3-21.6 s)
COLD_TYRE_S = 4.            # a new set against a fuel-only stop: about 3.4 s on the out-lap and the rest on the first flying laps
RELEASE_S = 1.5             # combined preparation and release until this layout has a clean fuel-only stop
SAFE_WORN_PCT = 36.         # most tread worn in any recorded stint; lap time did not fall off up to here
WORN_PACE_PCT = .0135       # lap time lost per percent of tread worn, as percent of a lap: the unfavourable end of the
                            # measurement over 801 clean laps (-0.0003 +/- 0.0069; the best estimate is no loss at all)
SPRINT_S = 3600.            # shorter races: one stop, tyres stay on (the driver's rule, backed by 13 fuel-only stops)
# Finish/white, caution/red, black, disqualification, furled, repair and invalid score.
# The 0x40000 service permission is present even on ordinary green laps.
ENTRY_HOLD_FLAGS = 0xC11B | 0x10000 | 0x20000 | 0x80000 | 0x100000 | 0x200000
FASTEST_FUEL_LPS = 2.75     # fastest observed GT3 fill rounded up; an estimate, never a measured pump
# iRacing CarID is available even in timing records without CarPath. Limit
# the first-use estimate to models with verified sprint fuel-only stops.
SPRINT_GT3 = {'132': 'bmwm4gt3', '188': 'mclaren720sgt3', '220': 'lamborghinitemerariogt3'}


def finite(value):
    if type(value) is int and value.bit_length() > 1023:
        return None
    return value if type(value) in (int, float) and math.isfinite(value) else None


def clear_entry_flags(snapshot, race):
    """Either the faster telemetry or the latest scoring row can veto a reduction."""
    for value in (snapshot.get('session_flags'), race.get('flags')):
        if finite(value) is None or value < 0 or int(value) != value or int(value) & ENTRY_HOLD_FLAGS:
            return False
    return True


def _entry_race(identity):
    """Le Mans full course only. A reconnect is not an independent measurement."""
    session = str(identity.get('subsession_id') or '').strip()
    if (identity.get('game') == 'iracing' and str(identity.get('track_id')) == '268'
            and identity.get('track_path') == 'lemans full'
            and str(identity.get('car_id') or '').isdecimal() and str(identity['car_id']).strip('0')
            and session.isascii() and session.isdecimal() and session.strip('0')):
        return hashlib.sha256(session.lstrip('0').encode()).hexdigest()[:16]


def _entry_profile(key):
    """Reuse the local driver/car/layout digest without saving an account number."""
    if isinstance(key, str) and len(key) == 64 and all(c in '0123456789abcdef' for c in key):
        return key[:16]


def _entry_sample(item):
    if not isinstance(item, dict):
        return None
    gate, litres = finite(item.get('entry_pct')), finite(item.get('litres'))
    if gate and .98 <= gate < .999 and litres and .005 <= litres <= .25:
        return dict(entry_pct=gate, litres=litres)


def _flow_history(row):
    """A legacy entry may have only a rate. Never invent a measured delay."""
    values = row.get('fuel_rate_lps_samples')
    if isinstance(values, list) and values:
        return [rate for rate in values[-10:] if finite(rate) is not None and .2 <= rate <= 6.]
    rate = finite(row.get('fuel_rate_lps'))
    return [rate] if rate is not None and .2 <= rate <= 6. else []


def _timing(row, rate=None):
    """Keep only measured litres/seconds and bounded fuel-only delays."""
    if not isinstance(row, dict):
        return None
    seconds, gain = finite(row.get('flow_s')), finite(row.get('gain_l'))
    if (seconds is None or gain is None or not 5 <= seconds <= 600 or not 5 <= gain <= 500
            or not .2 <= gain/seconds <= 6. or rate is not None and abs(gain/seconds-rate) > .001):
        return None
    result = dict(flow_s=seconds, gain_l=gain)
    duration = finite(row.get('race_duration_s'))
    if duration is not None and 0 < duration <= 86400:
        result['race_duration_s'] = duration
    before, after = finite(row.get('before_s')), finite(row.get('after_s'))
    if (before is not None and after is not None and 0 <= before <= 2 and 0 <= after <= 2.5
            and before + after <= 3.5):
        result.update(before_s=before, after_s=after)
    return result


def _sprint_samples(row, rates):
    """Drop known endurance fills only when each rate has a matching visit.

    A v1 writer may have advanced the pump log without the timing log.
    Unmatched or undated rates must still veto a contradictory transfer.
    """
    rows = row.get('fuel_timing_samples')
    if not isinstance(rows, list) or len(rows) != len(rates):
        return rates
    keep = []
    for rate, visit in zip(rates, rows):
        timing = _timing(visit, rate)
        if not timing:
            return rates
        if timing.get('race_duration_s', 0) < SPRINT_S:
            keep.append(rate)
    return keep


def _race_fuel(rates, timings, race_s):
    """Select the duration class without mutating either bounded v1 log."""
    # Legacy writers can append rates without timing details. Match a
    # visit to at most one still-retained rate, never by row index alone.
    undated, unknown_times, matches = list(rates), [], []
    for visit in reversed(timings):
        rate = visit['gain_l'] / visit['flow_s']
        index = next((i for i in reversed(range(len(undated))) if abs(undated[i]-rate) <= .001), None)
        if index is None:
            continue
        value = undated.pop(index)
        duration = visit.get('race_duration_s')
        if duration is None:
            unknown_times.append((value, visit))
        elif (duration < SPRINT_S) == (race_s < SPRINT_S):
            matches.append((value, visit))
    if matches:
        return [v for v, _ in reversed(matches)], [t for _, t in reversed(matches)]
    # Undated records keep old installations useful. A known different
    # rule cannot supply even the pre/post-fuelling delay.
    return undated + [v for v, _ in reversed(unknown_times)], [t for _, t in reversed(unknown_times)]


def _course_fuel(row, race_s=None):
    """Read v1 in memory only. Recent pump and wait histories are independent."""
    rates = _flow_history(row)
    if not rates:
        return {}
    rows = row.get('fuel_timing_samples')
    timings = [t for item in rows[-10:] if (t := _timing(item))] if isinstance(rows, list) else []
    if finite(race_s) is not None and 0 < race_s <= 86400 and timings:
        rates, timings = _race_fuel(rates, timings, race_s)
        if not rates:
            return {}
    waits = [t['before_s'] + t['after_s'] for t in timings if 'before_s' in t]
    # Older clients know only litres/second. Take the median in seconds
    # per litre so that even-sized histories price a fixed order correctly.
    result = dict(fuel_rate_lps_samples=rates, fuel_rate_lps=round(statistics.median(rates), 3),
                  fuel_seconds_per_litre=round(statistics.median(1/r for r in rates), 6),
                  fuel_timing_samples=timings, fuel_wait_samples=len(waits))
    if waits:
        result['fuel_wait_s'] = round(statistics.median(waits), 3)
    return result


class PitKnowledge:
    """Per-track and per-car pit facts, kept in one small JSON file beside the database."""
    VERSION = 1

    def __init__(self, path=None):
        self.path, self.lock, self.data = Path(path) if path else None, threading.Lock(), None
        self._background = False
        self._protect_file = False
        self._writer = None
        self._revision = self.saved_revision = self.save_failures = 0
        self._rate_cache = None
        self.releases = lambda track_id, track_config: ()   # other ids of the same circuit, newest first

    def enable_background(self):
        """Load before the reader starts. No idle thread or import-time I/O."""
        with self.lock:
            self._load()
            self._background = True

    def _load(self):
        if self.data is None:
            try:
                found = json.loads(self.path.read_text(encoding='utf-8')) if self.path else {'version': self.VERSION}
                if (not isinstance(found, dict) or found.get('version') != self.VERSION
                        or any(not isinstance(found.get(k, {}), dict) for k in ('tracks', 'cars', 'series'))):
                    raise ValueError('Unsupported pit knowledge format')
                self.data = found
            except FileNotFoundError:
                self.data = {}
            except (OSError, ValueError, RecursionError):
                # Keep learning in memory only. Never replace unread history
                # with a partial session or retry file reads on the live reader.
                self._protect_file = True
                self.data = {}
            self.data.setdefault('version', self.VERSION)
            self.data.setdefault('tracks', {})
            self.data.setdefault('cars', {})
            self.data.setdefault('series', {})
        return self.data

    def _save(self, data):
        if not self.path:
            return
        self._revision += 1
        if self._protect_file:
            self.save_failures += 1
            return
        if self._background:
            self._start_writer()
            return
        try:
            self._write(data)
            self.saved_revision = self._revision
        except OSError:
            self.save_failures += 1

    def _write(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        temporary.replace(self.path)

    def _start_writer(self):
        # Called under self.lock. The current revision is the only pending work.
        if self._writer is None:
            try:
                self._writer = threading.Thread(target=self._drain, name='pit-knowledge', daemon=True)
                self._writer.start()
            except (RuntimeError, OSError):
                self._writer = None
                self.save_failures += 1

    def _drain(self):
        while True:
            with self.lock:
                revision = self._revision
                # Mutations replace entire entries and their sample lists, so a
                # shallow copy of each index freezes this revision for JSON.
                snapshot = {k: v.copy() if isinstance(v, dict) else v for k, v in self.data.items()}
            try:
                self._write(snapshot)
            except Exception:
                # Never strand the worker slot on a serialization or I/O error.
                success = False
            else:
                success = True
            with self.lock:
                if success:
                    self.saved_revision = revision
                else:
                    self.save_failures += 1
                if self._revision == revision:
                    # Leave failures dirty for the next change or explicit flush.
                    self._writer = None
                    return

    def flush(self, timeout=1.):
        """Bounded shutdown barrier, called outside the live lock."""
        with self.lock:
            if self._background and not self._protect_file and self.saved_revision != self._revision:
                self._start_writer()
            writer = self._writer
        if writer is not None:
            writer.join(timeout=timeout)
        with self.lock:
            return self.saved_revision == self._revision

    def writer_alive(self):
        with self.lock:
            return self._writer is not None and self._writer.is_alive()

    def series_rule(self, series_id):
        """The tyre-change rule last measured for an official series ('CONCURRENT'/'SEQUENTIAL'), or None."""
        key = str(series_id or '').strip()
        if not key or key == '0':
            return None
        with self.lock:
            return (self._load()['series'].get(key) or {}).get('pit_rule')

    def remember_series_rule(self, series_id, rule, source_file=None, stops=0):
        """Keep the rule a drive file showed for its series (pit_service.detect). The latest file wins:
        a series can change its rule from one season to the next."""
        key = str(series_id or '').strip()
        if not key or key == '0' or rule not in ('CONCURRENT', 'SEQUENTIAL'):
            return False
        with self.lock:
            data = self._load()
            entry = dict(data['series'].get(key) or {})
            seen = [item for item in (entry.get('seen') or []) if item.get('file') != source_file][-4:]
            seen.append({'file': source_file, 'pit_rule': rule, 'stops': int(stops)})
            changed = entry.get('pit_rule') != rule or entry.get('seen') != seen
            entry.update({'pit_rule': rule, 'seen': seen})
            if changed:
                data['series'][key] = entry
                self._save(data)
            return changed

    @staticmethod
    def track_key(identity):
        track = str(identity.get('track_id') or '').strip()
        return f"{track}|{identity.get('track_config') or ''}" if track else None

    @staticmethod
    def car_key(identity):
        car, track = str(identity.get('car_id') or '').strip(), PitKnowledge.track_key(identity)
        return f'{car}|{track}' if car and track else None

    def _seen(self, group, key_of, identity, measured):
        """This course's own record, or the one kept under an earlier id of exactly the same circuit.

        iRacing gives a rescanned track a new id. Its pit lane did not get any longer, but a first race there
        lost 30 s to a 20 s guess. Read only: what is learned here is saved under the new id."""
        rows = self._load()[group]
        row = rows.get(key_of(identity))
        if isinstance(row, dict) and any(row.get(k) for k in measured) or identity.get('game', 'iracing') != 'iracing':
            return row
        for other in self.releases(identity.get('track_id'), identity.get('track_config')):
            old = rows.get(key_of(dict(identity, track_id=other)))
            if isinstance(old, dict) and any(old.get(k) for k in measured):
                return {**old, **row} if isinstance(row, dict) else old
        return row

    def track(self, identity):
        with self.lock:
            row = self._seen('tracks', self.track_key, identity, ('transit_loss_s_samples', 'transit_loss_s'))
            if not isinstance(row, dict):
                return {}
            track = dict(row)
            samples = track.pop('transit_loss_s_samples', None)
            stored = finite(track.pop('transit_loss_s', None))
            if isinstance(samples, list) and samples:
                good = [s for s in samples[-10:] if finite(s) is not None and 5 <= s <= 120]
                if good:
                    track.update(transit_loss_s=round(statistics.median(good), 3), transit_loss_s_samples=good)
            elif stored is not None and 5 <= stored <= 120:
                track['transit_loss_s'] = stored
            evidence = track.pop('transit_evidence', None)
            if isinstance(evidence, list):
                track['transit_evidence'] = [e for e in evidence[-10:] if isinstance(e, dict)]
            return track

    def car(self, identity, *, race_s=None):
        with self.lock:
            row = self._seen('cars', self.car_key, identity, ('fuel_rate_lps_samples', 'fuel_rate_lps'))
            if not isinstance(row, dict):
                return {}
            car = {k:v for k,v in row.items() if not k.startswith('fuel_')}
            car.update(_course_fuel(row, race_s))
            return car

    def entry_fuel(self, identity, race, profile):
        """Never transfer a pit path across releases, layouts, cars or race types."""
        current, driver = _entry_race(identity), _entry_profile(profile)
        box, length = finite(race.get('pit_box_pct')), finite(race.get('track_length_m'))
        duration = finite(race.get('session_duration_s'))
        if (not current or not driver or not box or not .002 <= box <= .03 or not length or not 13000 <= length <= 14000
                or race.get('game') != 'iracing' or race.get('pit_speed_limit_kph') != 60
                or str(race.get('session_type')).lower() != 'race' or not duration or not 0 < duration < SPRINT_S):
            return None
        with self.lock:
            car = self._load()['cars'].get(self.car_key(identity))
            rows = car.get('fuel_entry_samples') if isinstance(car, dict) and not self._protect_file else None
        if not isinstance(rows, list):
            return None
        sessions, costs, gates = set(), [], []
        for row in rows[-10:]:
            segment = _entry_sample(row)
            key = row.get('race') if segment else None
            if not isinstance(key, str) or len(key) != 16 or any(c not in '0123456789abcdef' for c in key):
                return None
            if key != current and row.get('profile') == driver:
                sessions.add(key)
                costs.append(segment['litres'])
                gates.append(segment['entry_pct'])
        # Three separate races, not three visits. Keep the highest consumption and
        # an additional allowance above the observed spread, never the average.
        if len(sessions) >= 3 and (max(gates)-min(gates))*length <= 5 and max(costs)-min(costs) <= .02:
            return dict(races=len(sessions), gate=max(gates), litres=max(costs)+.05)

    def other_course_rate(self, identity):
        """Only pump flow can transfer. Keep the local track entry unmodified."""
        key = self.car_key(identity)
        if not key or identity.get('game') != 'iracing':
            return None
        car, track, _ = key.split('|', 2)
        if not car.isdecimal() or not track.isdecimal() or car == '0' or track == '0':
            return None
        with self.lock:
            # The HUD and pit wall poll the same car repeatedly. Revisit the
            # bounded per-course histories only on a car change or new fill.
            if self._rate_cache is None or self._rate_cache[0] != key:
                self._rate_cache = key, self._transferable_rate(self._load()['cars'], car, key)
            return self._rate_cache[1]

    @classmethod
    def _transferable_rate(cls, cars, car, current):
        """A different car can veto a transfer, never supply our rate.

        Some events use a markedly different pump. Compare each car on
        this exact layout with its own observations elsewhere. In particular
        a slower car on every track is not evidence of a local restriction.
        """
        result = cls._consistent_rate(cars, car, current)
        if not result:
            return None
        course = current.split('|', 1)[1]
        peers = {}
        for key, row in cars.items():
            other, _, layout = key.partition('|')
            if (layout == course and other != car and other.isdecimal() and other != '0'
                    and isinstance(row, dict) and (local := _flow_history(row))):
                peers[other] = local
        if peers:
            elsewhere = {other: {} for other in peers}
            track = course.partition('|')[0]
            for key, row in cars.items():
                other, _, layout = key.partition('|')
                if other in peers and layout.partition('|')[0] != track:
                    elsewhere[other][key] = row
            for other, local in peers.items():
                normal = cls._consistent_rate(elsewhere[other], other, other + '|' + course)
                if normal and any(abs(rate - normal[0]) > .03 * normal[0] for rate in local):
                    return None
        return result

    @staticmethod
    def _consistent_rate(cars, car, current):
        track = current.split('|', 2)[1]
        rates, nearby, tracks = [], [], set()
        for key, row in cars.items():
            if not key.startswith(car + '|') or key == current or not isinstance(row, dict):
                continue
            parts = key.split('|', 2)
            if len(parts) != 3 or not parts[1].isdecimal() or parts[1] == '0':
                continue
            samples = row.get('fuel_rate_lps_samples')
            if not samples:
                continue
            if (not isinstance(samples, list) or len(samples) > 10
                    or any(finite(v) is None or not .2 <= v <= 6. for v in samples)):
                return None
            if parts[1] == track:
                # An alternate layout here can show a conflicting rule but
                # cannot count as an independent track or price our fill.
                nearby.extend(samples)
            elif remote := _sprint_samples(row, samples):
                rates.extend(remote)
                tracks.add(parts[1])
        if len(tracks) < 2 or len(rates) < 3:
            return None
        rate = statistics.median(rates)
        # Reject mixed service rules rather than picking the largest cluster.
        observed = rates + nearby
        if max(observed) - min(observed) > .03 * rate:
            return None
        return 1. / statistics.median(1. / v for v in rates), len(rates)

    def typical_rate(self, identity):
        """(L/s, courses) for a sprint in a car or at a course without its own record, or None.

        2026-12-23: a first race in a new car priced its stop without the time at the pump. The
        finish came out a lap too long and 33 L were advised where 28 L were enough. An estimate from
        other visits is wrong by a second or so; leaving the pump out is wrong by a dozen."""
        key = self.car_key(identity)
        if not key or identity.get('game') != 'iracing':
            return None
        car, course = key.split('|', 1)
        with self.lock:
            found, local, own = [], [], []
            for other, row in self._load()['cars'].items():
                name, _, layout = other.partition('|')
                # LMU keeps its visits in the same file. Its pumps are not iRacing's.
                if (other == key or not isinstance(row, dict)
                        or not name.isdecimal() or not layout.partition('|')[0].isdecimal()):
                    continue
                rates = _flow_history(row)
                rates = _sprint_samples(row, rates) if rates else None
                if rates:
                    found.append((statistics.median(rates), layout))
                    if name == car:
                        own.append(found[-1])
                    if layout == course:
                        local += rates
        # A slow pump may have been one event's limit, whatever the number of cars seen there. Too long a
        # stop costs a lap of fuel, so a slow rate counts only once two courses agree on it.
        def trusted(rate):
            return rate >= 2. or len({layout for v, layout in found if abs(v - rate) <= .15 * rate}) > 1
        if len(own) == 1 and not trusted(own[0][0]):
            found.remove(own.pop())
        used = own or found
        if not used:
            return None
        rate = statistics.median(v for v, _ in used)
        if not trusted(rate):
            return None
        if 2 * sum(abs(v - rate) <= .15 * rate for v, _ in used) <= len(used):
            return None  # two kinds of pump: their middle is neither
        # Some events run a slow pump. One seen at this very course outweighs the usual rate.
        if any(abs(v - rate) > .15 * rate for v in local):
            return None
        return rate, len({layout for _, layout in used})

    def first_gt3_fill(self, identity):
        """An empty history is distinct from rejected, mixed or unreadable measurements."""
        path = SPRINT_GT3.get(str(identity.get('car_id')))
        track = str(identity.get('track_id') or '').strip()
        if (not path or not self.track_key(identity) or identity.get('game') != 'iracing'
                or not track.isdecimal() or not track.strip('0')
                or identity.get('car_path') not in (None, '', path)):
            return False
        with self.lock:
            data = self._load()
            if self._protect_file:
                return False
            # Leave existing transit-only and mixed-history forecasts alone.
            for group, prefix in (('tracks', 'transit_'), ('cars', 'fuel_')):
                for key, row in data[group].items():
                    if key.partition('|')[0].isdecimal() and (
                            not isinstance(row, dict) or any(k.startswith(prefix) for k in row)):
                        return False
            return True

    def typical_transit(self):
        """The middle of the lane losses measured at other courses: a stand-in until this one is seen."""
        with self.lock:
            rows = [row for key, row in self._load()['tracks'].items()
                    if isinstance(row, dict) and key.partition('|')[0].isdecimal()]
        losses = [v for row in rows if (v := finite(row.get('transit_loss_s'))) is not None and 5 <= v <= 120]
        return statistics.median(losses) if len(losses) >= 3 else None

    def learn(self, identity, transit_loss_s=None, fuel_rate_lps=None, wear_pct_per_lap=None, transit_context=None,
              fuel_timing=None):
        """Add one measurement; the stored value is the median of the last ten."""
        with self.lock:
            data, changed = self._load(), False
            if transit_context is not None and transit_context.get('eligible') is not True:
                transit_loss_s = None
            for section, key, name, value, low, high in (
                    ('tracks', self.track_key(identity), 'transit_loss_s', transit_loss_s, 5., 120.),
                    ('cars', self.car_key(identity), 'fuel_rate_lps', fuel_rate_lps, .2, 6.),
                    ('cars', self.car_key(identity), 'wear_pct_per_lap', wear_pct_per_lap, .05, 15.)):
                value = finite(value)
                if key is None or value is None or not low <= value <= high:
                    continue
                raw = data[section].get(key)
                entry = dict(raw) if isinstance(raw, dict) else {}
                previous = _flow_history(entry) if name == 'fuel_rate_lps' else entry.get(name + '_samples')
                history = previous[-9:] if isinstance(previous, list) else []
                # Keep pump precision in the samples. Rounding the L/s display
                # value before taking its reciprocal silently changes s/L.
                digits = 8 if name == 'fuel_rate_lps' else 3
                samples = [s for s in history if finite(s) is not None and low <= s <= high] + [round(value, digits)]
                entry[name + '_samples'], entry[name] = samples, round(statistics.median(samples), 3)
                if name == 'transit_loss_s':
                    rows = entry.get('transit_evidence')
                    track_rows = [e for e in rows[-9:] if isinstance(e, dict)] if isinstance(rows, list) else []
                    entry['transit_evidence'] = track_rows + [
                        {**(transit_context or {'source': 'LEGACY_UNCLASSIFIED'}), 'value_s': round(value, 3)}]
                if name == 'fuel_rate_lps':
                    timing = _timing(fuel_timing, value)
                    if timing:
                        rows = entry.get('fuel_timing_samples')
                        entry['fuel_timing_samples'] = (rows[-9:] if isinstance(rows, list) else []) + [timing]
                        session = _entry_race(identity)
                        if (session and 'before_s' in timing and timing.get('race_duration_s', SPRINT_S) < SPRINT_S
                                and (driver := _entry_profile(fuel_timing.get('entry_profile')))
                                and (segment := _entry_sample(fuel_timing.get('entry_segment')))):
                            prior = entry.get('fuel_entry_samples')
                            entry['fuel_entry_samples'] = (prior[-9:] if isinstance(prior, list) else []) + [
                                dict(segment, race=session, profile=driver)]
                    entry.pop('fuel_wait_s', None)
                    entry.update(_course_fuel(entry))
                    self._rate_cache = None
                data[section][key] = entry
                changed = True
            if changed:
                self._save(data)
            return changed


def _release_time(wait_s):
    return wait_s if finite(wait_s) is not None and 0 <= wait_s <= 3.5 else RELEASE_S


def stall_estimate(fuel_l, fuel_rate_lps, tyres, pit_rule, wait_s=None):
    """A confirmed tyre-only stop needs no flow rate. Missing litres are not zero."""
    if finite(fuel_l) is None or fuel_l < 0:
        return None
    if tyres and fuel_l == 0:
        fuel_s = 0.
    elif finite(fuel_rate_lps) is not None and fuel_rate_lps > 0:
        fuel_s = fuel_l / fuel_rate_lps
    else:
        return None
    if not tyres:
        return fuel_s + _release_time(wait_s)
    if pit_rule == 'SEQUENTIAL':
        return fuel_s + SEQUENTIAL_EXTRA_S
    return max(fuel_s + RELEASE_S, TYRE_STALL_S) if pit_rule == 'CONCURRENT' else None


def tyre_advice(race_s, pit_rule, fuel_l, fuel_rate_lps, wear_pct_per_lap, laps_on_set, next_stint_laps, tyres_ticked=None, wet=False,
                stints_on_set=None, lap_s=None, wait_s=None):
    """What to do with the tyres at the coming stop: (decision, [(sentence key, values)...]).

    One short sentence. A race under an hour keeps its tyres. In a longer race the two sides are
    weighed in seconds, from the driver's own records:
    - changing costs the extra standing time (none where fuelling outlasts the tyres) plus the cold set;
    - keeping costs what a worn set may lose over the next stint. The records show no loss at all,
      so the unfavourable end of that measurement is used (WORN_PACE_PCT), which errs toward changing.
    Two limits come first: a set that would end the next stint inside the wear range already
    driven (36 percent) stays on, and a set never does a third stint (the driver's rule).
    decision is 'keep', 'change' or None (nothing can be said). A sentence is added only when the
    pit service setting disagrees with the plan.
    """
    if wet or race_s is None:
        return None, []          # a change of weather decides the tyres, not this
    setting = lambda wanted: ([('tyre_setting_on' if tyres_ticked else 'tyre_setting_off', {})]
                              if tyres_ticked is not None and bool(tyres_ticked) != wanted else [])
    keep, change = ('keep', [('tyre_keep', {}), *setting(False)]), ('change', [('tyre_change', {}), *setting(True)])
    if race_s < SPRINT_S:
        return keep
    if pit_rule not in ('CONCURRENT', 'SEQUENTIAL'):
        return None, []          # the driver has not said how this series works its stops
    known = bool(wear_pct_per_lap) and laps_on_set is not None and next_stint_laps is not None
    if known and wear_pct_per_lap * (laps_on_set + next_stint_laps) <= SAFE_WORN_PCT:
        return keep              # e.g. a short last stint
    if stints_on_set is not None and stints_on_set >= 2:
        return change            # skipped once already
    with_tyres = stall_estimate(fuel_l, fuel_rate_lps, True, pit_rule)
    # A tyre-only comparison has no pump time on either side. This
    # hypothetical release allowance does not establish a future stop.
    without = (_release_time(wait_s) if fuel_l == 0 else
               stall_estimate(fuel_l, fuel_rate_lps, False, pit_rule, wait_s))
    if with_tyres is not None and without is not None:
        extra = max(0., with_tyres - without)
    elif pit_rule == 'SEQUENTIAL':
        extra = SEQUENTIAL_EXTRA_S - RELEASE_S
    else:
        # Without a measured rate: fuelling this much at the fastest rate ever seen still outlasts the tyres?
        extra = 0. if (fuel_l or 0.) / FASTEST_FUEL_LPS + RELEASE_S >= TYRE_STALL_S else None
    if known and lap_s and extra is not None:
        cost_of_changing = extra + COLD_TYRE_S
        may_lose_by_keeping = WORN_PACE_PCT * wear_pct_per_lap * laps_on_set / 100 * lap_s * next_stint_laps
        return keep if may_lose_by_keeping < cost_of_changing else change
    # Wear or pace not measured yet: the plain rules.
    if extra is not None and extra < 3:
        return change            # standing time is the same either way
    if stints_on_set is None:
        return None, []          # joined mid-race: how long this set has been on is not known
    return keep


class TyreWatch:
    """Laps on the set that is on the car, and the wear it showed at the last stop."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.fitted_lap = None        # lap number on which the set went on (None: unknown, e.g. joined mid-race)
        self.stints = None            # stints this set has started: 1 on a new set, 2 after a stop that kept it on
        self.rate = None              # percent of tread per lap, measured at a stop of this session
        self.stop = None
        self.on_track_tread = None    # the stale value shown while driving; a stop replaces it with a fresh reading

    def ingest(self, sample):
        """Returns the wear rate once, when a stop gives a new reading of the tread."""
        lap, tread = sample.get('lap_number'), finite(sample.get('tyre_tread_min'))
        if type(lap) not in (int, float):
            return None
        if self.fitted_lap is None and sample.get('session_state') in (3, 4) and lap <= 1:
            self.fitted_lap, self.stints = 0, 1   # the race starts on a new set
        pit = sample.get('on_pit_road') is True
        speed = finite(sample.get('speed_mps'))
        stopped = pit and speed is not None and speed < .5
        ticked = int(finite(sample.get('pit_sv_flags')) or 0) & 0xF
        learned = None
        if not pit:
            if self.stop is not None:
                if self.stop['changed']:
                    self.fitted_lap, self.stints = lap, 1
                elif self.stints is not None:
                    self.stints += 1
                self.stop = None
            self.on_track_tread = tread
            return None
        if stopped and self.stop is None:
            self.stop = {'asked': 0, 'changed': False, 'read': False}
        if self.stop is not None and stopped:
            # The sim reports the tread only once the car stands in its stall: wait for the value to move.
            if (not self.stop['read'] and tread is not None and self.on_track_tread is not None and abs(tread - self.on_track_tread) > 1e-4
                    and self.fitted_lap is not None and lap - self.fitted_lap >= 3 and 0 < tread < 1):
                self.stop['read'] = True
                self.rate = learned = (1 - tread) * 100 / (lap - self.fitted_lap)
            self.stop['asked'] |= ticked
            if self.stop['asked'] == 0xF and ticked == 0:
                self.stop['changed'] = True       # the crew worked through all four: a new set is on
        return learned

    def laps_on_set(self, lap):
        return lap - self.fitted_lap if self.fitted_lap is not None and type(lap) in (int, float) else None


class PitLossWatch:
    """Measures what a stop costs besides the stall: the laps around it against normal laps."""
    EXIT_INTERVAL_S = 12.

    def __init__(self):
        self.reset()

    def reset(self):
        self.lap, self.lap_started, self.touched, self.block = None, None, False, None
        self.previous = None
        self.lap_bad = False
        self.outside_stop_at = None
        self.last_measurement = None
        self.rejected_reason = None
        self.approach = deque(maxlen=48)
        self.gates = None
        self.line_residual_at = None
        self.service = 0
        self.stopped = self.departed = None

    def timing_exit(self, at):
        return bool(self.gates and len(self.gates) == 3 and finite(at) is not None
                    and 0 <= at - self.gates[2][0] < self.EXIT_INTERVAL_S)

    def revise(self, old, sample):
        """Preserve a lap timer only when neither its line nor its stop changed."""
        p, q = finite(old.get('distance_pct')), finite(sample.get('distance_pct'))
        a, b = finite(old.get('fuel_l')), finite(sample.get('fuel_l'))
        if (old.get('on_pit_road') is False and old.get('track_surface') == 3
                and old.get('on_track') is True and old.get('is_replay') is False
                and old.get('session_state') == 4 and None not in (p, q, a, b)
                and 0 <= p < 1 and 0 <= q < 1 and abs(p-q) <= .004 and abs(a-b) <= .02
                and all(old.get(k) == sample.get(k) for k in (
                    'session_time', 'lap_number', 'lap_completed', 'on_track', 'on_pit_road',
                    'track_surface', 'is_replay', 'session_state', 'session_flags', 'incidents',
                    'tow_time_s', 'speed_mps', 'pit_service_status', 'pit_repair_left_s',
                    'pit_optional_repair_left_s', 'lmu_last_impact_et'))):
            if p != q:
                # A corrected coordinate cannot bracket a timed approach.
                self.gates = None
                self.approach.clear()
            return
        self.reset()

    def _segment(self, sample, at, lap, pit, old, speed, profile, reason):
        """Bracket a fuel visit before braking and after acceleration, once.

        The in/out lap can include unrelated traffic or an incident far from
        the pits. Use only a continuous, uncontaminated local passage and
        never treat time on pit road as time lost.
        """
        pct = finite(sample.get('distance_pct'))
        surface = sample.get('track_surface')
        flags = finite(sample.get('pit_sv_flags'))
        old_pct = finite(old.get('distance_pct')) if old else None
        # In the lane the lap counter and LapDistPct may disagree briefly
        # on either side of the line. Never index past the last profile bin.
        if pct is not None and old_pct is not None and not 0 <= pct < 1:
            near_line = .97 <= old_pct <= 1
            if -.0001 <= pct < 0:
                if near_line and lap == old['lap_number'] + 1:
                    self.line_residual_at = at
                    pct = 0.
                elif (self.line_residual_at is not None and 0 < at - self.line_residual_at <= .05
                      and lap == old['lap_number'] and -.0001 <= old_pct <= pct):
                    pct = 0.
            elif near_line and 1 <= pct <= 1.0002 and lap == old['lap_number']:
                pct = self.previous['distance_pct'] = math.nextafter(1., 0.)
        if (reason or not old or old_pct is None or pct is None or not 0 <= pct < 1
                or sample.get('game', 'iracing') != 'iracing'
                or sample.get('session_state') != 4 or sample.get('is_replay') is not False
                or finite(sample.get('incidents')) is None or finite(sample.get('session_flags')) is None
                or surface not in (1, 2, 3) or speed is None or speed < -.5
                or at - old['session_time'] > .25 or not -.001 <= lap-old['lap_number']+pct-old_pct <= .06
                or finite(sample.get('tow_time_s')) != 0
                or (pit and (flags is None or flags < 0 or int(flags) != flags or int(flags) & 0xF
                             # Optional work only lengthens the stall, which is measured and taken off.
                             or finite(sample.get('pit_optional_repair_left_s')) is None
                             or finite(sample.get('pit_repair_left_s')) != 0))):
            self.gates = None
            self.approach.clear()
            return
        if pit:
            if old.get('on_pit_road') is False:
                before = next((p for p in reversed(self.approach) if 8 <= at-p[0] <= 8.5), None)
                self.approach.clear()
                self.gates = [before, (at, lap, pct)] if before and int(flags) & 0x10 else None
                self.service = 0
                self.stopped = self.departed = None
            if self.gates:
                status = finite(sample.get('pit_service_status'))
                if self.departed is not None and abs(speed) < .5 and at - self.departed <= 1.:
                    self.departed = None  # the clutch bit twice: the car has not left its box yet
                if (at - self.gates[1][0] > 130 or len(self.gates) != 2
                        or status not in (0, 1, 2) or status == 2 and not self.service
                        or status == 1 and (self.service == 2 or surface != 1)
                        or abs(speed) < .5 and (surface != 1 or self.departed is not None)):
                    self.gates = None
                    return
                if self.service != 2:
                    self.service = status
                if abs(speed) < .5:
                    if self.stopped is None:
                        self.stopped = at
                elif self.stopped is not None and self.departed is None:
                    if not self.service and at-self.stopped <= .25 and speed < 1.:
                        self.stopped = None
                    else:
                        self.departed = at
            return
        if surface == 3 and speed >= 12 and (not self.approach or at-self.approach[-1][0] >= .2):
            self.approach.append((at, lap, pct))
        if not self.gates:
            return
        if old.get('on_pit_road') is True:
            self.gates.append((at, lap, pct))
        if len(self.gates) != 3 or self.timing_exit(at):
            return
        gates, self.gates = self.gates, None
        block = self.block
        if (self.service != 2 or not block or block.get('tyres_changed') or block.get('measured')
                or self.stopped is None or self.departed is None or not 2 <= self.departed-self.stopped <= 85
                or surface != 3 or speed < 12):
            return
        gates.append((at, lap, pct))
        ref = profile.pit_reference(gates)
        if ref is None:
            return
        (start, normal, end), count = ref
        approach = gates[1][0] - gates[0][0] - start
        lane = gates[2][0] - gates[1][0]
        stall = self.departed - self.stopped
        moving = lane - normal - stall
        exit_loss = at - gates[2][0] - end
        transit = approach + moving + exit_loss
        if not (-1 <= approach <= 8 and -1 <= exit_loss <= 10 and moving > 0 and 5 <= transit <= 120):
            return
        block['measured'] = True
        self.last_measurement = dict(eligible=True, source='PIT_SEGMENT', at=at, reference_laps=count,
            approach_loss_s=round(approach, 3), moving_loss_s=round(moving, 3), exit_loss_s=round(exit_loss, 3),
            pit_road_s=round(lane, 3), normal_s=round(normal, 3), stall_s=round(stall, 3),
            transit_s=round(transit, 3), tyres_changed=False)
        self.rejected_reason = None
        return transit

    def _check_service(self, sample, old, pit, stalled):
        """Track an iRacing service through departure, including a late completion tick."""
        block = self.block
        if not block or block.get('interrupted'):
            return
        if stalled and 'pit_service_status' in sample:
            block['service_seen'] = True
        if not block.get('service_seen'):
            return  # Older whole-lap inputs may have no service channel.
        status = finite(sample.get('pit_service_status'))
        if block.get('completed'):
            if not pit or status != 1:
                return
        elif pit:
            fuel, previous = finite(sample.get('fuel_l')), finite((old or {}).get('fuel_l'))
            if fuel is not None and previous is not None and fuel > previous + .0001:
                block['pumping'] = True
            if status == 1:
                block['working'] = block.get('working', 0) + 1
                return
            ticks = block.pop('working', 0)
            if status == 2 and ticks:
                block['completed'] = True
                return
            # A single positioning pulse before flow can end while
            # creeping. Never forgive loss of a sustained working signal.
            if status == 0 and (not ticks or ticks == 1 and not block.get('pumping')):
                return
            if status in (100, 101, 102, 103, 104) and not ticks and not block.get('pumping'):
                return
        # A later restart cannot repair either measurement of this visit.
        block['invalid'] = block['interrupted'] = True
        self.gates = None
        self.rejected_reason = 'INTERRUPTED_SERVICE'

    def ingest(self, sample, normal_lap_s, tyres_changed=False, profile=None, game=None):
        """Returns the transit loss in seconds once, when the first clean lap after a stop begins."""
        lap, at = sample.get('lap_number'), finite(sample.get('session_time'))
        if finite(lap) is None or int(lap) != lap or at is None or sample.get('on_track') is not True:
            self.reset()
            return None
        pit = sample.get('on_pit_road') is True
        speed = finite(sample.get('speed_mps'))
        stalled = pit and speed is not None and abs(speed) < .5
        old = self.previous
        self.previous = dict(sample)
        if self.block and tyres_changed:
            self.block['tyres_changed'] = True
        reason = None
        if type(sample.get('on_pit_road')) is not bool or speed is None:
            reason = 'MISSING_PIT_OBSERVATION'
        elif sample.get('is_replay') is True or sample.get('session_state') not in (4, 5):
            reason = 'NOT_RACING'
        elif int(finite(sample.get('session_flags')) or 0) & 0xC108:
            reason = 'CAUTION'
        elif any((finite(sample.get(k)) or 0) > 0 for k in ('tow_time_s', 'pit_repair_left_s')):
            # Optional work is announced on track too. It only lengthens the stall, which is taken off.
            reason = 'TOW_OR_REPAIR'
        elif sample.get('track_surface') in (-1, 0):
            reason = 'OFF_TRACK'
        elif old and (not 0 < at - (finite(old.get('session_time')) or 0) <= 1
                      or sample.get('incidents') != old.get('incidents')):
            reason = 'GAP_OR_INCIDENT'
        elif old and finite(sample.get('lmu_last_impact_et')) is not None and (old['session_time'] < sample['lmu_last_impact_et'] <= at):
            reason = 'IMPACT'
        elif pit and old and old.get('on_pit_road') is False and self.block:
            reason = 'REPEATED_PIT_ENTRY'
        if not pit and speed is not None and speed < 2:
            if self.outside_stop_at is None:
                self.outside_stop_at = at
            if at - self.outside_stop_at >= 2:
                reason = 'OUTSIDE_PIT_WAIT'
        else:
            self.outside_stop_at = None
        if reason:
            self.lap_bad, self.rejected_reason = True, reason
            if self.block:
                self.block['invalid'] = True
        if self.lap is None:
            self.lap, self.lap_started, self.touched = lap, None, True     # joined mid-lap: this lap is not timed
            return None
        found = self._segment(sample, at, lap, pit, old, speed, profile, reason) if profile is not None else None
        if lap != self.lap:
            if lap == self.lap + 1 and self.lap_started is not None:
                if self.touched:
                    block = self.block or {'time': 0., 'laps': 0, 'stall': 0.}
                    block['invalid'] = block.get('invalid', False) or self.lap_bad
                    block['time'] += at - self.lap_started
                    block['laps'] += 1
                    self.block = block
                elif self.block:
                    block, self.block = self.block, None
                    # A full-lap comparison includes conditions away from
                    # the pit. Check the first clear lap against the same
                    # baseline before attributing all excess time to transit.
                    if (not block.get('measured') and normal_lap_s and not block.get('invalid')
                            and abs(at - self.lap_started - normal_lap_s) > .05 * normal_lap_s):
                        block['invalid'] = True
                        self.rejected_reason = 'PACE_CHANGED'
                    if (normal_lap_s and block['laps'] <= 2 and block['stall'] > 1
                            and not block.get('invalid') and not block.get('measured')):
                        found = block['time'] - block['laps'] * normal_lap_s - block['stall']
                        self.last_measurement = {'eligible': True, 'source': 'LIVE_CONTINUOUS', 'laps': block['laps'],
                                                 'tyres_changed': bool(block.get('tyres_changed')),
                                                 'normal_lap_s': normal_lap_s, 'stall_s': block['stall'], 'at': at}
            else:
                self.block = None
            self.lap, self.lap_started, self.touched = lap, at, False
            self.lap_bad = bool(reason)
        if pit:
            self.touched = True
        if stalled:
            block = self.block or {'time': 0., 'laps': 0, 'stall': 0., 'invalid': self.lap_bad}
            previous = block.get('stalled_at')
            if previous is None:
                block['halt_at'] = at
            if previous is not None and 0 < at - previous < 1:
                block['stall'] += at - previous
            block['stalled_at'] = at
            self.block = block
        elif self.block:
            previous = self.block.pop('stalled_at', None)
            if previous is not None and at - self.block.pop('halt_at', at) >= 1:
                if self.block.get('parked'):
                    self.block['invalid'] = True
                    self.rejected_reason = 'MULTIPLE_STOPS'
                self.block['parked'] = True
            # Include the final interval up to the first moving sample.
            if previous is not None and 0 < at - previous < 1:
                self.block['stall'] += at - previous
        # Live samples need not carry the adapter name. LMU exposes no
        # iRacing service status, even when that key is present with None.
        if (self.block and (pit or old and old.get('on_pit_road') is True)
                and (game or sample.get('game')) != 'lmu'):
            self._check_service(sample, old, pit, stalled)
        return found if found is not None and 5 <= found <= 120 else None
