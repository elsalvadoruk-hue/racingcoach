"""Finite explicit archive CLI. No application, SDK, database or discovery imports."""
from pathlib import Path
import argparse
import json
import signal
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "iRacing_Backend"))
from offline_ibt_enrichment import run


def main(argv=None):
    parser = argparse.ArgumentParser(description="명시적 경기 후 IBT 근거 추출 도구 (Windows 로컬 전용)")
    parser.add_argument("--input", action="append", required=True, help="보관 완료로 지정한 정확한 IBT 경로, 최대 16개")
    parser.add_argument("--output-dir", required=True, help="입력 폴더와 분리된 전용 결과 폴더")
    parser.add_argument("--archived", action="store_true", required=True, help="입력을 보관 파일로 명시적으로 지정")
    args = parser.parse_args(argv)
    cancelled = False

    def interrupt(signum, frame):
        nonlocal cancelled
        cancelled = True

    old = signal.signal(signal.SIGINT, interrupt)
    try:
        receipt = run(args.input, args.output_dir, archived=args.archived, cancel=lambda: cancelled)
        print(json.dumps(receipt, ensure_ascii=True, allow_nan=False, indent=2))
        return 0 if receipt["status"] in ("COMPLETE", "ALREADY_COMPLETE") else 2
    finally:
        signal.signal(signal.SIGINT, old)


if __name__ == "__main__":
    raise SystemExit(main())
