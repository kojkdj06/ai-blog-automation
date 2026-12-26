"""구독 AI 근거 대조(subscription_review·review_providers·subscription_usage) Mock 테스트.

진짜 Claude CLI·네트워크는 쓰지 않는다. 가짜 claude 프로그램(tests/fixtures/fake_claude_cli.py)을 임시 폴더에
'claude'라는 이름으로 두고 실제 하위 프로세스로 실행해, 인자·환경변수·표준 입력·결과 검사를 확인한다.
"""
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from case_evidence import auto_link
from evidence_candidates import CURRENT_METHOD, build_candidates
import final_review as fr
from manual_sources import make_source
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
        (target / 'mode.txt').write_text(mode, encoding='utf-8')  # 띄어 적으면 실행마다 차례로 바뀐다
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

    def runs(self):
        return [call for call in self.calls() if call['args'][:1] == ['-p']]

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
                               'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1', 'CLAUDE_CODE_SAFE_MODE': '1',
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
        self.assertEqual(args[args.index('--disallowedTools') + 1], 'mcp__*')  # --tools는 MCP 도구를 막지 않는다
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
        return sub.prepare(self.state, self.rows, None, self.provider)[0][0]

    def run_job(self, fake, job, consent='c-1'):
        with patch.dict(os.environ, fake.environ, clear=True):
            return sub.execute(job, consent, environ=fake.environ, ledger=fake.ledger)

    def test_success_one_run_strips_keys_and_validates_citations(self):
        fake = self.cli('ok')
        job = self.job()
        self.assertEqual(job['summary']['sentences'], 3)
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
        flagged = sub.store(self.state, self.provider, job, self.run_job(fake, job))
        items = sub.opinions(self.state, self.provider)['items']
        self.assertEqual(set(items), {claim['sentence_id'] for claim in job['prepared']['input']['claims']})
        self.assertEqual(set(flagged), set(items))
        session = fr.synchronize(self.state)
        self.assertEqual(session.reviews, {})  # 최종 검수 기록에 쓰지 않음
        ok, message = sr.commit(self.state, session.epoch)
        self.assertFalse(ok)  # 사람이 누른 판정 없이 통과하지 않음
        self.assertIn('② 문장 대조', message)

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
        with self.assertRaises(sub.SubscriptionReviewError):
            self.run_job(fake, self.job())
        self.assertEqual(len(fake.runs()), 1)
        self.assertEqual(fake.ledger_rows(), [('claude_cli', 'failed', 3)])

    def test_an_answer_that_breaks_the_contract_is_thrown_away_whole(self):
        for mode, code in (('bad_citation', 'CITATION'), ('incomplete', 'RESULT_SCHEMA'), ('no_output', 'OUTPUT_MISSING')):
            with self.subTest(mode=mode):
                fake = self.cli(mode)
                with self.assertRaises(sub.SubscriptionReviewError) as caught:
                    self.run_job(fake, self.job())
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(fake.ledger_rows(), [('claude_cli', 'invalid_result', 3)])

    def test_only_the_position_numbers_of_a_word_for_word_quote_are_recounted(self):
        fake = self.cli('bad_position')
        job = self.job()
        result = self.run_job(fake, job)
        texts = {row['source_id']: row['text'] for row in self.state['manual_sources']}
        quotes = [q for a in result['ai_result']['assessments'] for q in a['citations']]
        self.assertTrue(quotes)
        for quote in quotes:
            self.assertEqual(texts[quote['source_id']][quote['start']:quote['end']], quote['text'])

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
        self.assertEqual(len(fake.runs()), 1)

    def test_same_consent_cannot_run_twice(self):
        fake = self.cli('ok')
        job = self.job()
        self.run_job(fake, job, consent='c-1')
        with self.assertRaises(sub.SubscriptionReviewError):
            self.run_job(fake, job, consent='c-1')
        self.assertEqual(len(fake.runs()), 1)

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


@POSIX_ONLY
class QueueTests(unittest.TestCase):
    """버튼 1번으로 문장 전체를 3개씩 차례로 보내는 흐름. 화면 다시 그리기만 빼고 실제 순서대로 부른다."""

    def setUp(self):
        public_ok(self)
        self.state = make_state()
        self.rows = rows_of(self.state)
        self.provider = rp.CLAUDE_CLI
        self.forgotten = []

    def start(self, mode, judged=()):
        fake = FakeCli(mode)
        self.addCleanup(fake.close)
        self.enterContext(patch.dict(os.environ, fake.environ, clear=True))
        self.enterContext(patch.object(usage, 'ledger_path', lambda provider: fake.ledger))
        jobs, _ = sub.prepare(self.state, self.rows, None, self.provider, judged)
        sub._start(self.state, self.rows, judged, None, self.provider, [job['digest'] for job in jobs])
        return fake

    def drain(self):
        while self.state.get(sub.QUEUE):
            sub._advance(self.state, self.provider, self.forgotten.append)

    def test_one_click_covers_every_sentence_in_small_runs(self):
        fake = self.start('ok')
        self.assertEqual(fake.calls(), [])  # 누른 직후에는 목록만 만든다
        self.drain()
        sizes = [len(json.loads(run['stdin'])['claims']) for run in fake.runs()]
        self.assertEqual(sizes, [3, 3, 3, 1])
        self.assertEqual([row[1:] for row in fake.ledger_rows()], [('completed', size) for size in sizes])
        self.assertEqual(len(sub.opinions(self.state, self.provider)['items']), len(self.rows))
        self.assertNotIn(sub.MESSAGE, self.state)
        self.assertEqual(sub.prepare(self.state, self.rows, None, self.provider), ([], {}))  # 다시 보낼 것 없음

    def test_sentences_already_judged_are_not_sent(self):
        judged = {self.rows[0]['sentence']['sentence_id']}
        fake = self.start('ok', judged)
        self.drain()
        sent = {c['sentence_id'] for run in fake.runs() for c in json.loads(run['stdin'])['claims']}
        self.assertEqual(sent, {r['sentence']['sentence_id'] for r in self.rows} - judged)

    def test_an_unusable_answer_costs_only_its_own_sentences(self):
        fake = self.start('ok bad_citation ok')
        self.drain()
        data = sub.opinions(self.state, self.provider)
        lost = {c['sentence_id'] for c in json.loads(fake.runs()[1]['stdin'])['claims']}
        self.assertEqual(len(fake.runs()), 4)  # 버린 묶음을 다시 보내지 않고 다음으로 넘어간다
        self.assertEqual(set(data['failed']), lost)
        self.assertFalse(set(data['items']) & lost)
        self.assertEqual(len(data['items']) + len(lost), len(self.rows))
        self.assertEqual(sub.prepare(self.state, self.rows, None, self.provider), ([], {}))

    def test_a_program_error_stops_everything(self):
        for mode, runs, left in (('ok error', 2, 7), ('logged_out', 0, 10)):
            with self.subTest(mode=mode):
                self.state = make_state()
                self.rows = rows_of(self.state)
                fake = self.start(mode)
                self.drain()
                self.assertEqual(len(fake.runs()), runs)
                kind, message = self.state[sub.MESSAGE]
                self.assertEqual(kind, 'error')
                self.assertIn(f'AI 의견이 없는 문장이 {left}개', message)

    def test_the_daily_limit_stops_the_rest(self):
        with patch.dict(usage.APP_LIMITS, per_day=2):
            fake = self.start('ok')
            self.drain()
        self.assertEqual(len(fake.runs()), 2)
        self.assertEqual(self.state[sub.MESSAGE][0], 'error')
        self.assertEqual(len(sub.opinions(self.state, self.provider)['items']), 6)

    def test_nothing_is_sent_when_the_draft_changed_after_the_screen_was_drawn(self):
        jobs, _ = sub.prepare(self.state, self.rows, None, self.provider)
        self.state['draft'] = self.state['draft'].replace('63%', '64%')
        sub._start(self.state, self.rows, (), None, self.provider, [job['digest'] for job in jobs])
        self.assertNotIn(sub.QUEUE, self.state)
        self.assertEqual(self.state[sub.MESSAGE][0], 'error')

    def test_a_late_doubt_is_reported_for_every_flagged_sentence(self):
        self.start('contradict')
        self.drain()
        self.assertEqual(set(self.forgotten), {r['sentence']['sentence_id'] for r in self.rows})


class PlanAndLedgerTests(unittest.TestCase):
    def test_only_collected_public_originals_are_sent(self):
        """실제 원본 추적 확인으로: 수집한 자료만 보내고, 직접 붙여 넣은 자료와 원본이 손상된 자료는 보내지 않는다."""
        from source_provenance import save_provenance
        from test_web_import import FakeFetcher, URL
        from web_import import collect_preview, confirmed_source
        root = Path(self.enterContext(TemporaryDirectory()))
        page = ('<html><head><title>가상 이용 조사</title></head><body><main><p>가상 기관은 이용자의 63%가 만족한다고 '
                '답했다고 밝혔습니다. 조사는 2026년 11월에 진행했습니다.</p></main></body></html>').encode('utf-8')
        with patch('web_import.get_document_fetcher', return_value=FakeFetcher(root / 'data/private/documents', page)):
            preview = collect_preview(URL, root, enabled=True)
        collected = confirmed_source(preview, URL, '가상 이용 조사', '가상 기관', preview.text, True)
        save_provenance(root, preview, collected)
        pasted = make_source('가상 메모', '가상 기관', url='https://www.example.org/memo', published_at='2026-12-01',
                             text='가상 센터의 상담 건수는 41건으로 늘었습니다.')
        draft = (f'이용자의 63%가 만족한다고 답했습니다 [자료 ID: {collected["source_id"]}].\n\n'
                 f'가상 센터의 상담 건수는 41건입니다 [자료 ID: {pasted["source_id"]}].')
        sources = [collected, pasted]
        state = dict(draft=draft, draft_title='가상 이용 조사', topic='가상', references='', active_work_id='w1',
                     manual_sources=sources, evidence_candidates=auto_link(
                         build_candidates(draft, sources, '가상 이용 조사', method=CURRENT_METHOD)))
        rows = rows_of(state)
        self.assertEqual(len(rows), 2)
        (job,), skipped = sub.prepare(state, rows, root, rp.CLAUDE_CLI)
        self.assertEqual(job['summary']['sources'], [collected['source_id']])
        self.assertNotIn('41건', job['prompt'].decode('utf-8'))
        self.assertEqual(set(skipped), {rows[1]['sentence']['sentence_id']})
        Path(preview.storage_path).write_bytes(b'changed')
        self.assertEqual(sub.prepare(state, rows, root, rp.CLAUDE_CLI)[0], [])

    def test_contact_in_context_skips_that_candidate(self):
        public_ok(self)
        state = make_state()
        rows = rows_of(state)
        with patch.object(sub, '_safe_text', return_value=False):
            jobs, skipped = sub.prepare(state, rows, None, rp.CLAUDE_CLI)
        self.assertEqual(jobs, [])
        self.assertEqual(len(skipped), len(rows))

    def test_the_passage_a_person_sees_is_always_sent(self):
        public_ok(self)
        state = make_state()
        rows = rows_of(state)
        chosen = {r['sentence']['sentence_id']: r['selected'] for r in rows if r['selected']}
        jobs, _ = sub.prepare(state, rows, None, rp.CLAUDE_CLI)
        sent = {c['sentence_id']: [k['candidate_id'] for k in c['candidates']]
                for job in jobs for c in job['prepared']['input']['claims']}
        self.assertTrue(chosen)
        for sentence_id, candidate_id in chosen.items():
            self.assertIn(candidate_id, sent[sentence_id])
        self.assertTrue(all(1 <= len(ids) <= sub.MAX_CANDIDATES for ids in sent.values()))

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

    def test_the_switch_is_on_only_beside_the_free_gemini_mode(self):
        script = (self.ROOT / 'scripts' / 'Start-AIBlog.ps1').read_text(encoding='utf-8')
        self.assertIn("if ($ClaudeReview) { $set['AIBLOG_SUBSCRIPTION_REVIEW'] = 'claude_cli' }", script)
        self.assertIn('if ($ClaudeReview -and -not $GeminiFree) { throw', script)
        for name in ('AI블로그-Gemini무료-실행.cmd', 'AI블로그-Gemini무료-Blogger초안-실행.cmd'):
            shortcut = (self.ROOT / name).read_bytes().decode('ascii')
            self.assertIn(' -ClaudeReview', shortcut)
            self.assertNotIn('\n', shortcut.replace('\r\n', ''))
        self.assertNotIn('ClaudeReview', (self.ROOT / 'AI블로그-오프라인-실행.cmd').read_text(encoding='ascii'))


def entry(outcome, missing=(), title='자료 A'):
    return dict(outcome=outcome, reason=f'{outcome} 이유', missing=list(missing), source_title=title, quotes=['구절'])


class VerdictRuleTest(unittest.TestCase):
    """문장별 대표 의견 규칙. '확인 필요'인 문장은 이유와 함께 보이고, 아니면 아무 글도 보이지 않는다."""

    def check(self, entries, attention, outcome, conflicts=()):
        item = dict(entries=entries, conflicts=list(conflicts))
        v = sub.verdict(item)
        self.assertEqual((v['attention'], v['outcome']), (attention, outcome))
        text = sub.attention_text(item)
        self.assertEqual(bool(text), attention)
        return text

    def test_support_wins_over_less_related_passages(self):
        # 실제 시험(12/13)에서 본 경우: 일치 구절 + 첨부파일 이름뿐인 '근거 부족' 구절
        self.check([entry('supports_in_context'), entry('insufficient_evidence', title='첨부')], False, 'supports_in_context')

    def test_contradiction_always_warns_even_with_support(self):
        text = self.check([entry('supports_in_context'), entry('contradicts_in_context', title='자료 B')],
                          True, 'contradicts_in_context')
        self.assertIn('원문과 다르게 읽힐 수 있음', text)
        self.assertIn('자료 B', text)

    def test_source_conflict_warns(self):
        text = self.check([entry('supports_in_context')], True, 'conflict', conflicts=['금액이 다름'])
        self.assertIn('자료끼리 내용이 다를 수 있음', text)
        self.assertIn('금액이 다름', text)

    def test_a_missing_condition_warns_even_with_support(self):
        # 통과한 문장은 사람이 하나씩 보지 않을 수 있으므로 빠진 조건 지적을 참고로만 넘기지 않는다.
        for extra in (entry('insufficient_evidence'), entry('supports_in_context')):
            text = self.check([extra, entry('omits_qualifications', ['period', 'target'])], True, 'omits_qualifications')
            self.assertIn('조건·범위가 빠졌을 수 있음 (빠진 것: 기간, 대상)', text)

    def test_only_weak_or_no_opinion_warns(self):
        self.check([entry('undetermined'), entry('insufficient_evidence')], True, 'insufficient_evidence')
        self.check([entry('undetermined')], True, 'undetermined')
        self.check([], True, 'undetermined')


if __name__ == '__main__':
    unittest.main()
