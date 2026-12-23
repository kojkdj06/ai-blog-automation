"""Offline tests for simplify-2: batch web registration, input allocation, one-click consent, auto checks.

Network is never opened: collection uses fixtures written to a temp project, and every Gemini
transport is mocked. A socket guard fails the test if anything tries to connect.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from app_test_support import app_source, prepared_app
from html_extraction import extract_html
import gemini_operating as gemini
import gemini_usage as usage
from manual_sources import revision, validate_sources
from source_provenance import lookup_provenance
from test_gemini_operating import KEY, PUBLIC_TEXT, response
from test_semantic_review import DRAFT
import web_batch
from web_import import WebImportError, WebPreview
from writer import MAX_EXCERPT_CHARS, build_generation_input

from manual_sources import make_source as _make_source
import itertools

_ids = itertools.count()


def make_source(*args, **kwargs):
    """Deterministic, letters-only source ids so a random UUID can never trip the sensitive-content regex."""
    row = _make_source(*args, **kwargs)
    number, name = next(_ids), ''
    while True:
        number, rest = divmod(number, 26)
        name += chr(97 + rest)
        if not number:
            break
    row['source_id'] = 'source-' + name
    return row


BODY = ('청년도약계좌는 청년의 자산 형성을 돕는 제도입니다. 가입 대상은 만 19세부터 34세까지이며 소득 조건이 있습니다. '
        '월 최대 70만 원까지 납입할 수 있고 정부 기여금이 지급됩니다. ') * 6
NOISE_HTML = """<html><head><meta charset="utf-8"><title>청년도약계좌 안내 | 서민금융진흥원</title>
<meta property="og:site_name" content="서민금융진흥원 청년정책">
<meta property="article:published_time" content="2026-11-03T09:00:00+09:00"></head><body>
<p>Loading...</p><p>메뉴</p><p>공유하기</p><p>본문 바로가기</p><h1>청년도약계좌 안내</h1><p>{body}</p></body></html>"""
PLAIN_HTML = """<html><head><meta charset="utf-8"><title>안내문</title></head><body>
<p>게시일 2026.10.05 행정안전부 보도자료입니다.</p><p>{body}</p></body></html>"""


class NoNetworkMixin:
    def block_network(self):
        def refuse(*args, **kwargs):
            raise AssertionError('network access attempted')
        self.enterContext(patch('socket.socket.connect', refuse))
        self.enterContext(patch('socket.getaddrinfo', refuse))


class MetadataTests(unittest.TestCase):
    def test_parse_urls_limits_blank_lines_and_repeats(self):
        urls = web_batch.parse_urls(' https://a.example/1 \n\nhttps://a.example/2\nhttps://a.example/1\n')
        self.assertEqual(urls, ['https://a.example/1', 'https://a.example/2'])
        eight = '\n'.join(f'https://a.example/{n}' for n in range(8))
        self.assertEqual(len(web_batch.parse_urls(eight)), 8)
        for bad in ('', '  \n ', eight + '\nhttps://a.example/9'):
            with self.subTest(bad=bad[:20]), self.assertRaises(web_batch.WebBatchError):
                web_batch.parse_urls(bad)

    def test_publisher_order_og_site_name_then_table_then_domain(self):
        self.assertEqual(web_batch.publisher_for({'og:site_name': ' 가상  사이트 '}, 'https://www.mois.go.kr/x'), '가상 사이트')
        table = {
            'https://www.mois.go.kr/a': '행정안전부',
            'https://www.korea.kr/news/1': '정책브리핑(대한민국 정책포털)',
            'https://www.seoul.go.kr/story': '서울특별시',
            'https://eiec.kdi.re.kr/policy/x.do': 'KDI 경제정보센터',
            'https://www.kdi.re.kr/a': 'KDI 한국개발연구원',
            'https://www.kinfa.or.kr/p': '서민금융진흥원',
            'https://ko.wikipedia.org/wiki/x': '위키백과',
        }
        for url, expected in table.items():
            with self.subTest(url=url):
                self.assertEqual(web_batch.publisher_for({}, url), expected)
        self.assertEqual(web_batch.publisher_for({}, 'https://www.example.org/a'), 'example.org')
        self.assertEqual(web_batch.publisher_for({}, 'https://news.example.org/a'), 'news.example.org')
        self.assertEqual(web_batch.publisher_for({'og:site_name': 'x' * 200}, 'https://www.moef.go.kr/'), '기획재정부')

    def test_published_date_meta_first_then_body_estimate(self):
        self.assertEqual(web_batch.published_for({'article:published_time': '2026-11-03T09:00:00+09:00'}, '본문 2020.01.01'),
                         ('2026-11-03', 'meta'))
        self.assertEqual(web_batch.published_for({'datepublished': '20260302'}, ''), ('2026-03-02', 'meta'))
        self.assertEqual(web_batch.published_for({}, '앞부분 2026.10.05 등록, 이후 2026-11-30'), ('2026-10-05', 'body_estimate'))
        self.assertEqual(web_batch.published_for({}, '수정 2026-9-3 기준'), ('2026-09-03', 'body_estimate'))
        # 달력에 없는 날짜는 건너뛰고 다음 후보를 쓴다.
        self.assertEqual(web_batch.published_for({'article:published_time': '2026-13-45'}, '2026.02.30 그리고 2026.03.04'),
                         ('2026-03-04', 'body_estimate'))
        self.assertEqual(web_batch.published_for({}, '날짜 없음'), ('', ''))

    def test_clean_text_starts_at_title_and_drops_leading_noise(self):
        text = '\n\n'.join(['Loading...', '메뉴', '공유하기', '청년도약계좌 안내', BODY.strip(), '공유하기'])
        cleaned = web_batch.clean_text('청년도약계좌 안내 | 서민금융진흥원', text)
        self.assertTrue(cleaned.startswith('청년도약계좌 안내'))
        self.assertNotIn('Loading', cleaned)
        self.assertNotIn('메뉴', cleaned)
        self.assertIn(BODY.strip(), cleaned)

    def test_clean_text_without_title_uses_noise_and_short_line_rules(self):
        text = '\n\n'.join(['본문 바로가기', '메뉴', '목록', BODY.strip()])
        self.assertEqual(web_batch.clean_text('', text), BODY.strip())

    def test_clean_text_is_empty_when_nothing_to_remove_or_too_destructive(self):
        self.assertEqual(web_batch.clean_text('안내', BODY.strip()), '')
        text = '\n\n'.join(['공유하기'] * 3 + ['안내 제목', '짧은 본문'])
        self.assertEqual(web_batch.clean_text('안내 제목', text), '안내 제목\n\n짧은 본문')
        long_head = '\n\n'.join(['머리말 ' * 40] * 5 + ['안내 제목', '끝'])
        self.assertEqual(web_batch.clean_text('안내 제목', long_head), '')

    def test_clean_text_finds_title_line_when_quote_styles_differ(self):
        # 실제 사례: 페이지 제목은 굽은 따옴표, 본문 제목 줄은 곧은 따옴표. 메뉴만 남고 본문이 잘리면 안 된다.
        menu = ['행정분야 누리집 - 서울특별시'] + ['메뉴 항목 %d' % i for i in range(40)]
        text = '\n\n'.join(menu + ["'서울형 AI 윤리' 제정… AI 행정에 신뢰 기준 세웠다", '인쇄', '스크랩 열기',
                                   BODY.strip(), '추천하기0', '본 저작물은 "공공누리" 제4유형'])
        cleaned = web_batch.clean_text('‘서울형 AI 윤리’ 제정… AI 행정에 신뢰 기준 세웠다', text)
        self.assertTrue(cleaned.startswith("'서울형 AI 윤리' 제정"))
        self.assertIn(BODY.strip(), cleaned)
        self.assertNotIn('메뉴 항목', cleaned)
        self.assertNotIn('공공누리', cleaned)
        original = set(text.split('\n'))
        self.assertTrue(all(line in original for line in cleaned.split('\n')))

    def test_clean_text_result_only_contains_original_lines(self):
        text = '\n\n'.join(['Loading...', '청년도약계좌 안내', BODY.strip(), '목록'])
        cleaned = web_batch.clean_text('청년도약계좌 안내', text)
        original = set(text.split('\n'))
        self.assertTrue(all(line in original for line in cleaned.split('\n')))


class RowSchemaTests(unittest.TestCase):
    def setUp(self):
        self.text = '머리\n\n' + BODY.strip()

    def test_old_rows_stay_valid_and_optional_fields_are_omitted_when_unused(self):
        row = make_source('제목', '기관', url='https://a.example/x', text=self.text)
        self.assertNotIn('clean_text', row)
        self.assertNotIn('published_basis', row)
        same = make_source('제목', '기관', text=self.text, clean_text=self.text)
        self.assertNotIn('clean_text', same)
        validate_sources([row, same])

    def test_clean_text_keeps_original_text_and_hash(self):
        row = make_source('제목', '기관', text=self.text, clean_text=BODY.strip(), published_at='2026-10-05',
                          published_basis='body_estimate')
        self.assertEqual(row['text'], self.text)
        self.assertEqual(row['sha256'], sha256(self.text.encode()).hexdigest())
        self.assertEqual(row['clean_text'], BODY.strip())
        validate_sources([row])
        self.assertNotEqual(revision([row]), revision([make_source('제목', '기관', text=self.text)]))

    def test_invented_or_inconsistent_extra_fields_are_rejected(self):
        base = make_source('제목', '기관', text=self.text)
        for extra in ({'clean_text': '원문에 없는 문장입니다.'}, {'clean_text': self.text}, {'clean_text': ''},
                      {'published_basis': 'meta'}, {'unknown_field': 'x'}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                validate_sources([dict(base, **extra)])
        dated = make_source('제목', '기관', text=self.text, published_at='2026-10-05')
        with self.assertRaises(ValueError):
            validate_sources([dict(dated, published_basis='guess')])


class InputAllocationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch('gemini_operating.check_web_provenance', return_value={'status': 'unchanged'}))

    def rows(self, count, size=12000):
        return [make_source(f'공개 자료 {n}', '가상 기관', url=f'https://www.example.org/{n}',
                            text=(f'{n}번 자료의 설명입니다. ' + '정책 안내 문장이 이어집니다. ' * 800)[:size]) for n in range(count)]

    def chars(self, rows):
        body = gemini.prepare_generation('가상 주제', '', rows, root=self.root)
        self.assertLessEqual(len(body) + 1024, gemini.MAX_INPUT['generation'])
        return gemini.generation_summary(body), body

    def test_single_source_gets_up_to_the_character_cap(self):
        summary, _ = self.chars(self.rows(1))
        self.assertEqual(summary['chars'], MAX_EXCERPT_CHARS)
        self.assertEqual((summary['clipped'], summary['clipped_to']), (1, MAX_EXCERPT_CHARS))

    def test_eight_sources_of_ordinary_length_are_sent_whole(self):
        rows = self.rows(8, size=2500)  # an average press release after trimming
        summary, body = self.chars(rows)
        self.assertEqual((summary['chars'], summary['clipped']), (8 * 2500, 0))
        excerpts = json.loads(json.loads(body)['contents'][0]['parts'][0]['text'])['evidence_excerpts']
        self.assertEqual([row['excerpt'] for row in excerpts], [row['text'] for row in rows])

    def test_a_long_source_uses_what_the_short_ones_leave(self):
        summary, _ = self.chars(self.rows(1) + self.rows(5, size=2500))
        self.assertEqual(summary['clipped'], 1)
        self.assertEqual(summary['chars'], summary['clipped_to'] + 5 * 2500)
        self.assertGreater(summary['clipped_to'], 6000)

    def test_budget_is_shared_so_more_sources_mean_less_each_within_the_limit(self):
        per = {}
        for count in (1, 2, 4, 8):
            summary, _ = self.chars(self.rows(count))
            self.assertEqual(summary['sources'], count)
            per[count] = summary['chars'] / count
        self.assertGreater(per[2], per[4])
        self.assertGreater(per[4], per[8])
        self.assertGreaterEqual(per[8], gemini.MIN_EXCERPT_CHARS)
        self.assertLessEqual(per[1], MAX_EXCERPT_CHARS)

    def test_short_sources_are_not_padded(self):
        rows = self.rows(3, size=500)
        summary, _ = self.chars(rows)
        self.assertEqual(summary['chars'], 1500)

    def test_trimmed_copy_is_what_the_model_sees_and_hashes_stay_original(self):
        noisy = 'Loading...\n\n메뉴\n\n' + '청년 정책 본문 문장입니다. ' * 20
        trimmed = '청년 정책 본문 문장입니다. ' * 20
        row = make_source('공개 자료', '가상 기관', url='https://www.example.org/a', text=noisy, clean_text=trimmed.strip())
        data = build_generation_input('주제', '', [row], max_chars=4000)
        excerpt = data['evidence_excerpts'][0]
        self.assertNotIn('Loading', excerpt['excerpt'])
        self.assertEqual(excerpt['excerpt'], trimmed.strip())
        self.assertEqual(excerpt['source_sha256'], sha256(noisy.encode()).hexdigest())
        plain = make_source('공개 자료', '가상 기관', url='https://www.example.org/b', text=noisy)
        self.assertIn('Loading', build_generation_input('주제', '', [plain])['evidence_excerpts'][0]['excerpt'])

    def test_default_window_is_unchanged_for_other_callers(self):
        row = self.rows(1)[0]
        self.assertEqual(len(build_generation_input('주제', '', [row])['evidence_excerpts'][0]['excerpt']), 600)
        with self.assertRaises(ValueError):
            build_generation_input('주제', '', [row], max_chars=MAX_EXCERPT_CHARS + 1)

    def test_hard_limit_still_fails_when_even_the_minimum_does_not_fit(self):
        with (patch.dict(gemini.MAX_INPUT, generation=3000),
              self.assertRaisesRegex(gemini.GeminiError, '입력 상한')):
            gemini.prepare_generation('가상 주제', '', self.rows(8), root=self.root)


def raw_html(template):
    return template.format(body=BODY).encode('utf-8')


class BatchCollectionTests(NoNetworkMixin, unittest.TestCase):
    def setUp(self):
        self.block_network()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.root / 'data' / 'private' / 'documents').mkdir(parents=True)
        self.calls = []
        self.pages = {}

    def preview(self, url, raw, final_url=None):
        extracted = extract_html(raw)
        path = self.root / 'data' / 'private' / 'documents' / (uuid4().hex + '.bin')
        path.write_bytes(raw)
        return WebPreview(str(uuid4()), url, final_url or url, extracted.title, extracted.text, extracted.raw_sha256,
                          extracted.text_sha256, str(path), datetime.now(timezone(timedelta(hours=9))).isoformat())

    def fake(self, url, root, *, enabled=False):
        self.calls.append((url, enabled))
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        return self.preview(url, page)

    def test_collects_in_order_once_each_and_skips_failures_with_a_reason(self):
        urls = ['https://www.kinfa.or.kr/a', 'https://www.example.org/missing', 'https://www.mois.go.kr/b']
        self.pages = {urls[0]: raw_html(NOISE_HTML), urls[1]: WebImportError('수집 실패 — 가상 사유'), urls[2]: raw_html(PLAIN_HTML)}
        items, rows = web_batch.collect_batch(urls, self.root, collect=self.fake)
        self.assertEqual(self.calls, [(url, True) for url in urls])
        self.assertEqual([item['status'] for item in items], ['등록(미검증)', '실패', '등록(미검증)'])
        self.assertEqual(items[1]['reason'], '수집 실패 — 가상 사유')
        self.assertEqual(len(rows), 2)
        validate_sources(rows)
        self.assertTrue(all(row['verification_status'] == 'unverified' for row in rows))

    def test_row_has_automatic_publisher_date_trimmed_copy_and_unchanged_original(self):
        url = 'https://www.kinfa.or.kr/a'
        raw = raw_html(NOISE_HTML)
        self.pages = {url: raw}
        items, rows = web_batch.collect_batch([url], self.root, collect=self.fake)
        row, = rows
        extracted = extract_html(raw)
        self.assertEqual(row['publisher'], '서민금융진흥원 청년정책')
        self.assertEqual((row['published_at'], row['published_basis']), ('2026-11-03', 'meta'))
        self.assertEqual(row['text'], extracted.text)
        self.assertEqual(row['sha256'], sha256(extracted.text.encode()).hexdigest())
        self.assertIn('Loading', row['text'])
        self.assertNotIn('Loading', row['clean_text'])
        self.assertTrue(row['clean_text'].startswith('청년도약계좌 안내'))
        self.assertEqual(items[0]['chars'], len(extracted.text))
        # 원본 보관·출처 기록(해시)은 그대로이고 등록 직후 'unchanged'.
        info = lookup_provenance(self.root, row)
        self.assertEqual(info['status'], 'unchanged')
        self.assertEqual(info['metadata']['raw_sha256'], extracted.raw_sha256)
        self.assertEqual(info['metadata']['extracted_text_sha256'], extracted.text_sha256)

    def test_body_date_is_marked_as_an_estimate_and_table_shows_it(self):
        url = 'https://www.mois.go.kr/b'
        self.pages = {url: raw_html(PLAIN_HTML)}
        items, rows = web_batch.collect_batch([url], self.root, collect=self.fake)
        self.assertEqual((rows[0]['published_at'], rows[0]['published_basis']), ('2026-10-05', 'body_estimate'))
        self.assertEqual(rows[0]['publisher'], '행정안전부')
        shown = web_batch.table(items)[0]
        self.assertEqual(shown['발행일'], '2026-10-05 (추정)')
        self.assertEqual(set(shown), {'결과', '제목', '출처', '발행일', '글자 수', '사유'})

    def test_already_registered_url_is_skipped_and_not_retried(self):
        url = 'https://www.kinfa.or.kr/a'
        self.pages = {url: raw_html(NOISE_HTML)}
        _, rows = web_batch.collect_batch([url], self.root, collect=self.fake)
        items, again = web_batch.collect_batch([url], self.root, existing=rows, collect=self.fake)
        self.assertEqual(again, [])
        self.assertEqual(items[0]['status'], '건너뜀')
        self.assertEqual(len(self.calls), 2)

    def test_unexpected_error_is_reported_without_stopping_the_batch(self):
        urls = ['https://www.example.org/boom', 'https://www.mois.go.kr/b']
        self.pages = {urls[0]: RuntimeError('boom'), urls[1]: raw_html(PLAIN_HTML)}
        items, rows = web_batch.collect_batch(urls, self.root, collect=self.fake)
        self.assertEqual([item['status'] for item in items], ['실패', '등록(미검증)'])
        self.assertEqual(len(rows), 1)
        self.assertNotIn('boom', items[0]['reason'])


class SimplifyAppBase(NoNetworkMixin, unittest.TestCase):
    free = True

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = self.root / 'AIBlogAutomation' / 'gemini-free-v1' / 'usage.sqlite3'
        usage.initialize(path)
        env = dict(AIBLOG_AI_MODE='free', GEMINI_API_KEY=KEY, GEMINI_FREE_KEY_SHA256=sha256(KEY.encode()).hexdigest(),
                   GEMINI_FREE_CONFIRMED_AT=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
                   GEMINI_FREE_LIMITS=json.dumps(usage.APP_LIMITS), GEMINI_FREE_ENABLE='1')
        self.enterContext(patch.dict(os.environ, env))
        self.enterContext(patch('gemini_operating.ledger_path', return_value=path))
        self.enterContext(patch('gemini_operating.check_web_provenance', return_value={'status': 'unchanged'}))
        (self.root / 'data' / 'private' / 'documents').mkdir(parents=True)

    @staticmethod
    def button(app, label):
        return next((b for b in app.button if b.label == label), None)

    def start(self, rows=None, **inputs):
        app = prepared_app(app_source(self.root), topic='청년도약계좌', **inputs)
        if rows is not None:
            app.session_state['manual_sources'] = rows
            app.run()
        return app


class BatchUITests(SimplifyAppBase):
    def setUp(self):
        super().setUp()
        self.helper = BatchCollectionTests('test_collects_in_order_once_each_and_skips_failures_with_a_reason')
        self.helper.root = self.root
        self.helper.calls = []
        self.helper.pages = {}

    def run_batch(self, app, text, *, enable=True):
        if enable:
            app.checkbox(key='web_enabled').check().run()
        app.text_area(key='web_batch_urls').set_value(text).run()
        self.button(app, '웹 원문 일괄 수집·등록').click().run()

    def test_one_click_registers_successes_and_shows_a_result_table(self):
        ok1, bad, ok2 = 'https://www.kinfa.or.kr/a', 'https://www.example.org/x', 'https://www.mois.go.kr/b'
        self.helper.pages = {ok1: raw_html(NOISE_HTML), bad: WebImportError('수집 실패 — 가상 사유'), ok2: raw_html(PLAIN_HTML)}
        app = self.start([])
        with patch('web_batch.collect_preview', side_effect=self.helper.fake):
            self.run_batch(app, '\n'.join([ok1, bad, ok2]))
        self.assertFalse(app.exception)
        rows = app.session_state['manual_sources']
        self.assertEqual([row['url'] for row in rows], [ok1, ok2])
        self.assertEqual(self.helper.calls, [(ok1, True), (bad, True), (ok2, True)])
        shown = app.dataframe[0].value.to_dict('records')
        self.assertEqual([r['결과'] for r in shown], ['등록(미검증)', '실패', '등록(미검증)'])
        self.assertEqual(shown[1]['사유'], '수집 실패 — 가상 사유')
        self.assertIn('2026-10-05 (추정)', [r['발행일'] for r in shown])
        self.assertTrue(any('2건을 미검증 자료로 등록' in info.value for info in app.info))
        # 확인 체크 없이 바로 등록되며 결과 재실행에서 다시 수집하지 않는다.
        app.run()
        self.assertEqual(len(self.helper.calls), 3)

    def test_nine_urls_and_disabled_collection_are_rejected_before_any_request(self):
        app = self.start([])
        with patch('web_batch.collect_preview', side_effect=self.helper.fake):
            self.run_batch(app, '\n'.join(f'https://www.example.org/{n}' for n in range(9)))
            self.assertTrue(any('최대 8개' in w.value for w in app.warning))
            app2 = self.start([])
            self.run_batch(app2, 'https://www.example.org/1', enable=False)
            self.assertTrue(any('활성화' in w.value for w in app2.warning))
        self.assertEqual(self.helper.calls, [])
        self.assertEqual(app.session_state['manual_sources'], [])

    def test_all_failed_registers_nothing_and_never_retries(self):
        url = 'https://www.example.org/x'
        self.helper.pages = {url: WebImportError('수집 실패 — 가상 사유')}
        app = self.start([])
        with patch('web_batch.collect_preview', side_effect=self.helper.fake):
            self.run_batch(app, url)
            app.run()
        self.assertEqual(app.session_state['manual_sources'], [])
        self.assertEqual(self.helper.calls, [(url, True)])
        self.assertTrue(any('자동으로 다시 시도하지 않습니다' in w.value for w in app.warning))

    def test_single_url_advanced_flow_is_still_available(self):
        app = self.start([])
        self.assertTrue(any(e.label.startswith('단건 수집') for e in app.expander))
        self.assertEqual(app.text_input(key='web_url').value, '')


class OneClickAndAutoCheckTests(SimplifyAppBase):
    def setUp(self):
        super().setUp()
        self.source = make_source('가상 공개 안내', '가상 기관', url='https://www.example.org/notice', text=PUBLIC_TEXT)
        self.draft = ('가상 정책을 안내합니다. [자료 ID: ' + self.source['source_id'] + ']\n\n'
                      '지원 금액은 99만원입니다.')
        self.value = dict(draft=self.draft, source_ids=[self.source['source_id']])

    def test_consent_line_shows_counts_and_usage_and_one_click_is_one_call(self):
        app = self.start([self.source])
        captions = ' '.join(c.value for c in app.caption)
        self.assertIn('전송 내용 요약: 등록 자료 1건', captions)
        self.assertIn('오늘 ', captions)
        self.assertIn('정확히 1회', captions)
        self.assertEqual([b.label for b in app.button if '생성' in b.label], ['동의하고 원고 생성'])
        self.assertFalse(any((c.key or '').startswith('ai_generation_consent_') for c in app.checkbox))
        with patch('gemini_operating.post_gemini', return_value=response(self.value)) as post:
            self.button(app, '동의하고 원고 생성').click().run()
            for _ in range(2):
                app.run()
        post.assert_called_once()
        self.assertFalse(app.exception)
        self.assertEqual(app.session_state['draft'], self.draft)

    def test_citation_mismatch_shows_diagnostic_counts_without_ids(self):
        sid = self.source['source_id']
        value = dict(draft='두 자료 근거 [자료 ID: ' + sid + ', ' + sid + ']', source_ids=[sid])
        app = self.start([self.source])
        with patch('gemini_operating.post_gemini', return_value=response(value)) as post:
            self.button(app, '동의하고 원고 생성').click().run()
        post.assert_called_once()
        shown = ' '.join(e.value for e in app.error)
        self.assertIn('SOURCE_IDS_INVALID', shown)
        self.assertIn('진단: ', shown)
        self.assertIn('"multi_id_markers": 1', shown)
        self.assertNotIn(sid, shown)
        self.assertFalse(app.exception)

    def test_auto_checks_run_locally_in_order_after_a_successful_generation(self):
        import content_quality
        import evidence_candidates
        import semantic_session
        order = []

        def wrap(module, name, label, only=None):
            original = getattr(module, name)

            def call(*args, **kwargs):
                if only is None or only(args):
                    order.append(label)
                return original(*args, **kwargs)
            return patch.object(module, name, side_effect=call)

        with (wrap(evidence_candidates, 'build_candidates', 'evidence'),
              wrap(semantic_session, 'action', 'semantic_action', only=lambda a: a[2] == 'local'),
              wrap(content_quality, 'apply_action', 'quality', only=lambda a: a[3] == 'start')):
            app = self.start([self.source])
            with patch('gemini_operating.post_gemini', return_value=response(self.value)) as post:
                self.button(app, '동의하고 원고 생성').click().run()
        post.assert_called_once()  # 의미 검토(외부 호출)는 실행되지 않음
        self.assertEqual(app.session_state['auto_check_order'], ['evidence_candidates', 'auto_link', 'local_review', 'quality'])
        first = {label: order.index(label) for label in ('evidence', 'semantic_action', 'quality')}
        self.assertLess(first['evidence'], first['semantic_action'])
        self.assertLess(first['semantic_action'], first['quality'])
        state = app.session_state
        self.assertIsNotNone(state['evidence_candidates'])
        self.assertEqual(state['semantic_review']['status'], 'needs_review')
        self.assertIsNone(state.get('semantic_result'))
        self.assertIsNone(state.get('semantic_preview'))
        self.assertFalse(app.exception)

    def test_summary_card_lists_counts_and_sentences_that_need_checking(self):
        app = self.start([self.source])
        self.assertFalse(any(m.label == '문장 수' for m in app.metric))
        with patch('gemini_operating.post_gemini', return_value=response(self.value)):
            self.button(app, '동의하고 원고 생성').click().run()
        metrics = {m.label: m.value for m in app.metric}
        from evidence_candidates import spans
        count = len(list(spans(self.draft)))
        self.assertEqual(metrics['문장 수'], str(count))
        self.assertEqual(int(metrics['근거 연결됨']) + int(metrics['근거 연결 안 됨']), count)
        self.assertGreaterEqual(int(metrics['수치·날짜 불일치 의심']), 1)
        texts = [t.value for t in app.text]
        flagged = [t for t in texts if '지원 금액은 99만원입니다.' in t]
        self.assertTrue(flagged)
        self.assertIn('수치·날짜 불일치 의심', flagged[0])
        self.assertTrue(any('확인이 필요한 문장' in m.value for m in app.markdown))
        self.assertTrue(any('품질 경고' in w.value for w in app.warning) or any('품질 경고 없음' in c.value for c in app.caption))

    def test_failure_of_an_auto_check_keeps_the_generated_draft(self):
        app = self.start([self.source])
        with (patch('gemini_operating.post_gemini', return_value=response(self.value)),
              patch('semantic_session.action', side_effect=RuntimeError('boom'))):
            self.button(app, '동의하고 원고 생성').click().run()
        self.assertEqual(app.session_state['draft'], self.draft)
        self.assertTrue(any('자동 점검 일부를' in w.value for w in app.warning))
        self.assertFalse(app.exception)

    def test_conditional_run_keeps_its_two_step_consent(self):
        app = self.start([self.source])
        app.session_state['workflow_source'] = self.source['source_id']
        app.run()
        self.assertIsNone(self.button(app, '동의하고 원고 생성'))
        self.assertIsNotNone(self.button(app, '실제 AI 원고 생성'))
        self.assertTrue(any((c.key or '').startswith('ai_generation_consent_') for c in app.checkbox))


if __name__ == '__main__':
    unittest.main()
