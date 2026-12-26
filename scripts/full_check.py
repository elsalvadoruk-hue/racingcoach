"""One command for the whole code base. Run with python -B -X utf8 -m scripts.full_check --help.

What did not run is reported as not run. It never counts as a pass.
"""
import argparse
import ast
import builtins
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import symtable
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / 'iRacing_Backend'
STEPS = dict(static='정적 검사', backend='백엔드 시험', scripts='도구 시험', screen='화면 시험', drive='실주행 재생')
PASS, FAIL, SKIP = '통과', '실패', '미실행'
MODULE_TIMEOUT_S, SCREEN_TIMEOUT_S, DRIVE_TIMEOUT_S = 600, 1500, 3000
SCREEN_BATCH = 25
TEST_STYLE = {'import/first', 'no-loop-func', 'no-new-func', 'no-unused-vars', 'react-hooks/rules-of-hooks', 'unicode-bom'}
IMPLICIT = set(dir(builtins)) | {'__file__', '__name__', '__doc__', '__spec__', '__package__', '__path__', '__loader__',
                                '__builtins__', '__annotations__', '__debug__', '__class__', '__module__', '__qualname__'}


def result(step, name, status, *, ran=0, skipped=0, detail='', seconds=0.):
    return dict(step=step, name=name, status=status, ran=ran, skipped=skipped, detail=detail, seconds=round(seconds, 1))


def product_files():
    """Everything a build or a test reads. Logs, data and dependencies are not source."""
    found = [*BACKEND.glob('*.py'), *BACKEND.glob('tire_reader/*.py'), *BACKEND.glob('*.json'),
             *(ROOT / 'scripts').rglob('*.py'), *(ROOT / 'scripts').glob('*.js'),
             *(p for p in (ROOT / 'src').rglob('*') if p.is_file()), *(ROOT / 'manual').glob('*.md')]
    found += [p for name in ('package.json', 'package-lock.json') if (p := ROOT / name).is_file()]
    return sorted(p for p in set(found) if '__pycache__' not in p.parts)


def fingerprints():
    return {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in product_files()}


# --- static ---------------------------------------------------------------------------------------------------

def _tables(table):
    yield table
    for child in table.get_children():
        yield from _tables(child)


def _defined(source, name):
    """Names the module itself has, or None when a star import or __getattr__ hides them."""
    top = symtable.symtable(source, name, 'exec')
    names = {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
    for table in _tables(top):
        names.update(s.get_name() for s in table.get_symbols() if s.is_declared_global() and s.is_assigned())
    star = any(isinstance(n, ast.ImportFrom) and any(a.name == '*' for a in n.names) for n in ast.walk(ast.parse(source)))
    return None if star or '__getattr__' in names else names


def undefined(source, name):
    """Global names that nothing in the module defines. A NameError waiting for its first use."""
    known = _defined(source, name)
    if known is None:
        return []
    top = symtable.symtable(source, name, 'exec')
    return sorted({s.get_name() for table in _tables(top) for s in table.get_symbols()
                   if s.is_referenced() and (table is top or s.is_global())} - known - IMPLICIT)


def missing_imports(tree, modules):
    """from local_module import gone. Imports inside functions fail only when they are finally called."""
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and not node.level and node.module in modules:
            names = modules[node.module]
            for alias in node.names if names is not None else ():
                if alias.name != '*' and alias.name not in names and f'{node.module}.{alias.name}' not in modules:
                    yield node.lineno, f'{node.module}.{alias.name}'


def static(_args, _out):
    began, problems, trees, modules = time.monotonic(), [], {}, {}
    files = [*BACKEND.glob('*.py'), *BACKEND.glob('tire_reader/*.py'), *(ROOT / 'scripts').rglob('*.py')]
    files = [p for p in files if '__pycache__' not in p.parts]
    for path in files:
        label = path.relative_to(ROOT).as_posix()
        try:
            source = path.read_text(encoding='utf-8-sig')
            tree = trees[path, label] = ast.parse(source, label)
            compile(source, label, 'exec', dont_inherit=True)  # a stray return or break parses, but never runs
            problems += [f'{label}: 정의되지 않은 이름 {name}' for name in undefined(source, label)]
        except (SyntaxError, UnicodeError) as exc:
            problems.append(f'{label}: {type(exc).__name__} {exc}')
            continue
        parts = path.relative_to(BACKEND if BACKEND in path.parents else ROOT).with_suffix('').parts
        modules['.'.join(parts[:-1] if parts[-1] == '__init__' else parts)] = _defined(source, label)
    for (path, label), tree in trees.items():
        problems += [f'{label}:{line}: 없는 이름을 가져옵니다 {name}' for line, name in missing_imports(tree, modules)]
    yield result('static', '파이썬 문법과 이름', FAIL if problems else PASS, ran=len(files), detail='\n'.join(problems),
                 seconds=time.monotonic() - began)
    began, lint, node = time.monotonic(), ROOT / 'node_modules/eslint/bin/eslint.js', shutil.which('node')
    if not node or not lint.is_file():
        yield result('static', '화면 코드 규칙(eslint)', SKIP, detail='Node.js나 node_modules가 없습니다.')
        return
    code, text = run([node, str(lint), 'src', '--ext', '.js,.jsx', '-f', 'json'], ROOT, dict(os.environ, NODE_ENV='test'),
                     MODULE_TIMEOUT_S)
    ran, problems = lint_problems(text)
    ok = code in (0, 1) and ran and not problems
    yield result('static', '화면 코드 규칙(eslint)', PASS if ok else FAIL, ran=ran,
                 detail='' if ok else '\n'.join(problems) or text[-2000:], seconds=time.monotonic() - began)


def lint_problems(text):
    """Every rule for the product. A test only fails for what could break it, not for how it is written."""
    try:
        files = json.loads(text[text.index('['):])
    except ValueError:
        return 0, []
    problems = []
    for item in files:
        path = Path(item['filePath'])
        test = re.search(r'\.test\.jsx?$', path.name)
        for m in item['messages']:
            rule = m.get('ruleId') or '문법 오류'
            if not (test and (rule in TEST_STYLE or rule.startswith(('jest/', 'testing-library/')))):
                problems.append(f"{path.name}:{m.get('line')}: {rule} {m['message']}")
    return len(files), problems


# --- running tests --------------------------------------------------------------------------------------------

def run(command, folder, env, timeout):
    """Exit code and combined output. A test that hangs is stopped together with its children."""
    flags = dict(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == 'nt' else dict(start_new_session=True)
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(command, cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=output,
                                   stderr=subprocess.STDOUT, **flags)
        try:
            code = process.wait(timeout)
        except subprocess.TimeoutExpired:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/T', '/F', '/PID', str(process.pid)], capture_output=True)
            process.kill()
            process.wait()
            code = None
        output.seek(0)
        text = output.read().decode('utf-8', 'replace')
    return code, text if code is not None else text + f'\n{timeout}초 안에 끝나지 않아 중단했습니다.'


def private_env(folder):
    """No learned data, no network features, no sound. The same clean start for every module."""
    private = ('IRACING_', 'GARAGE61_', 'GOOGLE_', 'GEMINI_', 'LMU_', 'PYTEST_')
    env = {k: v for k, v in os.environ.items() if not k.startswith(private)}
    folder = Path(folder)
    for name in ('radio', 'spotter'):
        (folder / name).mkdir()
    env.update(IRACING_DATA_DIR=str(folder), IRACING_RADIO_AUDIO_DIR=str(folder / 'radio'),
               IRACING_SPOTTER_AUDIO_DIR=str(folder / 'spotter'), IRACING_TUNER_DB_PATH=str(folder / 'memory.sqlite3'),
               IRACING_VOICE_DB_PATH=str(folder / 'voice.sqlite3'), IRACING_FILE_INDEX_PATH=str(folder / 'files.sqlite3'),
               IRACING_AI_ENABLED='0', GARAGE61_AUTO_COLLECT='0', IRACING_IMPORT_LEGACY='0', HF_HUB_OFFLINE='1',
               PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1', CI='true')
    return env


# Neither runner covers the other: pytest skips load_tests, module cleanups and what follows a skipped subtest, unittest
# knows no functions, plain classes or fixtures. So every module runs whole under both, and both have to succeed.
# Each writes the names it ran into a file at its very end: nothing the tests print can change them.
UNITTEST = r"""
import json, sys, unittest
ran, skipped = set(), set()
class Result(unittest.TextTestResult):
    test, out, done, left = None, False, 0, 0
    def startTest(self, test):
        self.test, self.out, self.done, self.left = test, False, 0, 0
        super().startTest(test)
    def addSkip(self, test, reason):
        # pytest names the tests of a class or module that is skipped as a whole
        self.out |= test is self.test
        self.left += test is not self.test and isinstance(test, unittest.TestCase)
        super().addSkip(test, reason)
    def addSubTest(self, test, subtest, error):
        self.done += 1
        super().addSubTest(test, subtest, error)
    def stopTest(self, test):
        if not self.out and (self.done or not self.left):      # subtests that were all skipped tested nothing
            ran.add(test.id())
        if self.out or self.left:
            skipped.add(test.id())
        super().stopTest(test)
class Runner(unittest.TextTestRunner):
    resultclass = Result
    def run(self, test):
        result = super().run(test)
        with open(sys.argv[1], 'w') as out:
            json.dump(dict(ran=sorted(ran), skipped=sorted(skipped), whole=result.wasSuccessful()), out)
        return result
unittest.main(module=None, argv=['python -m unittest', sys.argv[2]], testRunner=Runner)
"""
PYTEST = r"""
import json, sys, unittest
import pytest
class Tally:
    def __init__(self):
        self.names, self.ran, self.skipped, self.failed, self.ended = {}, set(), set(), False, False
    def pytest_collection_finish(self, session):
        for item in session.items:
            case = getattr(item, 'cls', None)
            case = case if case and issubclass(case, unittest.TestCase) else None
            self.names[item.nodeid] = f'{case.__module__}.{case.__qualname__}.{item.name}' if case else item.nodeid
    def pytest_runtest_logreport(self, report):
        self.failed |= report.failed
        if report.failed or report.when == 'call' and not report.skipped:
            self.ran.add(self.names[report.nodeid])
        elif report.skipped:
            self.skipped.add(self.names[report.nodeid])
    @pytest.hookimpl(wrapper=True)
    def pytest_runtestloop(self):
        done = yield                                           # raises when the run is broken off, whatever its exit code
        self.ended = True
        return done
    def pytest_sessionfinish(self):
        whole = self.ended and not self.failed and set(self.names.values()) <= self.ran | self.skipped
        with open(sys.argv[1], 'w') as out:
            json.dump(dict(ran=sorted(self.ran), skipped=sorted(self.skipped - self.ran), whole=whole), out)
sys.exit(pytest.main(['-q', '-s', '-p', 'no:cacheprovider', '-o', 'consider_namespace_packages=true', sys.argv[2]],
                     plugins=[Tally()]))
"""


def python_run(source, target, folder):
    """(whether everything collected ran without a failure, its tally, output)"""
    with tempfile.TemporaryDirectory(prefix='full-check-', ignore_cleanup_errors=True) as private, \
            tempfile.TemporaryDirectory(prefix='full-check-', ignore_cleanup_errors=True) as own:
        path = Path(own) / 'tally.json'
        code, text = run([sys.executable, '-B', '-c', source, str(path), target], folder, private_env(private), MODULE_TIMEOUT_S)
        tally = json.loads(path.read_bytes()) if path.is_file() else None
    # 5: the runner found nothing of its kind
    return code in (0, 5) and tally is not None and tally['whole'], tally or dict(ran=[], skipped=[]), text


def python_module(step, name, folder, out):
    began, status, detail = time.monotonic(), PASS, ''
    path = str(Path(*name.split('.')).with_suffix('.py'))
    runs = [python_run(UNITTEST, name, folder)]
    if importlib.util.find_spec('pytest'):
        runs.append(python_run(PYTEST, path, folder))
    else:
        status, detail = SKIP, 'pytest가 없어 pytest 형식의 시험은 돌리지 못했습니다.'
    text = '\n'.join(text for _, _, text in runs)
    (out / f'{step}-{name}.log').write_text(text, encoding='utf8')
    ran, skipped = (set().union(*(tally[key] for _, tally, _ in runs)) for key in ('ran', 'skipped'))
    failed = [text for ok, _, text in runs if not ok]
    if failed:
        lines = re.findall(r'^(?:FAIL|ERROR|FAILED|E  ).*|^\w*(?:Error|Exception): .*|.*중단했습니다\.$', '\n'.join(failed), re.M)
        status, detail = FAIL, '\n'.join(lines[:40]) or failed[0][-2000:] or '시험이 끝까지 돌지 않았습니다.'
    elif not ran:
        status, detail = SKIP, detail or '실행된 시험이 0건입니다.'
    # A test that only one runner could start did run. A test with a skipped subtest counts as both.
    partly = set(runs[0][1]['ran']) & set(runs[0][1]['skipped'])
    return result(step, name, status, ran=len(ran), skipped=len(skipped - ran | partly), detail=detail,
                  seconds=time.monotonic() - began)


def python_step(step, names, folder, args, out):
    with ThreadPoolExecutor(args.workers) as pool:
        yield from pool.map(lambda name: python_module(step, name, folder, out), names)


def backend(args, out):
    names = [p.stem for p in sorted(BACKEND.glob('test_*.py'))]
    yield from python_step('backend', names, BACKEND, args, out)


def scripts(args, out):
    folder = ROOT / 'scripts'
    yield from python_step('scripts', [p.stem for p in sorted(folder.glob('test_*.py'))], folder, args, out)
    packages = [f'scripts.{p.parent.name}.{p.stem}' for p in sorted(folder.glob('*/test_*.py'))]
    yield from python_step('scripts', packages, ROOT, args, out)


def screen(args, out):
    files = [p.relative_to(ROOT).as_posix() for p in sorted((ROOT / 'src').rglob('*.test.js*'))]
    node, runner = shutil.which('node'), ROOT / 'node_modules/react-scripts/scripts/test.js'
    if not node or not runner.is_file():
        yield result('screen', f'화면 시험 {len(files)}개 파일', SKIP, detail='Node.js나 node_modules가 없습니다.')
        return
    # Small batches keep one worker from collecting the memory of two hundred files.
    for n in range(0, len(files), SCREEN_BATCH):
        batch, began = files[n:n + SCREEN_BATCH], time.monotonic()
        report = out / f'screen-{n // SCREEN_BATCH + 1}.json'
        code, text = run([node, str(runner), '--watchAll=false', f'--maxWorkers={min(3, args.workers)}', '--json',
                          f'--outputFile={report}', '--runTestsByPath', *batch], ROOT, dict(os.environ, CI='true'),
                         SCREEN_TIMEOUT_S)
        (out / f'screen-{n // SCREEN_BATCH + 1}.log').write_text(text, encoding='utf8')
        yield screen_result(batch, code, text, report, time.monotonic() - began)


def screen_result(batch, code, text, report, seconds):
    name = f'{batch[0]} 외 {len(batch) - 1}개' if len(batch) > 1 else batch[0]
    try:
        data = json.loads(report.read_bytes())
    except (OSError, ValueError):
        return result('screen', name, FAIL, detail=text[-2000:] or '결과 파일이 없습니다.', seconds=seconds)
    ran, skipped = data['numPassedTests'] + data['numFailedTests'], data['numPendingTests'] + data.get('numTodoTests', 0)
    bad = [f"{Path(s['name']).name}: {t['fullName']}" for s in data['testResults'] for t in s['assertionResults']
           if t['status'] == 'failed']
    bad += [f"{Path(s['name']).name}: {s['message'][:500]}" for s in data['testResults']
            if s['status'] == 'failed' and not s['assertionResults']]
    if len(data['testResults']) != len(batch):
        bad.append(f"{len(batch)}개 파일 중 {len(data['testResults'])}개만 실행됐습니다.")
    ok = code == 0 and data['success'] and not bad
    return result('screen', name, (PASS if ran else SKIP) if ok else FAIL, ran=ran, skipped=skipped,
                  detail='\n'.join(bad) if bad else '' if ok else text[-2000:], seconds=seconds)


def drive(args, out):
    if not args.local:
        yield result('drive', '연료 추천 재생', SKIP, detail='--local로 주행 기록 폴더를 지정하지 않았습니다.')
        return
    began = time.monotonic()
    command = [sys.executable, '-B', '-X', 'utf8', '-m', 'scripts.drive_audit', '--local', str(args.local),
               '--workers', str(args.workers), '--out', str(out / 'drive'),
               *(['--telemetry', str(args.telemetry)] if args.telemetry else []),
               *(x for run_id in args.run for x in ('--run', run_id))]
    code, text = run(command, ROOT, dict(os.environ), DRIVE_TIMEOUT_S)
    yield drive_result(code, text, out / 'drive' / 'result.json', time.monotonic() - began)


DRIVE_STATUS = dict(observed='맞음', review='결함 의심', limited='한 랩분 초과', unknown='미검증', error='재생 오류')


def drive_result(code, text, path, seconds):
    name = '연료 추천 재생'
    try:
        races = [r for r in json.loads(path.read_bytes())['runs'] if r.get('session') == 'Race']
        fuel = [x['status'] for r in races for x in r.get('fuel', ()) if x['details'].get('source') != 'history']
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return result('drive', name, FAIL, detail=text[-2000:] or '재생 결과를 읽지 못했습니다.', seconds=seconds)
    summary = ', '.join(f'{label} {n}건' for key, label in DRIVE_STATUS.items() if (n := fuel.count(key)))
    detail = (f"경기 {len(races)}개. 연료는 {summary or '재생 없음'}. "
              '한 랩분 초과와 미검증은 통과로 세지 않고 건너뜀에 넣습니다.')
    counted = dict(ran=fuel.count('observed'), skipped=fuel.count('limited') + fuel.count('unknown'), seconds=seconds)
    if code != 0 or 'review' in fuel or 'error' in fuel:
        return result('drive', name, FAIL, detail=f'{detail} 종료 코드 {code}. drive/report.md를 확인하세요.', **counted)
    # A successful process alone proves nothing. A lap too much is never a pass.
    return result('drive', name, PASS if counted['ran'] and 'limited' not in fuel else SKIP, detail=detail, **counted)


# --- report ---------------------------------------------------------------------------------------------------

def exit_code(rows, changed, selected):
    if changed or any(r['status'] == FAIL for r in rows):
        return 1
    # A chosen step without a single row did not run either.
    missing = set(STEPS) - {r['step'] for r in rows}
    return 2 if set(selected) != set(STEPS) or missing or any(r['status'] == SKIP for r in rows) else 0


def write(rows, changed, selected, pins, out):
    code = exit_code(rows, changed, selected)
    verdict = {0: '전체 통과', 1: '실패 있음', 2: '실패는 없지만 확인하지 못한 항목이 있음'}[code]
    lines = ['# 전체 코드 검사', '', f'결과: **{verdict}** (종료 코드 {code})', '',
             '미실행은 통과가 아닙니다. 건너뜀은 시험이 스스로 제외한 건수입니다.', '',
             '| 단계 | 통과 | 실패 | 미실행 | 실행 건수 | 건너뜀 | 걸린 시간 합 |', '|---|---:|---:|---:|---:|---:|---:|']
    for step, title in STEPS.items():
        mine = [r for r in rows if r['step'] == step]
        if step not in selected:
            lines.append(f'| {title} | - | - | 선택 안 함 | - | - | - |')
            continue
        n = [sum(r['status'] == s for r in mine) for s in (PASS, FAIL, SKIP)]
        lines.append(f"| {title} | {n[0]} | {n[1]} | {n[2]} | {sum(r['ran'] for r in mine)} | "
                     f"{sum(r['skipped'] for r in mine)} | {round(sum(r['seconds'] for r in mine))}초 |")
    if changed:
        lines += ['', '## 검사 중에 바뀐 파일', '', '결과를 믿을 수 없으니 다시 실행하세요.', '', *(f'- {p}' for p in changed)]
    for status in (FAIL, SKIP):
        found = [r for r in rows if r['status'] == status]
        if found:
            lines += ['', f'## {status}']
            for r in found:
                lines += ['', f"### {STEPS[r['step']]} · {r['name']}", '', '```text', r['detail'].replace('```', "'''"), '```']
    drives = [r['detail'] for r in rows if r['step'] == 'drive' and r['status'] == PASS]
    lines += ['', *drives, '', f'검사한 파일 {len(pins)}개의 지문은 result.json에 있습니다.']
    (out / 'report.md').write_text('\n'.join(lines) + '\n', encoding='utf8')
    (out / 'result.json').write_text(json.dumps(dict(code=code, selected=list(selected), changed=changed, rows=rows, sources=pins),
                                                ensure_ascii=False, indent=1), encoding='utf8')
    return code, verdict


def main(argv=None):
    parser = argparse.ArgumentParser(description='전체 코드를 한 번에 검사합니다. 앱·게임·마이크·스피커를 켜지 않습니다.')
    parser.add_argument('--local', type=Path, help='실주행 재생에 쓸 주행 기록 폴더(data)')
    parser.add_argument('--telemetry', type=Path, help='iRacing 원본 텔레메트리(.ibt) 폴더')
    parser.add_argument('--run', action='append', default=[], help='재생할 실행 ID 앞부분. 여러 번 지정 가능')
    parser.add_argument('--only', action='append', choices=STEPS, help='일부 단계만 실행. 여러 번 지정 가능')
    parser.add_argument('--workers', type=int, choices=range(1, 13), default=min(6, max(1, (os.cpu_count() or 2) // 2)))
    parser.add_argument('--out', type=Path, help='새 결과 폴더')
    args = parser.parse_args(argv)
    for name in ('local', 'telemetry'):
        if (path := getattr(args, name)) and not path.is_dir():
            parser.error(f'폴더가 없습니다: {path}')
        elif path:
            setattr(args, name, path.resolve())
    out = (args.out or ROOT / 'logs' / datetime.now().strftime('full-check-%Y%m%d-%H%M%S')).resolve()
    if out.exists():
        parser.error('기존 결과는 보존합니다. 새 폴더를 지정하세요.')
    out.mkdir(parents=True)
    selected = [s for s in STEPS if not args.only or s in args.only]
    pins, rows = fingerprints(), []
    for step in selected:
        print(f'{STEPS[step]} 시작', flush=True)
        for row in globals()[step](args, out):
            rows.append(row)
            if row['status'] != PASS:
                print(f"  {row['status']} {row['name']}", flush=True)
        if not any(r['step'] == step for r in rows):
            rows.append(result(step, STEPS[step], SKIP, detail='실행할 시험을 하나도 찾지 못했습니다.'))
    after = fingerprints()
    changed = sorted(p for p in pins.keys() | after.keys() if pins.get(p) != after.get(p))
    code, verdict = write(rows, changed, selected, pins, out)
    print(out / 'report.md', verdict, f'종료 코드 {code}', flush=True)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
