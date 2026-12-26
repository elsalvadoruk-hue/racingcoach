import ast
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import full_check as fc

ALL = list(fc.STEPS)


def row(status, step='backend', **kw):
    return fc.result(step, 'x', status, **kw)


class FullCheckTests(unittest.TestCase):
    def test_only_a_complete_run_without_failures_is_a_pass(self):
        good = [row(fc.PASS, step) for step in ALL]
        self.assertEqual(fc.exit_code(good[:-1], [], ALL), 2)      # chosen, but not one row came back
        for rows, changed, selected, code in (
                (good, [], ALL, 0), (good, [], ALL[:-1], 2), ([], [], ALL, 2), (good + [row(fc.SKIP)], [], ALL, 2),
                (good + [row(fc.FAIL)], [], ALL, 1), (good + [row(fc.FAIL), row(fc.SKIP)], [], ALL, 1),
                (good, ['src/App.js'], ALL, 1)):
            self.assertEqual(fc.exit_code(rows, changed, selected), code)

    def test_undefined_names(self):
        for source, expected in (
                ('def f():\n    return gone', ['gone']),
                ('def g():\n    gone = 1\ndef f():\n    return gone', ['gone']),
                ('def g():\n    global late\n    late = 1\ndef f():\n    return late', []),
                ('import os\nx = [os.sep for y in ()]\ndef f(a, *b, **c):\n    return a, b, c, x, len, __file__', []),
                ('class A:\n    b = 1\n    c = b\n    def d(self):\n        return __class__', []),
                ('try:\n    import x\nexcept ImportError as e:\n    x = e\nprint(x)', []),
                ('from os import *\nprint(sep)', []), ('print(gone)', ['gone'])):
            self.assertEqual(fc.undefined(source, 'a.py'), expected, source)

    def test_imports_of_removed_names(self):
        modules = {'here': {'kept'}, 'pack': set(), 'pack.child': set(), 'dynamic': None}
        for source, bad in (('from here import kept', []), ('def f():\n    from here import gone', ['here.gone']),
                            ('from pack import child', []), ('from dynamic import anything', []),
                            ('from json import whatever', [])):
            self.assertEqual([n for _, n in fc.missing_imports(ast.parse(source), modules)], bad, source)

    def test_real_modules(self):
        """unittest, pytest functions, an empty file, a failure, a crash and a hang."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'out').mkdir()
            sources = dict(
                test_a=('import os,unittest\nclass T(unittest.TestCase):\n def test(self):\n'
                        '  self.assertNotIn("GEMINI_KEY", os.environ)\n'
                        '  self.assertEqual(os.environ["IRACING_AI_ENABLED"], "0")', fc.PASS),
                test_b=('def test():\n assert 1', fc.PASS), test_c=('', fc.SKIP),
                test_d=('def test():\n assert 0', fc.FAIL),
                test_g=('import unittest\nclass T(unittest.TestCase):\n def test(self):\n  pass\ndef test_b():\n assert 0', fc.FAIL),
                test_h=('class TestPlain:\n def test(self):\n  assert 0', fc.FAIL), test_e=('import nowhere', fc.FAIL),
                test_i=('import unittest\nclass T(unittest.TestCase):\n def test(self):\n  pass\n'
                        'class TestBad(object):\n def test_b(self):\n  assert 0', fc.FAIL),
                test_j=('import unittest\nclass Mixin:\n def test_b(self):\n  assert 0\n'
                        'class T(unittest.TestCase):\n def test(self):\n  pass\nclass TestBad(Mixin):\n pass', fc.FAIL),
                test_k=('class TestBad(object):\n def test_b(self):\n  assert 0', fc.FAIL),
                test_l=('import unittest\nif True:\n def test_b():\n  assert 0\nclass T(unittest.TestCase):\n def test(self):\n  pass',
                        fc.FAIL),
                test_m=('import unittest\nclass BaseTestCase:\n pass\nclass T(unittest.TestCase):\n def test(self):\n  pass\n'
                        'class TestBad(BaseTestCase):\n def test_b(self):\n  assert 0', fc.FAIL),
                test_f=('import time\ntime.sleep(60)', fc.FAIL))
            with patch.dict(os.environ, GEMINI_KEY='secret'):
                for name, (source, expected) in sources.items():
                    (root / f'{name}.py').write_text(source)
                    with patch.object(fc, 'MODULE_TIMEOUT_S', 3 if name == 'test_f' else 60):  # a hang
                        got = fc.python_module('backend', name, root, root / 'out')
                    self.assertEqual(got['status'], expected, got)
                    self.assertTrue((root / 'out' / f'backend-{name}.log').is_file())
            self.assertIn('중단', got['detail'])

    def test_skipped_classes_and_subtests_do_not_hide_what_ran(self):
        head = 'import unittest\nclass T(unittest.TestCase):\n def test(self):\n  pass\n'
        for source, expected in ((head + 'class U(unittest.TestCase):\n @classmethod\n def setUpClass(c):\n'
                                  '  raise unittest.SkipTest("x")\n def test(self):\n  pass', (fc.PASS, 1, 1)),
                                 (head + ' def test_s(self):\n  self.skipTest("x")', (fc.PASS, 1, 1)),
                                 (head + ' def test_s(self):\n  for i in range(3):\n   with self.subTest(i):\n'
                                  '    self.skipTest("x")', (fc.PASS, 1, 1)),
                                 ('import unittest\nclass U(unittest.TestCase):\n @classmethod\n def setUpClass(c):\n'
                                  '  raise unittest.SkipTest("x")\n def test(self):\n  pass', (fc.SKIP, 0, 1)),
                                 # Its own data may have the name that unittest gives the test of a subtest.
                                 ('import unittest\nclass T(unittest.TestCase):\n test_case = None\n @unittest.skip("x")\n'
                                  ' def test_s(self):\n  pass', (fc.SKIP, 0, 1)),
                                 ('import unittest\nclass T(unittest.TestCase):\n def setUp(self):\n  self.test_case = {}\n'
                                  ' def test_s(self):\n  self.skipTest("x")', (fc.SKIP, 0, 1)),
                                 (head.replace('pass', 'for i in range(3):\n   with self.subTest(i):\n    self.skipTest("x")'),
                                  (fc.SKIP, 0, 1)),
                                 (head.replace('pass', 'for i in range(3):\n   with self.subTest(i):\n    if i < 2:\n     self.skipTest("x")'),
                                  (fc.PASS, 1, 1))):
            with TemporaryDirectory() as tmp:
                (Path(tmp) / 'test_m.py').write_text(source)
                got = fc.python_module('backend', 'test_m', tmp, Path(tmp))
            self.assertEqual((got['status'], got['ran'], got['skipped']), expected, source)

    def test_every_kind_of_test_in_a_module_runs_once(self):
        support = ('import unittest\nclass BaseTestCase(unittest.TestCase):\n pass\nclass TestCase:\n pass\n'
                   'def load_tests(loader, tests, pattern):\n tests.addTest(unittest.FunctionTestCase(lambda: 1/0))\n return tests\n')
        good = 'import os, pytest, threading, time, unittest\nclass Good(unittest.TestCase):\n def test_ok(self):\n  pass\n'
        fixture = '@pytest.fixture\ndef verify():\n yield\n assert False\n@pytest.mark.usefixtures("verify")\n'
        cases = [
            # What only unittest runs.
            ('from support import *\nclass TestGood(BaseTestCase):\n def test_ok(self):\n  pass', (fc.FAIL, 2, 0)),
            (good + 'class TestHelper:\n pass\ndef load_tests(loader, tests, pattern):\n'
             ' tests.addTest(unittest.FunctionTestCase(lambda: None))\n return tests', (fc.PASS, 2, 0)),
            (good + 'def load_tests(loader, tests, pattern):\n return unittest.TestSuite()', (fc.PASS, 1, 0)),
            (good + 'class More(unittest.TestCase):\n __test__ = False\n def runTest(self):\n  self.fail("x")', (fc.FAIL, 2, 0)),
            (good + ' def test_b(self):\n  self.fail("x")\n test_b.__test__ = False', (fc.FAIL, 2, 0)),
            (good + ' def test_s(self):\n  with self.subTest(0):\n   self.skipTest("x")\n  with self.subTest(1):\n   self.fail("x")',
             (fc.FAIL, 2, 1)),
            ('import os\n' + good + 'def setUpModule():\n unittest.addModuleCleanup(lambda: 1/0)', (fc.FAIL, 1, 0)),
            (good + 'from support import BaseTestCase\nclass TestBad(BaseTestCase):\n __test__ = False\n def test_b(self):\n  pass',
             (fc.PASS, 2, 0)),
            # What only pytest runs.
            (good + 'from support import TestCase\nclass TestBad(TestCase):\n def test_b(self):\n  assert 0', (fc.FAIL, 2, 0)),
            (good + 'class TestGroup:\n class TestBad:\n  def test_b(self):\n   assert 0', (fc.FAIL, 2, 0)),
            (good + fixture + 'class TestMore(unittest.TestCase):\n def test_m(self):\n  pass', (fc.FAIL, 2, 0)),
            (good + '@pytest.fixture\ndef test_data():\n return 41\ndef test_value(test_data):\n assert test_data == 41', (fc.PASS, 2, 0)),
            (good + 'def test_b():\n pass\nclass TestPlain:\n def test_c(self):\n  pass\nclass TestHelper:\n pass', (fc.PASS, 3, 0)),
            (good + '@pytest.mark.parametrize("n", [1, 2])\ndef test_p(n):\n assert n < 2', (fc.FAIL, 3, 0)),
            (good + '@pytest.mark.xfail\ndef test_x():\n assert 0', (fc.PASS, 1, 1)),
            # Neither printed text nor an early way out looks like a result.
            ('import unittest\nprint("12 passed")\n@unittest.skip("x")\nclass T(unittest.TestCase):\n def test_one(self):\n  pass',
             (fc.SKIP, 0, 1)),
            (good + 'def test_out():\n os._exit(0)', (fc.FAIL, 1, 0)),
            (good + 'def test_b():\n assert 0\ndef test_end():\n pytest.exit("x", returncode=0)', (fc.FAIL, 2, 0)),
            (good + 'def test_end():\n pytest.exit("x", returncode=5)\ndef test_z():\n pass', (fc.FAIL, 1, 0)),
            (good + ' def test_z(self):\n  threading.Thread(target=time.sleep, args=(60,)).start()\n  self.fail("x")\ndef test_ok():\n pass',
             (fc.FAIL, 3, 0))]
        for source, expected in cases:
            with TemporaryDirectory() as tmp, patch.object(fc, 'MODULE_TIMEOUT_S', 8 if 'Thread(' in source else 60):
                (Path(tmp) / 'support.py').write_text(support)
                (Path(tmp) / 'test_m.py').write_text(source)
                got = fc.python_module('backend', 'test_m', tmp, Path(tmp))
            self.assertEqual((got['status'], got['ran'], got['skipped']), expected, (source, got['detail']))

    def test_a_run_that_is_broken_off_is_not_an_empty_one(self):
        good = 'import pytest, unittest\nclass Good(unittest.TestCase):\n def test_ok(self):\n  pass\n'
        for code in (0, 5):
            stop = f'pytest.exit("x", returncode={code})'
            for conftest, source in ((f'import pytest\ndef pytest_collection(session):\n {stop}', good + 'def test_b():\n assert 0'),
                                     ('', good + f'@pytest.fixture\ndef end():\n yield\n {stop}\ndef test_b(end):\n pass'),
                                     ('', good + stop)):
                with TemporaryDirectory() as tmp:
                    (Path(tmp) / 'conftest.py').write_text(conftest)
                    (Path(tmp) / 'test_m.py').write_text(source)
                    self.assertEqual(fc.python_module('backend', 'test_m', tmp, Path(tmp))['status'], fc.FAIL, (conftest, source))

    def test_a_missing_runner_is_reported_as_not_run(self):
        with patch.object(fc.importlib.util, 'find_spec', lambda _: None):
            for source, expected in (('import unittest\nclass T(unittest.TestCase):\n def test(self):\n  pass', (fc.SKIP, 1)),
                                     ('import unittest\nclass T(unittest.TestCase):\n def test(self):\n  1/0', (fc.FAIL, 1))):
                with TemporaryDirectory() as tmp:
                    (Path(tmp) / 'test_m.py').write_text(source)
                    got = fc.python_module('backend', 'test_m', tmp, Path(tmp))
                self.assertEqual((got['status'], got['ran']), expected)

    def test_screen_results(self):
        def suite(name, *states):
            return dict(name=name, status='failed' if 'failed' in states else 'passed', message='',
                        assertionResults=[dict(status=s, fullName=s) for s in states])

        def judge(batch, code, success, *suites):
            states = [t['status'] for s in suites for t in s['assertionResults']]
            with TemporaryDirectory() as tmp:
                path = Path(tmp) / 'r.json'
                path.write_text(json.dumps(dict(
                    success=success, numPassedTests=states.count('passed'), numFailedTests=states.count('failed'),
                    numPendingTests=states.count('pending'), testResults=suites)))
                return fc.screen_result(batch, code, 'log', path, 1)
        good = suite('a', 'passed', 'pending')
        got = judge(['a'], 0, True, good)
        self.assertEqual((got['status'], got['ran'], got['skipped']), (fc.PASS, 1, 1))
        self.assertEqual(judge(['a', 'b'], 0, True, good)['status'], fc.FAIL)  # one file vanished
        self.assertEqual(judge(['a'], 1, False, suite('a', 'failed'))['status'], fc.FAIL)
        self.assertEqual(judge(['a'], 0, True, suite('a', 'pending'))['status'], fc.SKIP)
        self.assertEqual(fc.screen_result(['a'], 1, 'crash', Path('nowhere.json'), 1)['status'], fc.FAIL)

    def test_a_replay_that_judged_nothing_is_not_a_pass(self):
        def judge(code, *statuses, source='replay', session='Race'):
            with TemporaryDirectory() as tmp:
                path = Path(tmp) / 'r.json'
                path.write_text(json.dumps(dict(runs=[dict(
                    session=session, fuel=[dict(status=s, details=dict(source=source)) for s in statuses])])))
                return fc.drive_result(code, '', path, 1)['status']
        self.assertEqual(judge(0, 'observed'), fc.PASS)
        self.assertEqual(judge(0), fc.SKIP)
        self.assertEqual(judge(0, 'unknown'), fc.SKIP)
        self.assertEqual(judge(0, 'observed', source='history'), fc.SKIP)
        self.assertEqual(judge(0, 'observed', session='Practice'), fc.SKIP)
        self.assertEqual(judge(1, 'review', 'observed'), fc.FAIL)
        self.assertEqual(judge(2, 'observed'), fc.FAIL)
        self.assertEqual(judge(None, 'observed'), fc.FAIL)
        for defect in ('review', 'error'):
            self.assertEqual(judge(0, 'observed', defect), fc.FAIL)
        self.assertEqual(judge(0, 'limited', 'observed'), fc.SKIP)
        self.assertEqual(fc.drive_result(2, 'crash', Path('nowhere.json'), 1)['status'], fc.FAIL)
        missing, = fc.drive(fc.argparse.Namespace(local=None), None)
        self.assertEqual(missing['status'], fc.SKIP)

    def test_limits_and_unknowns_are_not_counted_as_passed(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'r.json'
            path.write_text(json.dumps(dict(runs=[dict(
                session='Race', fuel=[dict(status=s, details={}) for s in ('observed', 'limited', 'limited', 'unknown')])])))
            got = fc.drive_result(0, '', path, 1)
        self.assertEqual((got['status'], got['ran'], got['skipped']), (fc.SKIP, 1, 3))  # a lap too much is never a pass
        self.assertIn('연료는 맞음 1건, 한 랩분 초과 2건, 미검증 1건', got['detail'])

    def test_a_file_that_can_never_run_fails(self):
        for source in ('return 1', 'break', 'def f():\n nonlocal x'):
            with TemporaryDirectory() as tmp, patch.object(fc, 'ROOT', Path(tmp)), \
                    patch.object(fc, 'BACKEND', Path(tmp) / 'iRacing_Backend'):
                fc.BACKEND.mkdir()
                (fc.BACKEND / 'bad.py').write_text(source)
                self.assertEqual(next(fc.static(None, None))['status'], fc.FAIL, source)

    def test_a_step_that_finds_nothing_is_not_a_pass(self):
        with TemporaryDirectory() as tmp, patch.object(fc, 'fingerprints', dict), \
                patch.object(fc, 'static', lambda *_: iter(())), patch('builtins.print'):
            self.assertEqual(fc.main(['--only', 'static', '--out', str(Path(tmp) / 'new')]), 2)
            self.assertIn('찾지 못했습니다', (Path(tmp) / 'new' / 'report.md').read_text(encoding='utf8'))

    def test_a_file_changed_during_the_check_is_reported(self):
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / 'new'
            pins = iter([{'a': '1', 'b': '2'}, {'a': '1', 'b': '3', 'c': '4'}])
            with patch.object(fc, 'fingerprints', lambda: next(pins)), \
                    patch.object(fc, 'static', lambda *_: iter([row(fc.PASS, 'static')])), patch('builtins.print'):
                self.assertEqual(fc.main(['--only', 'static', '--out', str(out)]), 1)
            report = json.loads((out / 'result.json').read_bytes())
            self.assertEqual((report['changed'], report['code']), (['b', 'c'], 1))
            self.assertIn('실패 있음', (out / 'report.md').read_text(encoding='utf8'))
            with patch('sys.stderr'), self.assertRaises(SystemExit):
                fc.main(['--out', str(out)])

    def test_lint_is_strict_for_the_product_only(self):
        def lint(name, *rules):
            return fc.lint_problems(json.dumps([dict(filePath=f'C:/x/{name}', messages=[
                dict(ruleId=r, line=1, message='m') for r in rules])]))
        self.assertEqual(lint('a.test.js', 'jest/valid-expect', 'testing-library/no-container', 'import/first'), (1, []))
        for name, rule in (('a.js', 'import/first'), ('a.jsx', 'no-unused-vars'), ('a.test.js', 'no-undef'), ('a.test.jsx', None)):
            self.assertEqual(len(lint(name, rule)[1]), 1, (name, rule))
        self.assertEqual(fc.lint_problems('Oops'), (0, []))

    def test_missing_node_is_reported_as_not_run(self):
        with patch.object(fc.shutil, 'which', lambda _: None):
            self.assertEqual([r['status'] for r in fc.screen(None, None)], [fc.SKIP])


if __name__ == '__main__':
    unittest.main()
