"""Offline free-mode tests using only synthetic inputs and simulated transports."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import ssl
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError, URLError
from uuid import uuid4

from app_test_support import app_source, prepared_app
from manual_sources import make_source
from claim_review import review_claims
import gemini_operating as gemini
import gemini_usage as usage
import gemini_wire as wire
from gemini_wire import ENDPOINT, GeminiHTTPBody, encoded
import semantic_session as session
from tavily_provider import TavilyError, live_search
from test_semantic_review import DRAFT, response_data

# A public source must have some body text to be selected automatically (site_notice.MIN_BODY_CHARS).
# The extra paragraph has no numbers, dates or names, so the checks on DRAFT's sentence are unchanged.
PUBLIC_TEXT = DRAFT + '\n\n' + ('가상 기관은 이 제도의 취지와 신청 절차를 누리집에서 쉽게 풀어 설명하고 있으며 '
                                  '자세한 조건은 공식 안내문에서 함께 확인하도록 권하고 있습니다. ') * 4

KEY = 'fake_gemini_key_only_for_offline_tests'


def response(value, *, finish='STOP', input_count=80, output_count=100, thoughts=7):
    return encoded(dict(candidates=[dict(finishReason=finish, content=dict(
        role='model', parts=[dict(text=encoded(value).decode('utf-8'))]))],
        usageMetadata=dict(promptTokenCount=input_count, candidatesTokenCount=output_count,
                           thoughtsTokenCount=thoughts)))


class FreeGeminiTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / 'AIBlogAutomation' / 'gemini-free-v1' / 'usage.sqlite3'
        usage.initialize(self.path)
        self.env = dict(GEMINI_FREE_ENABLE='1', GEMINI_API_KEY=KEY,
                        GEMINI_FREE_KEY_SHA256=sha256(KEY.encode()).hexdigest(),
                        GEMINI_FREE_CONFIRMED_AT=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
                        GEMINI_FREE_LIMITS=json.dumps(usage.APP_LIMITS))
        self.enterContext(patch.dict(os.environ, self.env))
        self.enterContext(patch('gemini_operating.ledger_path', return_value=self.path))
        self.provenance = self.enterContext(patch('gemini_operating.check_web_provenance',
                                                   return_value={'status': 'unchanged'}))
        self.source = make_source('가상 공개 안내', '가상 기관', url='https://www.example.org/notice', text=PUBLIC_TEXT)
        self.draft = '가상 정책을 안내합니다. [자료 ID: ' + self.source['source_id'] + ']'
        self.value = dict(draft=self.draft, source_ids=[self.source['source_id']])

    def body(self, topic='가상 정책 안내'):
        return gemini.prepare_generation(topic, '', [self.source], root=self.root)

    def approval(self, body):
        return gemini.approve(body, str(uuid4()), public_confirmed=True)

    def rows(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute('SELECT purpose,status,input,output,thoughts FROM attempts ORDER BY rowid').fetchall()

    def reserve(self, number, *, input_reserve=1000, output_reserve=1000):
        usage.reserve(self.path, usage.configuration(), purpose='generation', request_id=str(number),
                      digest=str(number), input_reserve=input_reserve, output_reserve=output_reserve)

    def test_wire_uses_the_fixed_address_once_and_never_follows_a_redirect(self):
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value = b'{}'
        opener.open.return_value.__enter__.return_value.status = 200
        with patch('gemini_wire.request.build_opener', return_value=opener) as factory:
            wire.post_gemini(b'{}', KEY)
        request, = opener.open.call_args.args
        self.assertEqual((opener.open.call_count, request.full_url), (1, wire.ENDPOINT))
        self.assertNotIn(KEY, request.full_url)
        self.assertEqual(opener.open.call_args.kwargs, {'timeout': wire.TIMEOUT_SECONDS})
        redirect, = [h for h in factory.call_args.args if isinstance(h, type) and hasattr(h, 'redirect_request')]
        self.assertIsNone(redirect().redirect_request(request, None, 302, '', {}, 'https://invalid.example'))
        opener.open.return_value.__enter__.return_value.read.assert_called_once_with(wire.MAX_RESPONSE_BYTES + 1)

    def test_an_oversized_answer_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'size limit'):
            wire.decode(b' ' * wire.MAX_RESPONSE_BYTES + b'{}')

    def test_confirmation_ends_after_eight_hours_and_at_pacific_midnight(self):
        stamp = datetime(2026, 12, 23, 9, tzinfo=timezone.utc)  # 01:00 in Pacific time
        late = datetime(2026, 12, 24, 7, 59, tzinfo=timezone.utc)  # 23:59 the same Pacific day
        for confirmed, now, valid in ((stamp, stamp + timedelta(hours=7, minutes=59), True),
                                      (stamp, stamp + timedelta(hours=8), False),
                                      (stamp, stamp - timedelta(seconds=1), False),
                                      (late, late + timedelta(minutes=2), False)):
            with self.subTest(now=now), patch.dict(os.environ, {'GEMINI_FREE_CONFIRMED_AT': confirmed.isoformat()}):
                if valid:
                    usage.configuration(now)
                else:
                    self.assertRaises(usage.GeminiError, usage.configuration, now)

    def test_a_launcher_value_above_the_app_cap_is_lowered_to_it(self):
        huge = json.dumps({name: value * 1000 for name, value in usage.APP_LIMITS.items()})
        with patch.dict(os.environ, {'GEMINI_FREE_LIMITS': huge}):
            self.assertEqual(usage.configuration().limits, usage.APP_LIMITS)

    def test_each_daily_token_cap_stops_the_next_request(self):
        for name in ('input_tpd', 'output_tpd'):
            limits = json.dumps(dict(usage.APP_LIMITS, rpm=10, **{name: 2000}))
            with self.subTest(cap=name), patch.dict(os.environ, {'GEMINI_FREE_LIMITS': limits}):
                with patch.dict(usage.APP_LIMITS, rpm=10):
                    self.reserve(name + '-1', input_reserve=900, output_reserve=900)
                    with self.assertRaisesRegex(usage.GeminiError, '상한'):
                        self.reserve(name + '-2', input_reserve=1200, output_reserve=1200)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('DELETE FROM attempts')

    def test_a_clock_set_back_does_not_free_the_quota(self):
        self.reserve(1)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE attempts SET started = started + 7200')
        with self.assertRaisesRegex(usage.GeminiError, '시스템 시간'):
            self.reserve(2)

    def test_a_missing_or_damaged_ledger_sends_nothing(self):
        body = self.body()
        consent = self.approval(body)
        for name, damage in (('damaged', lambda: self.path.write_bytes(b'not a ledger' * 100)),
                             ('missing', self.path.unlink)):
            damage()
            with self.subTest(name), patch('gemini_operating.post_gemini') as post:
                self.assertRaises(usage.GeminiError, gemini.send_generation, body, consent)
                post.assert_not_called()

    def test_the_ledger_keeps_no_key_or_text(self):
        body = self.body()
        with patch('gemini_operating.post_gemini', return_value=response(self.value)):
            gemini.send_generation(body, self.approval(body))
        raw = self.path.read_bytes()
        for text in (KEY, '가상 정책 안내', '가상 공개 안내', '가상 정책을 안내합니다'):
            self.assertNotIn(text.encode(), raw)

    def test_generation_keeps_korean_citations_usage_and_blocks_replay(self):
        body = self.body()
        with patch('gemini_operating.post_gemini', return_value=response(self.value)) as post:
            draft = gemini.send_generation(body, self.approval(body))
            with self.assertRaisesRegex(gemini.GeminiError, '같은 Gemini 요청'):
                gemini.send_generation(body, self.approval(body))
        self.assertEqual(draft, self.draft)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self.rows(), [('generation', 'completed', 80, 100, 7)])
        self.assertEqual(usage.snapshot(self.path), (1, 1, 0))

    def test_unconfirmed_config_scope_or_payload_never_reserves(self):
        body = self.body()
        consent = self.approval(body)
        with patch('gemini_operating.post_gemini') as post:
            for values in ({'GEMINI_FREE_ENABLE': '0'}, {'GEMINI_FREE_KEY_SHA256': '0' * 64},
                           {'GEMINI_FREE_CONFIRMED_AT': '2020-01-01T00:00:00+00:00'}):
                with patch.dict(os.environ, values), self.assertRaises(gemini.GeminiError):
                    gemini.send_generation(body, consent)
            with self.assertRaises(gemini.GeminiError):
                gemini.approve(body, 'never', public_confirmed=False)
            with self.assertRaises(gemini.GeminiError):
                gemini.send_generation(self.body('달라진 공개 주제'), consent)
            post.assert_not_called()
        self.assertEqual(self.rows(), [])

    def test_wrong_model_config_cannot_redirect_paid_fallback(self):
        body = self.body()
        self.assertTrue(ENDPOINT.endswith('/gemini-3.5-flash-lite:generateContent'))
        self.assertNotIn('tools', json.loads(body))
        with patch.dict(os.environ, {'GEMINI_MODEL': 'paid', 'GEMINI_BASE_URL': 'https://other.invalid'}):
            self.assertEqual(body, self.body())
        with (patch.dict(os.environ, {'TAVILY_ENABLE_NETWORK': '1'}),
              patch('tavily_provider.request.build_opener') as tavily, self.assertRaises(TavilyError)):
            live_search({}, KEY, allow_network=True)
        tavily.assert_not_called()

    def test_the_code_knows_no_paid_ai_service(self):
        """The paid OpenAI path was removed. A new web address or AI library in the code has to be added here on purpose."""
        known = {'127.0.0.1', 'accounts.google.com', 'oauth2.googleapis.com', 'www.googleapis.com',  # Blogger login and drafts
                 'api.tavily.com', 'generativelanguage.googleapis.com', 'aistudio.google.com'}
        # Links to the official terms and manuals the subscription check was judged by. The app never opens them.
        documents = {'review_providers.py': {'code.claude.com', 'support.claude.com', 'www.anthropic.com'},
                     'auto_daily.py': {'www.example.go.kr'}}  # made-up address in the --demo material, never opened
        root = Path(__file__).resolve().parents[1]
        for path in (*root.glob('*.py'), *root.glob('scripts/*.py')):
            code = path.read_text(encoding='utf-8')
            with self.subTest(path.name):
                self.assertLessEqual(set(re.findall(r'https?://([\w.-]+)', code)), known | documents.get(path.name, set()))
                self.assertIsNone(re.search(r'^\s*(?:import|from)\s+(?:openai|anthropic|litellm|google\.genai)\b',
                                            code, re.MULTILINE))

    def test_sensitive_unknown_and_long_inputs_are_blocked(self):
        for topic in ('연락처 010-1234-5678', '담당자 person@example.org', KEY):
            with self.subTest(topic=topic), self.assertRaises(gemini.GeminiError):
                self.body(topic)
        self.body('시청 내부 문서 보안 수칙')  # privacy words alone are fine in a topic; contacts and keys are not
        with self.assertRaises(gemini.GeminiError):
            gemini.prepare_generation('주제', '업무 메모', [self.source], root=self.root)
        rows = [make_source('가상 공개 원문', '기관', url='https://www.example.org/a',
                            text='가' * 800) for _ in range(8)]
        # 자료당 분량은 고정 600자가 아니라 입력 상한 안에서 자료 수로 나눠 배분한다.
        body = gemini.prepare_generation('가상 주제', '', rows, root=self.root)
        self.assertLessEqual(len(body) + 1024, gemini.MAX_INPUT['generation'])
        self.assertEqual(gemini.generation_summary(body)['sources'], 8)
        with (patch.dict(gemini.MAX_INPUT, generation=3000),
              self.assertRaisesRegex(gemini.GeminiError, '입력 상한')):
            gemini.prepare_generation('가상 주제', '', rows, root=self.root)
        with patch.object(self.provenance, 'return_value', {'status': 'not_available'}):
            with self.assertRaisesRegex(gemini.GeminiError, 'HTTPS 공개 자료'):
                self.body()
        self.assertEqual(self.rows(), [])

    def test_invalid_schema_citation_and_truncated_results_fail_closed(self):
        invalid = [
            response(dict(draft='인용 없음', source_ids=['unknown'])),
            response(dict(self.value, extra=True)),
            response(self.value, finish='MAX_TOKENS'),
        ]
        for index, raw in enumerate(invalid):
            body = self.body(f'가상 주제 {index}')
            with patch('gemini_operating.post_gemini', return_value=raw), self.assertRaises(gemini.GeminiError):
                gemini.send_generation(body, self.approval(body))
            # Each case has an independent token rate window.
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('UPDATE attempts SET started=started-61')
        self.assertEqual([row[1] for row in self.rows()], ['invalid_result'] * 3)

    def test_timeout_is_reserved_across_restart_and_secret_is_not_reported(self):
        body = self.body()
        with patch('gemini_operating.post_gemini', side_effect=TimeoutError(KEY)) as post:
            with self.assertRaisesRegex(gemini.GeminiError, '예약은 유지') as failure:
                gemini.send_generation(body, self.approval(body))
            self.assertNotIn(KEY, str(failure.exception))
            self.assertNotIn(KEY, repr(usage.configuration()))
            self.assertEqual(usage.snapshot(self.path), (1, 1, 1))
            with self.assertRaises(gemini.GeminiError):
                gemini.send_generation(body, self.approval(body))
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self.rows(), [('generation', 'uncertain', None, None, None)])

    def diagnose(self, *, code, status, tokens, failure=None, raw=None):
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            ledger = Path(folder) / 'AIBlogAutomation' / 'gemini-free-v1' / 'usage.sqlite3'
            usage.initialize(ledger)
            body = self.body()
            with (patch('gemini_operating.ledger_path', return_value=ledger),
                  patch('gemini_operating.post_gemini', side_effect=failure, return_value=raw) as post):
                with self.assertRaises(gemini.GeminiDiagnosticError) as captured:
                    gemini.send_generation(body, self.approval(body))
                self.assertEqual(captured.exception.code, code)
                self.assertNotIn(KEY, str(captured.exception))
                self.assertNotIn(KEY, json.dumps(captured.exception.details))
                self.assertTrue(captured.exception.__suppress_context__)
                with self.assertRaisesRegex(gemini.GeminiError, '같은 Gemini 요청'):
                    gemini.send_generation(body, self.approval(body))
                post.assert_called_once()
            with closing(sqlite3.connect(ledger)) as db:
                self.assertEqual(db.execute('SELECT status,input,output,thoughts FROM attempts').fetchall(),
                                 [(status, *tokens)])
            return captured.exception.details

    def test_diagnostics_do_not_guess_transport_cause(self):
        cases = (
            ('DNS_RESOLUTION', socket.gaierror(11001, KEY)),
            ('CONNECTION_ERROR', ConnectionResetError(10054, KEY)),
            ('TLS_ERROR', ssl.SSLCertVerificationError(1, KEY)),
            ('TIMEOUT', TimeoutError(KEY)),
            ('UNKNOWN_ERROR', KEY),
        )
        for code, reason in cases:
            with self.subTest(code=code):
                self.diagnose(code=code, status='uncertain', tokens=(None, None, None),
                              failure=URLError(reason))

    def test_diagnostics_http_codes_never_read_provider_body(self):
        for status, code in ((400, 'HTTP_400'), (401, 'HTTP_401'), (403, 'HTTP_403'), (404, 'HTTP_404'),
                             (429, 'HTTP_429'), (503, 'HTTP_5XX'), (302, 'UNKNOWN_ERROR')):
            with self.subTest(status=status):
                payload = Mock(spec=io.BytesIO)
                self.diagnose(code=code, status='rate_limited' if status == 429 else f'http_error_{status}',
                              tokens=(None, None, None), failure=HTTPError(ENDPOINT, status, KEY, {}, payload))
                payload.read.assert_not_called()
                payload.close.assert_called_once()

    def test_server_errors_show_and_record_the_status_number_only(self):
        # 12/11~12 real runs showed only 'HTTP_5XX', so 500/503/504 could not be told apart.
        for status, meaning in ((500, '서버 내부 오류'), (503, '서버 일시 과부하'), (504, '서버 처리 시간 초과'),
                                (599, '서버 오류')):
            with self.subTest(status=status):
                payload = Mock(spec=io.BytesIO)
                details = self.diagnose(code='HTTP_5XX', status=f'http_error_{status}', tokens=(None, None, None),
                                        failure=HTTPError(ENDPOINT, status, 'provider says ' + KEY, {}, payload))
                self.assertEqual(details, {'http_status': status})
                message = gemini.diagnostic_message('HTTP_5XX', status)
                self.assertIn(f'HTTP {status}: {meaning}', message)
                again = '같은 내용을 직접 다시 보낼 수 있습니다' if status in (500, 503) else '같은 요청은 다시 보낼 수 없고'
                self.assertIn(again, message)
                self.assertNotIn('provider says', message)
                payload.read.assert_not_called()

    def test_server_error_counts_against_the_daily_limit_as_before(self):
        payload = Mock(spec=io.BytesIO)
        self.diagnose(code='HTTP_5XX', status='http_error_503', tokens=(None, None, None),
                      failure=HTTPError(ENDPOINT, 503, KEY, {}, payload))
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            ledger = Path(folder) / 'usage.sqlite3'
            usage.initialize(ledger)
            body = self.body()
            with (patch('gemini_operating.ledger_path', return_value=ledger),
                  patch('gemini_operating.post_gemini', side_effect=HTTPError(ENDPOINT, 503, KEY, {}, payload))):
                with self.assertRaises(gemini.GeminiDiagnosticError):
                    gemini.send_generation(body, self.approval(body))
            # One attempt, the full output reservation still counted, nothing left pending.
            daily, monthly, pending = usage.snapshot(ledger)
            self.assertEqual((daily, monthly, pending), (1, 1, 0))
            with closing(sqlite3.connect(ledger)) as db:
                self.assertEqual(db.execute('SELECT reserved_output FROM attempts').fetchone(),
                                 (gemini.LIMITS['generation'],))

    def test_diagnostics_separate_json_usage_and_result_stages(self):
        invalid_usage = json.loads(response(self.value))
        invalid_usage['usageMetadata']['promptTokenCount'] = True
        too_large = b'x' * (256 * 1024 + 1)
        cases = (
            ('RESPONSE_JSON', 'uncertain', (None, None, None), b'{' + KEY.encode()),
            ('RESPONSE_JSON', 'uncertain', (None, None, None), too_large),
            ('USAGE_MISSING', 'uncertain', (None, None, None), b'{}'),
            ('USAGE_MISSING', 'uncertain', (None, None, None), encoded(invalid_usage)),
            ('USAGE_MISSING', 'invalid_result', (80, 0, 7), response(self.value, output_count=0)),
            ('UNEXPECTED_FIELDS', 'invalid_result', (80, 100, 7), response(dict(self.value, extra=True))),
            ('SOURCE_VALIDATION', 'invalid_result', (80, 100, 7), response(dict(self.value, draft=KEY))),
            ('FINISH_REASON_INVALID', 'invalid_result', (80, 100, 7), response(self.value, finish='MAX_TOKENS')),
            ('SOURCE_IDS_INVALID', 'invalid_result', (80, 100, 7),
             response(dict(draft='합성 [자료 ID: wrong]', source_ids=['wrong']))),
        )
        for code, state, tokens, raw in cases:
            with self.subTest(code=code, state=state):
                self.diagnose(code=code, status=state, tokens=tokens, raw=raw)
        self.provenance.return_value = {'status': 'not_available'}
        with self.assertRaises(gemini.GeminiDiagnosticError) as error:
            self.body()
        self.assertEqual(error.exception.code, 'SOURCE_VALIDATION')
        self.assertEqual(self.rows(), [])

    def test_response_metadata_is_ignored_without_relaxing_candidate_or_payload_checks(self):
        topic = self.body()
        request = json.loads(topic)
        schema = request['generationConfig']['responseJsonSchema']
        source_ids = schema['properties']['source_ids']
        sid = self.source['source_id']
        self.assertEqual(source_ids, dict(type='array', minItems=1, maxItems=1,
                                          items=dict(type='string', enum=[sid])))
        rules = request['systemInstruction']['parts'][0]['text']
        self.assertIn('JSON 객체 하나만', rules)
        self.assertIn('표기 하나에는 ID 하나만', rules)
        self.assertNotIn('출력은 미검증 초안 본문만 작성하세요.', rules)
        short_valid = '개관 안내입니다. [자료 ID: ' + sid + ']'
        payload = json.loads(response(dict(draft=short_valid, source_ids=[sid])))
        content = payload['candidates'][0]['content']
        content.pop('role')
        text = content['parts'][0]['text']
        content['parts'] = [dict(text=KEY, thought=True, thoughtSignature='opaque'),
                            dict(text=text[:9], thought=False, partMetadata={'internal': KEY}),
                            dict(text=text[9:], thoughtSignature=KEY)]
        with patch('gemini_operating.post_gemini', return_value=encoded(payload)) as post:
            self.assertEqual(gemini.send_generation(topic, self.approval(topic)), short_valid)
        post.assert_called_once()
        self.assertEqual(self.rows(), [('generation', 'completed', 80, 100, 7)])

    def test_draft_validation_reports_only_structural_details(self):
        sid = self.source['source_id']
        incomplete = json.loads(response(self.value))
        incomplete['candidates'][0]['content']['parts'][0]['text'] = '{"draft":'
        cases = (
            ('REQUIRED_FIELD_MISSING', {'field':'source_ids','expected_type':'array','actual_type':'missing'},
             response(dict(draft=self.draft))),
            ('FIELD_TYPE_INVALID', {'field':'draft','expected_type':'string','actual_type':'integer'},
             response(dict(draft=3, source_ids=[sid]))),
            ('FIELD_TYPE_INVALID', {'field':'source_ids[]','expected_type':'string','actual_type':'boolean'},
             response(dict(draft=self.draft, source_ids=[True]))),
            ('DRAFT_LENGTH_INVALID', {'field':'draft','string_length':1,'byte_length':1},
             response(dict(draft=' ', source_ids=[sid]))),
            ('DRAFT_LENGTH_INVALID', {'field':'draft','string_length':23000,'byte_length':69000},
             response(dict(draft='가'*23000, source_ids=[sid]))),
            ('DRAFT_FORMAT_INVALID', {'field':'draft','string_length':len(sid)+9},
             response(dict(draft='[자료 ID: '+sid+']', source_ids=[sid]))),
            ('JSON_PARSE_FAILED', {'field':'result','string_length':9}, encoded(incomplete)),
            ('SOURCE_IDS_INVALID', {'field':'source_ids','count':0,'allowed_count':1},
             response(dict(draft=self.draft, source_ids=[]))),
            ('SOURCE_IDS_INVALID', {'field':'source_ids','count':1,'cited_count':0,'cited_not_listed':0,
                                    'listed_not_cited':1,'cited_unknown':0,'multi_id_markers':0},
             response(dict(draft='인용이 없는 원고', source_ids=[sid]))),
            ('SOURCE_IDS_INVALID', {'field':'source_ids','count':1,'cited_count':1,'cited_not_listed':1,
                                    'listed_not_cited':1,'cited_unknown':1,'multi_id_markers':1},
             response(dict(draft='두 자료 근거 [자료 ID: '+sid+', '+sid+']', source_ids=[sid]))),
        )
        for code, details, raw in cases:
            with self.subTest(code=code, details=details):
                self.assertEqual(self.diagnose(code=code, status='invalid_result', tokens=(80,100,7), raw=raw),
                                 details)

    def test_candidate_and_content_failure_codes_preserve_settled_usage(self):
        template = json.loads(response(self.value))
        original, = template['candidates']
        cases = (
            ('CANDIDATE_MISSING', [], 'candidates'),
            ('CANDIDATE_COUNT_INVALID', [original, original], 'candidates'),
            ('FINISH_REASON_INVALID', [dict(original, finishReason='provider supplied unknown')], 'candidates[].finishReason'),
            ('CONTENT_MISSING', [dict(original, content={'role':'model','parts':[]})], 'candidates[].content.parts'),
            ('CONTENT_PART_INVALID', [dict(original, content={'role':'user','parts':[{'text':'ignored'}]})],
             'candidates[].content.role'),
            ('CONTENT_PART_INVALID', [dict(original, content={'role':'model','parts':[{'functionCall':{}}]})],
             'candidates[].content.parts[]'),
        )
        for code, candidates, field in cases:
            with self.subTest(code=code, field=field):
                details = self.diagnose(code=code,status='invalid_result',tokens=(80,100,7),
                                        raw=encoded(dict(template,candidates=candidates)))
                self.assertEqual(details['field'], field)
                self.assertNotIn('provider supplied unknown', json.dumps(details))

    def test_process_socket_guard_blocks_the_actual_gemini_wire_before_connect(self):
        body = self.body()
        # The offline runner intercepts create_connection before DNS. Exercise
        # the real urllib wiring up to that boundary, without a real lookup.
        with (patch('socket.create_connection', side_effect=PermissionError('offline process guard')) as boundary,
              patch('socket.getaddrinfo') as dns, patch('socket.socket.connect') as connect):
            with self.assertRaises(gemini.GeminiDiagnosticError) as error:
                gemini.send_generation(body, self.approval(body))
        self.assertEqual(error.exception.code, 'UNKNOWN_ERROR')
        self.assertEqual(boundary.call_args.args[0], ('generativelanguage.googleapis.com', 443))
        dns.assert_not_called()
        connect.assert_not_called()
        self.assertEqual(self.rows(), [('generation', 'uncertain', None, None, None)])

    def test_quota_error_halts_distinct_requests_on_same_day(self):
        problem = HTTPError(ENDPOINT, 429, KEY, {}, io.BytesIO(KEY.encode()))
        with patch('gemini_operating.post_gemini', side_effect=problem) as post:
            for topic in ('공개 주제 하나', '공개 주제 둘'):
                body = self.body(topic)
                with self.assertRaises(gemini.GeminiError) as failure:
                    gemini.send_generation(body, self.approval(body))
                self.assertNotIn(KEY, str(failure.exception))
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self.rows()[0][1], 'rate_limited')

    def test_reported_usage_above_reservation_freezes_day(self):
        body = self.body()
        with patch('gemini_operating.post_gemini', return_value=response(self.value, output_count=gemini.LIMITS['generation'] + 100)) as post:
            with self.assertRaisesRegex(gemini.GeminiError, '예약을 초과'):
                gemini.send_generation(body, self.approval(body))
            new = self.body('가상 추가 주제')
            with self.assertRaisesRegex(gemini.GeminiError, '사용량 제한이 기록'):
                gemini.send_generation(new, self.approval(new))
        self.assertEqual(post.call_count, 1)
        self.assertEqual(self.rows(), [('generation', 'over_limit', 80, gemini.LIMITS['generation'] + 100, 7)])

    def test_monthly_cap_counts_pending_prior_days(self):
        with patch.dict(os.environ, {'GEMINI_FREE_LIMITS': json.dumps(dict(usage.APP_LIMITS, requests_month=1))}):
            confirmed = usage.configuration()
        usage.reserve(self.path, confirmed, purpose='generation', request_id='one', digest='one',
                      input_reserve=100, output_reserve=2000)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE attempts SET day=substr(day,1,7)||'-00', started=started-90")
        with self.assertRaisesRegex(usage.GeminiError, '앱 사용 상한'):
            usage.reserve(self.path, confirmed, purpose='generation', request_id='two', digest='two',
                          input_reserve=100, output_reserve=2000)

    def test_app_caps_and_atomic_reservation_survive_an_unfinished_attempt(self):
        limit = dict(usage.APP_LIMITS, rpd=1)
        with patch.dict(os.environ, {'GEMINI_FREE_LIMITS': json.dumps(limit)}):
            confirmed = usage.configuration()
            def reserve_one(n):
                try:
                    usage.reserve(self.path, confirmed, purpose='review', request_id=str(n), digest=str(n),
                                  input_reserve=1000, output_reserve=4000)
                    return 'reserved'
                except usage.GeminiError:
                    return 'blocked'

            with ThreadPoolExecutor(2) as workers:
                self.assertCountEqual(workers.map(reserve_one, (1, 2)), ['reserved', 'blocked'])
        self.assertEqual(usage.snapshot(self.path), (1, 1, 1))
        self.assertEqual(self.rows(), [('review', 'reserved', None, None, None)])
        body = self.body()
        with patch.dict(os.environ, {'GEMINI_FREE_LIMITS': json.dumps(dict(usage.APP_LIMITS, input_tpm=100))}):
            with patch('gemini_operating.post_gemini') as post, self.assertRaisesRegex(gemini.GeminiError, '토큰'):
                gemini.send_generation(body, self.approval(body))
            post.assert_not_called()

    def test_review_callback_requires_consent_and_revalidates_citations(self):
        state = dict(active_work_id='free', draft=DRAFT, draft_title='가상 제목', manual_sources=[self.source])
        session.synchronize(state)
        session.action(state, self.root, 'local')
        epoch = state['semantic_epoch']
        sentence = state['semantic_review']['sentences'][0]
        sid = sentence['sentence_id']
        state['semantic_mode_' + epoch] = gemini.REVIEW_MODE
        state['semantic_claims_' + epoch] = [sid]
        state['semantic_candidates_' + epoch + '_' + sid] = [sentence['candidates'][0]['candidate']['candidate_id']]
        with patch('gemini_operating.post_gemini') as post:
            session.action(state, self.root, 'execute')
            post.assert_not_called()
            session.action(state, self.root, 'preview')
            current = state['semantic_preview']
            self.assertEqual(json.loads(current['body'])['model'], gemini.MODEL)
            self.assertIn('generationConfig', json.loads(current['wire']))
            post.return_value = response(response_data(current))
            state['semantic_consent_' + state['semantic_consent_epoch']] = True
            session.action(state, self.root, 'consent')
            session.action(state, self.root, 'execute')
            session.action(state, self.root, 'execute')
        post.assert_called_once()
        self.assertEqual(state['semantic_result']['model'], gemini.MODEL)
        self.assertFalse(state['semantic_result']['publication_ready'])
        self.assertEqual(state['draft'], DRAFT)
        self.assertEqual(self.rows()[0][:2], ('review', 'completed'))
        session.action(state, self.root, 'ack', state['semantic_result']['request_revision'])
        session.action(state, self.root, 'archive', state['semantic_ack_record_id'])
        self.assertIsNone(state.get('semantic_archive_error'))
        record, = state['ai_review_records']['records']
        self.assertEqual(record['ai_result'], state['semantic_result']['ai_result'])

    def test_review_diagnostics_do_not_log_untrusted_values_and_preserve_usage(self):
        review = review_claims(DRAFT, [self.source])
        sentence, = review['sentences']
        selected = {sentence['sentence_id']: [sentence['candidates'][0]['candidate']['candidate_id']]}
        with patch.dict(gemini.MAX_INPUT, review=1500), self.assertRaisesRegex(gemini.GeminiError, '입력 상한'):
            gemini.prepare_review(review, DRAFT, [self.source], '', selections=selected,
                                  context_radius=120, root=self.root)  # a review has its own, smaller limit
        prepared = gemini.prepare_review(review, DRAFT, [self.source], '', selections=selected,
                                         context_radius=120, root=self.root)
        body = prepared['wire']
        unknown = 'untrusted_provider_value'
        cases = (
            ('REVIEW_SENTENCE_ID', lambda value, item, quote: item.update(sentence_id=unknown)),
            ('REVIEW_ASSESSMENT_CANDIDATE', lambda value, item, quote: item.update(candidate_id=unknown)),
            ('REVIEW_CITATION_CANDIDATE', lambda value, item, quote: quote.update(candidate_id=unknown)),
            ('REVIEW_CITATION_SOURCE', lambda value, item, quote: quote.update(source_id=unknown)),
            ('REVIEW_CITATION_RANGE', lambda value, item, quote: quote.update(end=2**31)),
            ('REVIEW_CITATION_TEXT', lambda value, item, quote: quote.update(text=unknown)),
            ('REVIEW_ASSESSMENT_MISSING', lambda value, item, quote: value['assessments'].clear()),
            ('REVIEW_ASSESSMENT_DUPLICATE', lambda value, item, quote: value['assessments'].append(item)),
            ('REVIEW_SCHEMA_FIELDS', lambda value, item, quote: item.pop('reason')),
            ('REVIEW_SCHEMA_FIELDS', lambda value, item, quote: value.update({unknown: 1})),
            ('REVIEW_SCHEMA_TYPE', lambda value, item, quote: quote.update(end=True)),
            ('SENSITIVE_CONTENT', lambda value, item, quote: item.update(reason=KEY)),
        )
        for reason, mutate in cases:
            with self.subTest(reason=reason), tempfile.TemporaryDirectory(dir=self.root) as folder:
                value = response_data(prepared)
                assessment, = value['assessments']
                cite, = assessment['citations']
                mutate(value, assessment, cite)
                raw = GeminiHTTPBody(response(value), 200)
                ledger = Path(folder) / 'AIBlogAutomation' / 'gemini-free-v1' / 'usage.sqlite3'
                usage.initialize(ledger)
                with (patch('gemini_operating.ledger_path', return_value=ledger),
                      patch('gemini_operating.post_gemini', return_value=raw) as post):
                    with self.assertRaises(gemini.GeminiDiagnosticError) as captured:
                        gemini.send_review(prepared, self.approval(body))
                    with self.assertRaisesRegex(gemini.GeminiError, '같은 Gemini 요청'):
                        gemini.send_review(prepared, self.approval(body))
                post.assert_called_once()
                diagnostic = captured.exception.details
                self.assertEqual(diagnostic['reason_code'], reason)
                is_citation = reason.startswith('REVIEW_CITATION')
                expected_stage = 'review_citations' if is_citation else 'review_validation'
                if reason == 'SENSITIVE_CONTENT':
                    expected_stage = 'response_safety'
                self.assertEqual(diagnostic['stage'], expected_stage)
                self.assertEqual(diagnostic['request_sha256'], gemini.request_hash(body))
                self.assertEqual(diagnostic['response_sha256'], sha256(raw).hexdigest())
                self.assertEqual(diagnostic['http_status'], 200)
                self.assertEqual(diagnostic['ledger_status'], 'invalid_result')
                self.assertEqual(diagnostic['usage'], {'input': 80, 'output': 100, 'thoughts': 7})
                self.assertNotIn(unknown, json.dumps(diagnostic))
                self.assertNotIn(KEY, json.dumps(diagnostic))
                with closing(sqlite3.connect(ledger)) as db:
                    self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                    self.assertEqual(db.execute('SELECT status,input,output,thoughts FROM attempts').fetchall(),
                                     [('invalid_result', 80, 100, 7)])

    def test_generation_ui_blocks_old_approval_after_draft_change(self):
        app = prepared_app(app_source(self.root), topic='가상 주제')
        app.session_state['manual_sources'] = [self.source]
        app.run()
        # 무료 실행(GEMINI_FREE_ENABLE=1): 방식·자료가 기본 선택되고 요청이 자동 준비된다.
        self.assertEqual(app.session_state['generation_mode'], gemini.GENERATION_MODE)
        self.assertEqual(app.session_state['ai_generation_source_ids'], [self.source['source_id']])
        self.assertIsNotNone(app.session_state['ai_generation_prepared'])

        def button(label):
            return next(item for item in app.button if item.label == label)

        def prepare():
            if any(item.label == 'AI 원고 생성 요청 다시 준비' for item in app.button):
                button('AI 원고 생성 요청 다시 준비').click().run()

        # 체크박스 없이 버튼 1개: 동의 + 생성 호출 1회.
        self.assertFalse(any((x.key or '').startswith('ai_generation_consent_') for x in app.checkbox))
        self.assertFalse(button('동의하고 원고 생성').disabled)
        app.session_state['draft'] = '편집한 원고'
        app.run()
        self.assertTrue(button('동의하고 원고 생성').disabled)
        prepare()
        with patch('gemini_operating.post_gemini', return_value=response(self.value)) as post:
            button('동의하고 원고 생성').click().run()
        post.assert_called_once()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state['draft'], self.draft)
        self.assertFalse(app.session_state['approval'])
