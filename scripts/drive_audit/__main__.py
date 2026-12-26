"""Run with python -B -m scripts.drive_audit --help from the project root."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

from . import evaluate, report, sources


def isolate(folder):
    for key in tuple(os.environ):
        if key.startswith(('IRACING_', 'GARAGE61_', 'GOOGLE_', 'GEMINI_', 'LMU_')):
            del os.environ[key]
    os.environ.update(IRACING_AI_ENABLED='0',GARAGE61_AUTO_COLLECT='0',IRACING_DATA_DIR=folder,
                      IRACING_SLIP_SHADOW='0',OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1')
    for field in ('TUNER_DB_PATH VOICE_DB_PATH FILE_INDEX_PATH CORNER_DEFINITIONS_PATH PIT_KNOWLEDGE_PATH '
                  'SPEECH_WINDOW_CACHE_PATH EXTERNAL_REFERENCE_DIR RADIO_AUDIO_DIR SPOTTER_AUDIO_DIR').split():
        os.environ['IRACING_'+field] = str(Path(folder)/field)
    sys.path.insert(0,str(sources.ROOT/'iRacing_Backend'))


def fingerprints():
    paths = [*Path(__file__).resolve().parent.glob('*.py'),
             *(sources.ROOT/'iRacing_Backend').rglob('*.py')]
    paths.append(sources.ROOT/'src/lib/voiceAlerts.json')
    return {p.relative_to(sources.ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(paths)
            if not p.name.startswith('test_')}


def main():
    parser = argparse.ArgumentParser(description='실제 주행 ZIP 또는 로컬 data 폴더를 읽기 전용으로 검사합니다.')
    parser.add_argument('inputs',type=Path,nargs='*',help='ZIP 파일 또는 폴더')
    parser.add_argument('--local',type=Path,help='로컬 data 폴더')
    parser.add_argument('--telemetry',type=Path,default=Path.home()/'Documents/iRacing/telemetry',
                        help='iRacing 원본 텔레메트리(.ibt) 폴더. 연료 추천 재생에 사용')
    parser.add_argument('--out',type=Path,help='새 결과 폴더')
    parser.add_argument('--baseline',type=Path,help='같은 검사로 작성한 이전 result.json')
    parser.add_argument('--workers',default=3,type=int,choices=range(1,9))
    parser.add_argument('--run',action='append',default=[],help='실행 ID 앞부분. 여러 번 지정 가능')
    args = parser.parse_args()
    if not args.inputs and not args.local:
        parser.error('검사할 ZIP, 폴더 또는 --local을 지정하세요.')
    out = args.out or sources.ROOT/'logs'/datetime.now().strftime('drive-check-%Y%m%d-%H%M%S')
    if out.exists():
        parser.error('기존 결과는 보존합니다. 새 폴더를 지정하세요.')
    pins = fingerprints()
    entries,counts,errors = sources.discover(args.inputs,args.local)
    if args.run:
        for prefix in args.run:
            if not any(e['run'].startswith(prefix) for e in entries):
                parser.error('일치하는 실행이 없습니다.')
        entries = [e for e in entries if e['run'].startswith(tuple(args.run))]
    if not entries:
        parser.error('검사 가능한 주행 세션이 없습니다.')
    prior = json.loads(args.baseline.read_bytes()) if args.baseline else None
    for entry in entries:
        entry.update(learned=args.local,telemetry=args.telemetry)
    entries.sort(key=lambda e:(e['game'],e['run']))
    print(f'검사 대상 {len(entries)}개',flush=True)
    results = []
    with tempfile.TemporaryDirectory(prefix='drive-check-') as folder:
        isolate(folder)
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            for i,row in enumerate(pool.map(evaluate.evaluate,entries),1):
                if 'error' in row or i % 100 == 0:
                    print(i,row['run'][:8],row.get('error',''),row.get('location',''),flush=True)
                results.append(row)
    if pins != fingerprints():
        errors.append(dict(error='source_changed'))
    data = dict(schema=evaluate.SCHEMA, sources=pins, inputs=counts, runs=results, errors=errors,
                baseline=evaluate.digest(prior) if prior is not None else None,
                changes=evaluate.compare(prior,results) if prior is not None else [])
    report.write(data,out)
    code = evaluate.exit_code(data)
    print(out/'report.md',f'종료 코드 {code}',flush=True)
    return code


if __name__ == '__main__':
    raise SystemExit(main())

