"""Explicit archived-only B4 diagnostic CLI; never starts capture or the app."""
import argparse
import json
from pathlib import Path
import signal
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'iRacing_Backend'))
from offline_signal_diagnostics import Limits, diagnose


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', action='append', required=True, help='Exact archived JSONL or paired-boundary JSON file; repeat up to 16')
    parser.add_argument('--output-dir', required=True, help='New dedicated directory; existing directories are rejected')
    parser.add_argument('--archived', action='store_true', required=True, help='Explicitly designate supplied files as archives; does not prove game completion')
    parser.add_argument('--max-bytes', type=int, default=128*1024*1024)
    parser.add_argument('--max-rows', type=int, default=100_000)
    parser.add_argument('--max-line-bytes', type=int, default=1024*1024)
    parser.add_argument('--max-depth', type=int, default=32)
    parser.add_argument('--deadline-seconds', type=float, default=120)
    parser.add_argument('--max-samples', type=int, default=12)
    parser.add_argument('--gap-seconds', type=float, default=.5, help='Diagnostic clock gap threshold; not physics eligibility')
    args = parser.parse_args(argv)
    cancelled = False
    def stop(_signal, _frame):
        nonlocal cancelled
        cancelled = True
    old_handler = signal.signal(signal.SIGINT, stop)
    try:
        limits = Limits(**{key: getattr(args, key) for key in Limits.__dataclass_fields__})
        path, result = diagnose(args.input, args.output_dir, limits=limits, archived=args.archived, cancel=lambda: cancelled)
        print(json.dumps({'artifact': str(path), 'complete': result['complete'], 'physics_verified': False}))
        return 0 if result['complete'] else 2
    except (OSError, ValueError) as exc:
        print(json.dumps({'error': str(exc), 'complete': False}), file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGINT, old_handler)


if __name__ == '__main__':
    raise SystemExit(main())
