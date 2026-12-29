"""Run the suite with network access blocked and check user data stays unchanged.

Usage (project root): .venv/Scripts/python.exe tests/run_offline.py
"""
from contextlib import ExitStack
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import sys
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex


def local_only(method):
    def connect(sock, address):
        # Windows asyncio uses a loopback socket pair internally.
        if isinstance(address, tuple) and ipaddress.ip_address(address[0]).is_loopback:
            return method(sock, address)
        raise AssertionError('Offline test: external network forbidden')
    return connect


def data_fingerprints():
    return {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in (ROOT / 'data').rglob('*') if p.is_file()}


def main(argv=None):
    started = time.perf_counter()
    cpu_started = time.process_time()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('modules', nargs='*', help='Optional test modules/classes, e.g. test_save_policy')
    parser.add_argument('--timings-json', type=Path, help='Write timing evidence to a new report file')
    args = parser.parse_args(argv)
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT / 'tests'))
    before = data_fingerprints()
    with ExitStack() as stack:
        for target in ('socket.getaddrinfo', 'socket.create_connection', 'socket.socket.sendto'):
            stack.enter_context(patch(target, side_effect=AssertionError('Offline test: network forbidden')))
        stack.enter_context(patch('socket.socket.connect', new=local_only(_connect)))
        stack.enter_context(patch('socket.socket.connect_ex', new=local_only(_connect_ex)))
        stack.enter_context(patch.dict(os.environ, {'TAVILY_ENABLE_NETWORK': '0'}))
        # 집 PC의 실제 자동 초안 폴더(주제 목록)가 시험 화면에 보이거나 바뀌지 않게 한다.
        stack.enter_context(patch('auto_daily.default_folder', return_value=ROOT / 'tests' / 'no-auto-daily-folder'))
        collected_at = time.perf_counter()
        suite = (unittest.defaultTestLoader.loadTestsFromNames(args.modules) if args.modules else
                 unittest.defaultTestLoader.discover(str(ROOT / 'tests')))
        collection_seconds = time.perf_counter() - collected_at
        from streamlit.testing.v1 import AppTest
        original_run = AppTest._run
        run_count = 0
        def counted_run(app, *a, **kw):
            nonlocal run_count
            run_count += 1
            return original_run(app, *a, **kw)
        stack.enter_context(patch.object(AppTest, '_run', new=counted_run))
        timings = []
        class TimedResult(unittest.TextTestResult):
            def startTest(self, test):
                self.test_started = time.perf_counter()
                self.initial_runs = run_count
                super().startTest(test)
            def stopTest(self, test):
                timings.append(dict(test=test.id(), seconds=time.perf_counter() - self.test_started,
                                    app_runs=run_count - self.initial_runs))
                super().stopTest(test)
        executing_at = time.perf_counter()
        result = unittest.TextTestRunner(verbosity=1, resultclass=TimedResult).run(suite)
        execution_seconds = time.perf_counter() - executing_at
    unchanged = before == data_fingerprints()
    print('User JSON / Tavily ledger unchanged:', unchanged)
    report = dict(wall_seconds=time.perf_counter() - started, collection_seconds=collection_seconds,
                  execution_seconds=execution_seconds, cpu_seconds=time.process_time() - cpu_started,
                  tests=result.testsRun, skipped=len(result.skipped), passed=result.wasSuccessful(),
                  user_data_unchanged=unchanged, app_runs=run_count, per_test=timings,
                  python=sys.version, command=sys.argv)
    print('Timing:', json.dumps({k: v for k, v in report.items() if k != 'per_test'}, ensure_ascii=True))
    if args.timings_json:
        target = args.timings_json.resolve()
        if target == ROOT / 'data' or ROOT / 'data' in target.parents:
            raise ValueError('Timing reports must not be written to user data')
        # Never overwrite an existing source, user file, or prior measurement.
        with target.open('x', encoding='utf-8') as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
    return 0 if result.wasSuccessful() and unchanged else 1


if __name__ == '__main__':
    sys.exit(main())
