"""Raw iRacing telemetry beside the timing log of the same drive. Read only, forward only."""
from collections import deque
import math
from pathlib import Path
import re
import struct

import numpy as np

CHANNELS = dict(
    session_time='SessionTime', session_tick='SessionTick', session_num='SessionNum', session_state='SessionState',
    session_flags='SessionFlags', lap_number='Lap', lap_completed='LapCompleted', distance_pct='LapDistPct',
    lap_current_s='LapCurrentLapTime', lap_last_s='LapLastLapTime', lap_best_s='LapBestLapTime',
    session_time_remaining_s='SessionTimeRemain', session_laps_remaining='SessionLapsRemainEx', brake='Brake',
    throttle='Throttle', steering_rad='SteeringWheelAngle', speed_mps='Speed', gear='Gear', on_track='IsOnTrack',
    on_pit_road='OnPitRoad', track_surface='PlayerTrackSurface', tow_time_s='PlayerCarTowTime',
    incidents='PlayerCarMyIncidentCount', track_temp_c='TrackTempCrew', track_wetness='TrackWetness',
    tire_compound='PlayerTireCompound', fuel_l='FuelLevel', pit_sv_flags='PitSvFlags', pit_sv_fuel='PitSvFuel',
    pit_repair_left_s='PitRepairLeft', pit_optional_repair_left_s='PitOptRepairLeft',
    pit_service_status='PlayerCarPitSvStatus', position='PlayerCarPosition', class_position='PlayerCarClassPosition')
STAMP = re.compile(r'(\d{4})-?(\d\d)-?(\d\d)[- ](\d\d)-?(\d\d)-?(\d\d)')


class Recording:
    """Memory-mapped channels. The driver roster in the header is never kept."""
    TYPES = ('i1', '?', '<i4', '<u4', '<f4', '<f8')

    def __init__(self, path):
        self.path, self.size = path, path.stat().st_size
        with path.open('rb') as handle:
            head = handle.read(144)
            version, _, self.rate, _, length, start, count, table, _, self.stride = struct.unpack_from('<10i', head)
            offset = struct.unpack_from('<i', head, 52)[0]
            if (version != 2 or not 0 < self.rate <= 1000 or not 0 < length <= 2**23 or not 0 < count <= 4096
                    or not 0 < self.stride < 65536 or not max(start + length, table + 144 * count) <= offset < self.size):
                raise ValueError('unsupported telemetry header')
            handle.seek(start)
            text = handle.read(length).decode('latin1')
            handle.seek(table)
            self.fields = {}
            for _ in range(count):
                row = handle.read(144)
                kind, at, _ = struct.unpack_from('<iii', row)
                if 0 <= kind < len(self.TYPES) and 0 <= at < self.stride:
                    self.fields[row[16:48].split(b'\0')[0].decode('ascii', 'replace')] = kind, at
        self.rows = (self.size - offset) // self.stride
        if not self.rows:
            raise ValueError('empty telemetry')
        self.view = np.memmap(path, dtype=np.uint8, mode='r', offset=offset)

        def value(key, body=text):
            found = re.search(r'(?m)^\s*(?:- )?' + key + r':[ \t]*([^\n\r]*)', body)
            return found[1].strip(' \t"') if found else ''

        def number(key):
            found = re.match(r'[-0-9.]+', value(key))
            return float(found[0]) if found else 0.

        self.own = int(number('DriverCarIdx'))
        self.tank_l = number('DriverCarFuelMaxLtr') * number('DriverCarMaxFuelPct')
        self.track_length_m = number('TrackLength') * 1000
        cars = re.split(r'(?m)^ *- CarIdx: ', text)[1:]
        mine = next((x for x in cars if x.split()[0] == str(self.own) and 'CarID:' in x), '')
        self.identity = dict(game='iracing', car_id=value('CarID', mine), track_id=value('TrackID'),
                             track_config=value('TrackConfigName'))
        num = int(self['SessionNum'][0])
        self.kind = next((value('SessionType', x) for x in re.split(r'(?m)^\s*- SessionNum:\s*', text)[1:]
                          if x.split()[0] == str(num)), '')

    def __contains__(self, name):
        return name in self.fields

    def __getitem__(self, name):
        kind, at = self.fields[name]
        return np.ndarray((self.rows,), self.TYPES[kind], self.view, at, (self.stride,))

    def channels(self, mapping):
        return {name: self[source] for name, source in mapping.items() if source in self}


def stamp(path):
    found = STAMP.search(path.name)
    return ''.join(found.groups()) if found else None


def find(timing_path, folder):
    """Both recorders name the file at session start. Allow the few seconds between them."""
    want = stamp(timing_path)
    if not want or not folder or not folder.is_dir():
        return None
    near = [(abs(int(have) - int(want)), p) for p in folder.glob('*.ibt')
            if (have := stamp(p)) and have[:12] == want[:12]]
    return min(near, default=(0, None))[1]


def matches(recording, header, ticks):
    """A shared start minute is not proof. The clock, own car and track must agree too."""
    clock = recording['SessionTime']
    times = [row['t'] for row in ticks if clock[0] <= row['t'] <= clock[-1]]
    return (len(times) > len(ticks) / 2 and ticks[len(ticks) // 2]['own'] == recording.own
            and abs((header.get('track_length_m') or 0) - recording.track_length_m) < 60)


def race_frame(header, row, tank_l, clock):
    """Logs round scoring to a millisecond. The live frame carries the session clock itself."""
    pace = {e['idx'] for e in header.get('entries') or [] if e.get('is_pace_car')}
    cars = []
    for values in row['c']:
        car = dict(zip(header['fields'], values, strict=True))
        if car.get('on_pit_road') is not None:
            car['on_pit_road'] = bool(car['on_pit_road'])
        car.update(is_pace_car=car['idx'] in pace, class_est_lap_s=(header.get('classes') or {}).get(
            str(car.get('class_id')), {}).get('est_lap_s'))
        cars.append(car)
    return dict(game='iracing', state=row['state'], flags=row['flags'], player_idx=row['own'], cars=cars,
                total_laps=header.get('total_laps'), session_type='Race', time_remaining_s=row['remain_s'],
                tank_capacity_l=tank_l, session_duration_s=header.get('session_duration_s'),
                track_length_m=header.get('track_length_m'), sample_time=clock)


def frames(recording, header, ticks, run, mapping, step):
    """Every step-th telemetry row, with a scoring frame only once its own time has passed."""
    values = recording.channels(mapping)
    clock, position, previous = values['session_time'], 0, -math.inf
    for i in range(0, recording.rows, step):
        t = float(clock[i])
        if t <= previous:
            continue
        previous = t
        sample = dict({name: channel[i].item() for name, channel in values.items()},
                      is_replay=False, game='iracing', run_id=run)
        scoring = None
        while position < len(ticks) and ticks[position]['t'] <= t + .00051:
            scoring = ticks[position]
            position += 1
        yield i, sample, race_frame(header, scoring, recording.tank_l, t) if scoring else None


def strategist(run, identity, knowledge, reserve_laps):
    """The live pit view with nothing learned in the future. No reader, sockets or writes."""
    from live_damage import PitStopWatch
    from live_pit import PitKnowledge, PitLossWatch, TyreWatch
    from live_telemetry import LiveTelemetry
    from live_views import LiveViews
    from race_engineer import RaceEngineer
    from race_plan import RacePlan

    class Strategist(LiveViews):
        _track_fuel = LiveTelemetry._track_fuel
        _forget_tank = LiveTelemetry._forget_tank
        _check_fuel_transition = LiveTelemetry._check_fuel_transition

        def __init__(self):
            self.run_id, self.game, self.identity = run, 'iracing', dict(identity)
            self.pit_wall = RaceEngineer()
            self.pit_wall.shared_traffic = True
            self.pit_knowledge = PitKnowledge()
            self.pit_knowledge.data = dict(dict(cars={}, tracks={}, series={}, version=PitKnowledge.VERSION), **knowledge)
            self.pit_rule = self.lap_fuel = self.last_pit = self.previous = None
            self._briefed, self.plan_options, self.race_plan = {}, {}, RacePlan()
            self.fuel_history, self.fuel_feedback = deque(maxlen=5), deque(maxlen=5)
            self.pit_stop, self.tyres, self.pit_loss = PitStopWatch(), TyreWatch(), PitLossWatch()
            self.race_options = dict(reserve_laps=reserve_laps, pit_loss_s=None, fuel_save_mode='reserve')

        def ingest(self, sample, race):
            if race is not None:
                owner = getattr(self.pit_wall, 'fuel_owner', None)
                self.pit_wall.ingest(race, self.run_id, sample['session_time'])
                if owner is not None and self.pit_wall.fuel_owner != owner:
                    self._forget_tank()
            if self.previous is not None:
                self._check_fuel_transition(self.previous, sample)
            self._track_fuel(sample)
            self.previous = sample
            sample.update(fuel_revision=self.pit_wall.fuel_revision, fuel_consumption_samples=list(self.fuel_history),
                          fuel_l_per_lap=max(self.fuel_history, default=None))
            if self.last_pit is False and sample['on_pit_road'] is True:
                self.race_plan.pit_entries.append(sample['distance_pct'])
            self.last_pit = sample['on_pit_road']

        def view(self, sample):
            return self._pit_view(sample, max(self.fuel_history, default=None), len(self.fuel_history), **self.race_options)

    return Strategist()


def local_file(entry, kind='timing'):
    for source in (entry, *entry.get('alternates', ())):
        if 'archive' not in source and (path := source['files'].get(kind)):
            return Path(path), source['local']
    return None, None
