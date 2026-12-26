"""구독 AI 근거 대조(subscription_review·review_providers·subscription_usage) Mock 테스트.

진짜 Claude CLI·네트워크는 쓰지 않는다. 가짜 claude 프로그램(tests/fixtures/fake_claude_cli.py)을 임시 폴더에
'claude'라는 이름으로 두고 실제 하위 프로세스로 실행해, 인자·환경변수·표준 입력·결과 검사를 확인한다.
"""
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import final_review as fr
import review_providers as rp
import simple_review as sr
import subscription_review as sub
import subscription_usage as usage
from test_simplify_2d import make_state

FAKE = Path(__file__).parent / 'fixtures' / 'fake_claude_cli.py'
POSIX_ONLY = unittest.skipIf(os.name == 'nt', '가짜 실행 파일(셔뱅 스크립트)은 POSIX에서만 실행된다. Windows는 집 PC에서 별도 확인')


def rows_of(state):
    fr.synchronize(state)
    return sr.fact_rows(state)


class FakeCli:
    """임시 폴더에 가짜 claude를 두고, PATH에는 그 폴더만 넣은 환경을 만든다."""

    def __init__(self, mode='ok'):
        self.stack = ExitStack()
        self.dir = Path(self.stack.enter_context(TemporaryDirectory()))
        target = self.dir / 'bin'
        target.mkdir()
        script = target / 'claude'
        script.write_text(f'#!{sys.executable}\n' + FAKE.read_text(encoding='utf-8'), encoding='utf-8')
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        (target / 'mode.txt').write_text(mode, encoding='utf-8')
        self.bin = target
        self.ledger = self.dir / 'state' / 'claude-review-v1' / 'usage.sqlite3'
        (self.dir / 'state').mkdir(mode=0o700)
        self.environ = {
            'PATH': str(target), 'HOME': str(self.dir), sub.ENV_SWITCH: 'claude_cli',
            'ANTHROPIC_API_KEY': 'sk-ant-test-should-never-reach-cli', 'ANTHROPIC_AUTH_TOKEN': 'token-x',
            'CLAUDE_CODE_OAUTH_TOKEN': 'oauth-x', 'CLAUDE_CODE_USE_BEDROCK': '1', 'ANTHROPIC_BASE_URL': 'http://x',
            'ANTHROPIC_PROFILE': 'p', 'GEMINI_API_KEY': 'g' * 30, 'OPENAI_API_KEY': 'o' * 30,
            'CLAUDE_CODE_RETRY_WATCHDOG': '1', 'CLAUDE_CODE_MAX_RETRIES': '10',
        }

    def calls(self):
        path = self.bin / 'calls.jsonl'
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()] if path.exists() else []

    def ledger_rows(self):
        if not self.ledger.exists():
            return []
        with closing(sqlite3.connect(self.ledger)) as db:
            return db.execute('SELECT provider, status, sentences FROM attempts').fetchall()

    def close(self):
        self.stack.close()


def public_ok(test):
    """고정 자료는 원본 추적 기록이 없어 '공개 확인'을 통과하지 못하므로, 그 확인만 통과로 바꾼다."""
    patcher = patch.object(sub, '_verify_public', lambda root, rows: None)
    patcher.start()
    test.addCleanup(patcher.stop)


class ProviderRegistryTests(unittest.TestCase):
    def test_fixed_list_and_unverified_provider_is_hidden(self):
        self.assertEqual([p.key for p in rp.visible()], ['claude_cli'])
        hidden = rp.Provider(key='codex_cli', label='x', recipient='x', vendor='openai', executable='codex',
                             request_model='x', ledger_name='codex-review-v1',
                             terms=rp.Terms(rp.TERMS_UNVERIFIED, '', (), ''), keep_env=(), set_env=(), forbidden_args=())
        self.assertEqual(rp.visible(rp.PROVIDERS + (hidden,)), rp.visible())
        with self.assertRaises(rp.ProviderError):
            rp.get('codex_cli', rp.PROVIDERS + (hidden,))
        self.assertIsNone(sub.active_provider({sub.ENV_SWITCH: 'codex_cli'}))
        self.assertIsNone(sub.active_provider({}))
        self.assertEqual(sub.active_provider({sub.ENV_SWITCH: 'claude_cli'}).key, 'claude_cli')

    def test_environment_is_allow_list_and_disables_retries(self):
        env = rp.CLAUDE_CLI.environment({'PATH': '/bin', 'ANTHROPIC_API_KEY': 'k', 'anthropic_auth_token': 't',
                                         'CLAUDE_CODE_OAUTH_TOKEN': 'o', 'CLAUDE_CODE_USE_VERTEX': '1',
                                         'GEMINI_API_KEY': 'g', 'CLAUDE_CODE_MAX_RETRIES': '10',
                                         'CLAUDE_CONFIG_DIR': '/c', 'HTTPS_PROXY': 'http://p'})
        self.assertEqual(env, {'PATH': '/bin', 'CLAUDE_CONFIG_DIR': '/c', 'CLAUDE_CODE_MAX_RETRIES': '0',
                               'DISABLE_AUTOUPDATER': '1', 'DISABLE_TELEMETRY': '1',
                               'CLAUDE_CODE_DISABLE_CLAUDE_MDS': '1', 'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1'})

    def test_personal_memory_files_are_never_sent(self):
        # 사용자 환경에서 0으로 켜 두어도(자동 메모리 강제 켜기) CLI에는 항상 끈 값으로 넘어간다.
        env = rp.CLAUDE_CLI.environment({'PATH': '/bin', 'CLAUDE_CODE_DISABLE_CLAUDE_MDS': '0',
                                         'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '0'})
        self.assertEqual(env['CLAUDE_CODE_DISABLE_CLAUDE_MDS'], '1')
        self.assertEqual(env['CLAUDE_CODE_DISABLE_AUTO_MEMORY'], '1')

    def test_run_arguments_turn_off_tools_and_never_use_bare(self):
        args = rp.claude_run_args({'type': 'object'}, '지시')
        self.assertNotIn('--bare', args)
        self.assertEqual(args[args.index('--tools') + 1], '')
        for flag in ('-p', '--strict-mcp-config', '--no-session-persistence', '--json-schema', '--disable-slash-commands'):
            self.assertIn(flag, args)
        with self.assertRaises(rp.ProviderError):
            rp.CLAUDE_CLI.check_args(args + ['--bare'])

    def test_only_subscription_login_passes(self):
        self.assertTrue(rp.claude_login_ok(json.dumps(dict(loggedIn=True, authMethod='claude.ai', apiProvider='firstParty'))))
        for status in (dict(loggedIn=True, authMethod='api_key'), dict(loggedIn=True, authMethod='api_key_helper'),
                       dict(loggedIn=True, authMethod='oauth_token'), dict(loggedIn=True, authMethod='third_party'),
                       dict(loggedIn=True, authMethod='claude.ai', apiProvider='bedrock'),
                       dict(loggedIn=False, authMethod='none')):
            with self.subTest(status=status), self.assertRaises(rp.ProviderError):
                rp.claude_login_ok(json.dumps(status))
        with self.assertRaises(rp.ProviderError):
            rp.claude_login_ok('not json')

    def test_extract_requires_success_and_structured_output(self):
        ok = dict(type='result', subtype='success', is_error=False, structured_output={'a': 1})
        self.assertEqual(json.loads(rp.claude_extract(json.dumps(ok))), {'a': 1})
        for bad in (dict(ok, is_error=True), dict(ok, subtype='error_max_turns'),
                    {k: v for k, v in ok.items() if k != 'structured_output'}, dict(ok, type='assistant')):
            with self.subTest(bad=bad), self.assertRaises(rp.ProviderError):
                rp.claude_extract(json.dumps(bad))


@POSIX_ONLY
class ExecuteWithFakeCliTests(unittest.TestCase):
    def setUp(self):
        public_ok(self)
        self.state = make_state()
        self.rows = rows_of(self.state)
        self.provider = rp.CLAUDE_CLI

    def cli(self, mode):
        fake = FakeCli(mode)
        self.addCleanup(fake.close)
        return fake

    def job(self):
        job, _ = sub.prepare(self.state, self.rows, None, self.provider)
        self.assertIsNotNone(job)
        return job

    def run_job(self, fake, job, consent='c-1'):
        with patch.dict(os.environ, fake.environ, clear=True):
            return sub.execute(job, consent, environ=fake.environ, ledger=fake.ledger)

    def test_success_one_run_strips_keys_and_validates_citations(self):
        fake = self.cli('ok')
        job = self.job()
        self.assertEqual(job['summary']['sentences'], 3)
        self.assertEqual(job['summary']['recipient'], 'Anthropic (Claude 구독)')
        result = self.run_job(fake, job)
        self.assertEqual(result['status'], 'needs_review')
        self.assertTrue(result['human_review_required'])
        calls = fake.calls()
        self.assertEqual([c['args'][:2] for c in calls], [['auth', 'status'], ['-p', '--output-format']])
        for call in calls:
            for name in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_USE_BEDROCK',
                         'ANTHROPIC_BASE_URL', 'ANTHROPIC_PROFILE', 'GEMINI_API_KEY', 'OPENAI_API_KEY',
                         'CLAUDE_CODE_RETRY_WATCHDOG'):
                self.assertNotIn(name, call['env'])
            self.assertEqual(call['env']['CLAUDE_CODE_MAX_RETRIES'], '0')
            self.assertEqual(call['env']['CLAUDE_CODE_DISABLE_CLAUDE_MDS'], '1')
            self.assertNotIn('--bare', call['args'])
            self.assertEqual(os.listdir(call['cwd']) if os.path.exists(call['cwd']) else [], [])
        self.assertEqual(json.loads(calls[1]['stdin']), job['prepared']['input'])
        self.assertEqual(fake.ledger_rows(), [('claude_cli', 'completed', 3)])

    def test_opinions_are_suggestions_only_and_do_not_record_review(self):
        fake = self.cli('contradict')
        job = self.job()
        result = self.run_job(fake, job)
        sub.store(self.state, self.provider, job, result)
        items = sub.opinions(self.state, self.provider)['items']
        self.assertEqual(set(items), set(job['prepared']['input']['claims'][i]['sentence_id'] for i in range(3)))
        self.assertTrue(all(sub.needs_attention(item) for item in items.values()))
        session = fr.synchronize(self.state)
        self.assertEqual(session.reviews, {})  # 최종 검수 기록에 쓰지 않음
        ok, message = sr.commit(self.state, session.epoch)
        self.assertFalse(ok)  # 사람이 누른 판정 없이 통과하지 않음
        self.assertIn('② 문장 대조', message)
        # 다음 준비는 이미 의견이 있는 문장을 건너뛴다.
        later = self.job()
        self.assertFalse({c['sentence_id'] for c in later['prepared']['input']['claims']} & set(items))

    def test_draft_change_clears_opinions(self):
        fake = self.cli('ok')
        job = self.job()
        sub.store(self.state, self.provider, job, self.run_job(fake, job))
        self.state['draft'] += '\n추가 문장.'
        self.assertEqual(sub.opinions(self.state, self.provider)['items'], {})

    def test_api_key_login_blocks_before_run_and_ledger(self):
        for mode in ('api_key', 'logged_out'):
            with self.subTest(mode=mode):
                fake = self.cli(mode)
                with self.assertRaises(sub.SubscriptionReviewError):
                    self.run_job(fake, self.job())
                self.assertEqual([c['args'][:2] for c in fake.calls()], [['auth', 'status']])
                self.assertFalse(fake.ledger.exists())

    def test_cli_error_is_not_retried_and_counts(self):
        fake = self.cli('error')
        with self.assertRaises(sub.SubscriptionReviewError) as caught:
            self.run_job(fake, self.job())
        self.assertIn('자동으로 다시 보내지 않습니다', str(caught.exception))
        self.assertEqual(len([c for c in fake.calls() if c['args'][:1] == ['-p']]), 1)
        self.assertEqual(fake.ledger_rows(), [('claude_cli', 'failed', 3)])

    def test_wrong_citation_rejects_whole_result(self):
        fake = self.cli('bad_citation')
        with self.assertRaises(sub.SubscriptionReviewError) as caught:
            self.run_job(fake, self.job())
        self.assertEqual(caught.exception.code, 'CITATION')
        self.assertEqual(fake.ledger_rows(), [('claude_cli', 'invalid_result', 3)])

    def test_timeout_is_uncertain(self):
        fake = self.cli('sleep')
        with patch.dict(rp.RUNNERS['claude_cli'], timeout=1), self.assertRaises(sub.SubscriptionReviewError) as caught:
            self.run_job(fake, self.job())
        self.assertEqual(caught.exception.code, 'TIMEOUT')
        self.assertEqual(fake.ledger_rows(), [('claude_cli', 'uncertain', 3)])

    def test_app_limit_blocks_without_running(self):
        fake = self.cli('ok')
        with patch.dict(usage.APP_LIMITS, per_day=1):
            self.run_job(fake, self.job(), consent='c-1')
            with self.assertRaises(sub.SubscriptionReviewError) as caught:
                self.run_job(fake, self.job(), consent='c-2')
        self.assertEqual(caught.exception.code, 'USAGE')
        self.assertEqual(len([c for c in fake.calls() if c['args'][:1] == ['-p']]), 1)

    def test_same_consent_cannot_run_twice(self):
        fake = self.cli('ok')
        job = self.job()
        self.run_job(fake, job, consent='c-1')
        with self.assertRaises(sub.SubscriptionReviewError):
            self.run_job(fake, job, consent='c-1')
        self.assertEqual(len([c for c in fake.calls() if c['args'][:1] == ['-p']]), 1)

    def test_switch_off_or_tampered_job_never_runs(self):
        fake = self.cli('ok')
        job = self.job()
        env = dict(fake.environ)
        env.pop(sub.ENV_SWITCH)
        with self.assertRaises(sub.SubscriptionReviewError):
            sub.execute(job, 'c', environ=env, ledger=fake.ledger)
        with self.assertRaises((sub.SubscriptionReviewError, rp.ProviderError)):
            self.run_job(fake, dict(job, args=job['args'] + ['--bare']))
        with self.assertRaises(sub.SubscriptionReviewError):
            self.run_job(fake, dict(job, prompt=job['prompt'] + b' '))
        self.assertEqual(fake.calls(), [])


class PlanAndLedgerTests(unittest.TestCase):
    def test_non_public_sources_are_never_sent(self):
        state = make_state()
        with patch.object(sub, '_verify_public', side_effect=ValueError('not public')):
            job, skipped = sub.prepare(state, rows_of(state), None, rp.CLAUDE_CLI)
        self.assertIsNone(job)
        self.assertTrue(skipped)

    def test_contact_in_context_skips_that_candidate(self):
        public_ok(self)
        state = make_state()
        rows = rows_of(state)
        with patch.object(sub, '_safe_text', return_value=False):
            job, skipped = sub.prepare(state, rows, None, rp.CLAUDE_CLI)
        self.assertIsNone(job)
        self.assertEqual(len(skipped), len(rows))

    def test_batches_are_small(self):
        public_ok(self)
        state = make_state()
        job, _ = sub.prepare(state, rows_of(state), None, rp.CLAUDE_CLI)
        claims = job['prepared']['input']['claims']
        self.assertLessEqual(len(claims), sub.MAX_SENTENCES)
        self.assertTrue(all(1 <= len(c['candidates']) <= sub.MAX_CANDIDATES for c in claims))

    def test_ledger_is_per_provider_and_not_recreated_when_file_missing(self):
        self.assertEqual(usage.ledger_path(rp.CLAUDE_CLI).parent.name, 'claude-review-v1')
        with TemporaryDirectory() as root:
            path = Path(root) / 'claude-review-v1' / 'usage.sqlite3'
            usage.ensure(path)
            self.assertEqual(usage.snapshot(path), (0, 0, 0))
            path.unlink()
            with self.assertRaises(usage.UsageError):
                usage.ensure(path)


class LauncherTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_only_the_claude_shortcut_turns_the_switch_on(self):
        script = (self.ROOT / 'scripts' / 'Start-AIBlog.ps1').read_text(encoding='utf-8')
        self.assertIn("if ($ClaudeReview) { $set['AIBLOG_SUBSCRIPTION_REVIEW'] = 'claude_cli' }", script)
        self.assertEqual(script.count('AIBLOG_SUBSCRIPTION_REVIEW'), 2)  # 설명 주석 1 + 조건부 설정 1
        prompt = (self.ROOT / 'scripts' / 'Start-AIBlog-GeminiFree-Prompt.ps1').read_text(encoding='utf-8-sig')
        self.assertEqual(prompt.count('-ClaudeReview:$ClaudeReview'), 2)
        shortcut = (self.ROOT / 'AI블로그-Gemini무료-Claude검토-실행.cmd').read_bytes().decode('ascii')
        self.assertIn('Start-AIBlog-GeminiFree-Prompt.ps1" -ClaudeReview', shortcut)
        self.assertIn('\r\n', shortcut)
        for name in ('AI블로그-Gemini무료-실행.cmd', 'AI블로그-오프라인-실행.cmd', 'AI블로그-Gemini무료-Blogger초안-실행.cmd'):
            self.assertNotIn('ClaudeReview', (self.ROOT / name).read_text(encoding='ascii'))


class ScreenTests(unittest.TestCase):
    def open_simple(self, environ):
        from streamlit.testing.v1 import AppTest
        from app_test_support import app_source
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, environ))
        app = AppTest.from_string(app_source(Path(root), routed=True), default_timeout=30)
        for key, value in make_state().items():
            app.session_state[key] = value
        app.run()
        app.sidebar.radio(key='workspace_page').set_value('final_simple').run()
        self.assertFalse(app.exception)
        return app

    def test_panel_hidden_when_switch_off(self):
        os.environ.pop(sub.ENV_SWITCH, None)
        app = self.open_simple({})
        self.assertNotIn('AI에 보낼 문장 준비 (보내지 않음)', [b.label for b in app.button])

    def test_panel_prepare_consent_then_one_run_shows_opinion(self):
        public_ok(self)
        fake_result = {}

        def fake_execute(job, consent_id, **_):
            fake_result['calls'] = fake_result.get('calls', 0) + 1
            claims = job['prepared']['input']['claims']
            assessments = [dict(sentence_id=c['sentence_id'], candidate_id=k['candidate_id'], outcome='undetermined',
                                missing_dimensions=[], reason='가짜 의견',
                                citations=[dict(candidate_id=k['candidate_id'], source_id=k['source_id'],
                                                start=k['excerpt']['start'], end=k['excerpt']['end'],
                                                text=k['excerpt']['text'])])
                           for c in claims for k in c['candidates']]
            return dict(ai_result=dict(assessments=assessments, source_relations=[]))

        execute = self.enterContext(patch.object(sub, 'execute', side_effect=fake_execute))
        app = self.open_simple({sub.ENV_SWITCH: 'claude_cli'})
        next(b for b in app.button if b.label == 'AI에 보낼 문장 준비 (보내지 않음)').click().run()
        self.assertFalse(app.exception)
        run = next(b for b in app.button if b.label == '동의하고 AI 의견 받기 (1회)')
        self.assertTrue(run.disabled)
        execute.assert_not_called()
        next(c for c in app.checkbox if c.label == sub.CONSENT).check().run()
        next(b for b in app.button if b.label == '동의하고 AI 의견 받기 (1회)').click().run()
        self.assertFalse(app.exception)
        self.assertEqual(execute.call_count, 1)
        texts = [w.value for w in app.warning] + [w.value for w in app.info]
        self.assertTrue(any(t.startswith('확인 필요 · AI가 판단하지 못함') for t in texts))
        self.assertTrue(any(t.startswith('확인 필요 문장: 문장 ') for t in texts))
        self.assertFalse(any('일치 후보' in t or '부분 일치' in t for t in texts))
        # 동의는 1회용: 다시 실행하려면 새로 준비·동의해야 한다.
        self.assertNotIn('동의하고 AI 의견 받기 (1회)', [b.label for b in app.button])
        # AI 의견은 판정을 채우지 않는다.
        self.assertEqual(app.session_state[sr.STATE]['rows'] if sr.STATE in app.session_state else {}, {})


def entry(outcome, missing=(), title='자료 A'):
    return dict(outcome=outcome, reason=f'{outcome} 이유', missing=list(missing), source_title=title, quotes=['구절'])


class VerdictRuleTest(unittest.TestCase):
    """문장별 대표 의견 규칙: 화면에는 '확인 필요'와 '검토 완료(문제 못 찾음)'만 보인다."""

    def check(self, entries, attention, outcome, conflicts=()):
        item = dict(entries=entries, conflicts=list(conflicts))
        v = sub.verdict(item)
        self.assertEqual((v['attention'], v['outcome']), (attention, outcome))
        self.assertEqual(sub.needs_attention(item), attention)
        return sub.row_text(item)

    def test_support_wins_over_weaker_passages(self):
        # 실제 시험(12/13)에서 본 경우: 일치 구절 + 첨부파일 이름뿐인 '근거 부족' 구절 → 경고하지 않는다.
        kind, text = self.check([entry('supports_in_context'), entry('insufficient_evidence', title='첨부')],
                                False, 'supports_in_context')
        self.assertEqual(kind, 'caption')  # 초록(성공) 표시가 아님
        self.assertTrue(text.startswith(sub.NO_ISSUE))
        self.assertNotIn('일치', text)
        self.assertNotIn('첨부', text)

    def test_contradiction_always_warns_even_with_support(self):
        kind, text = self.check([entry('supports_in_context'), entry('contradicts_in_context', title='자료 B')],
                                True, 'contradicts_in_context')
        self.assertEqual(kind, 'warning')
        self.assertTrue(text.startswith('확인 필요 · 원문과 다르게 읽힐 수 있음'))
        self.assertIn('자료 B', text)

    def test_source_conflict_warns(self):
        kind, text = self.check([entry('supports_in_context')], True, 'conflict', conflicts=['금액이 다름'])
        self.assertIn('자료끼리 내용이 다를 수 있음', text)
        self.assertIn('금액이 다름', text)

    def test_partial_without_support_warns_with_missing_conditions(self):
        kind, text = self.check([entry('omits_qualifications', ['period', 'target']), entry('insufficient_evidence')],
                                True, 'omits_qualifications')
        self.assertEqual(kind, 'warning')
        self.assertIn('조건·범위가 빠졌을 수 있음 (빠진 것: 기간, 대상)', text)
        self.assertNotIn('부분 일치', text)

    def test_partial_beside_support_is_kept_as_note(self):
        kind, text = self.check([entry('supports_in_context'), entry('omits_qualifications', ['amount'], '자료 B')],
                                False, 'supports_in_context')
        self.assertIn('참고: 다른 구절에서 빠진 것 지적: 금액', text)

    def test_only_weak_or_no_opinion_warns(self):
        self.check([entry('undetermined'), entry('insufficient_evidence')], True, 'insufficient_evidence')
        self.check([entry('undetermined')], True, 'undetermined')
        self.check([], True, 'undetermined')

    def test_prompt_asks_missing_only_for_partial(self):
        self.assertIn('missing_dimensions는 outcome이 omits_qualifications일 때만', sub.SYSTEM_SUFFIX)


if __name__ == '__main__':
    unittest.main()
