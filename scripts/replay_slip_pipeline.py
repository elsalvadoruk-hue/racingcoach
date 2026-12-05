"""Exercise slip history/learning through the existing worker without a game.

Example: python scripts/replay_slip_pipeline.py --demo --report replay.json
An explicit --history path enables local persistence. No default personal path.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'iRacing_Backend'))
from driving_service import DrivingLearningService
from slip_history import CHECKS, MAX_BYTES, clean_pass, digest


def demo_rows(now=None):
    """Clearly synthetic independent laps; not evidence of driving improvement."""
    now = time.time() if now is None else now
    rows = []
    for lap in range(1, 9):
        low = lap % 2 == 1
        row = dict(game='iracing', source='SYNTHETIC', method='body_rear_v1', phase='entry',
                   validity='VALID', lap=lap, start_s=now-1000+lap*100, end_s=now-980+lap*100,
                   checks={k: True for k in CHECKS},
                   conditions=dict(fuel=40, temp=25, compound=0, wet=0), controls=dict(bb=50, abs=2, tc=2),
                   metrics=dict(time_s=10 if low else 10.4, time_error_s=.01, entry_speed=40,
                                end_speed=45, corrections=0, relifts=0, settling_s=.2,
                                brake_at_turnin=.1 if low else .3, peak_deg=3 if low else 4))
        for key in ('session', 'scope', 'corner', 'window', 'geometry', 'calibration', 'tyre_epoch', 'setup'):
            row[key] = digest(['SYNTHETIC_DEMO', key])
        row['session'] = digest(['SYNTHETIC_DEMO_SESSION', now])
        rows.append(row)
    return rows


def replay(rows, history=None):
    if not isinstance(rows, list) or len(rows) > 1800 or any(clean_pass(r) is None for r in rows):
        raise ValueError('Expected at most 1800 valid numeric slip pass summaries')
    service = DrivingLearningService(slip_path=history, slip_replay_enabled=True)
    states = []
    try:
        for row in sorted(rows, key=lambda r: r['start_s']):
            if not service.submit_slip_replay([row]):
                raise RuntimeError('Replay job rejected')
            service.slip_queue.join()
            view = service.slip.view()
            if view['failure']:
                raise RuntimeError(view['failure'])
            states.append([m['state'] for m in view['result']['models']])
        return dict(replay_only=True, live_coaching_enabled=False, input_passes=len(rows),
                    progression=states, diagnostics=service.slip.view())
    finally:
        service.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--demo', action='store_true')
    source.add_argument('--input', type=Path)
    parser.add_argument('--history', type=Path)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    paths = [p for p in (args.input, args.history, args.report) if p is not None]
    if len({os.path.normcase(str(p.resolve())) for p in paths}) != len(paths):
        parser.error('Input, history and report paths must be different')
    if any(a.exists() and b.exists() and a.samefile(b) for i, a in enumerate(paths) for b in paths[i+1:]):
        parser.error('Input, history and report must not refer to the same file')
    if args.history and args.history.name.casefold() == 'driving-learning.json':
        parser.error('Use a separate slip history; the existing driving history is not an output target')
    if args.report and args.report.exists():
        parser.error('Report exists; use a new output path')
    if args.input:
        if args.input.stat().st_size > MAX_BYTES:
            parser.error('Input exceeds 4 MB')
        value = json.loads(args.input.read_text('utf-8'))
        if not isinstance(value, dict) or value.get('version') != 1:
            parser.error('Expected version 1 input')
        rows = value.get('rows')
    else:
        rows = demo_rows()
    output = json.dumps(replay(rows, args.history), ensure_ascii=False, allow_nan=False, indent=2)
    if args.report:
        with args.report.open('x', encoding='utf-8') as stream:
            stream.write(output)
        print(str(args.report))
    else:
        print(output)


if __name__ == '__main__':
    main()
