"""Offline tests for the publication copy (A) and the shortened Gemini free-mode flow (B).

No real Gemini call: transport is mocked and every source is synthetic.
"""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from app_test_support import app_source, prepared_app
import gemini_operating as gemini
import gemini_usage as usage
import publication
from test_gemini_operating import KEY, PUBLIC_TEXT, response
from test_semantic_review import DRAFT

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


DAY = date(2026, 12, 5)


def row(title, publisher='가상 기관', url='https://www.example.org/a', text=PUBLIC_TEXT):
    return make_source(title, publisher, url=url, text=text)


class PublicationBuildTests(unittest.TestCase):
    def setUp(self):
        self.a = row('첫 자료', url='https://www.example.org/a')
        self.b = row('둘째 자료', '다른 기관', url='https://www.example.org/b?x=1&y=2')
        self.rows = [self.a, self.b]

    def draft(self, *ids):
        return '본문입니다. ' + ' 그리고 '.join(f'[자료 ID: {i}]' for i in ids)

    def test_numbers_follow_first_appearance_and_repeat_ids_share_a_number(self):
        draft = self.draft(self.b['source_id'], self.a['source_id'], self.b['source_id'])
        result = publication.build('제목', draft, self.rows, DAY)
        self.assertIn('본문입니다. 그리고 그리고 [1][2]', result.text)  # once at the paragraph end, no duplicates
        self.assertEqual(result.sources, ((1, self.b['source_id']), (2, self.a['source_id'])))
        self.assertNotIn('자료 ID', result.text + result.html)
        lines = result.text.split('출처\n')[1].splitlines()
        self.assertEqual(lines[0], '[1] 둘째 자료 · 다른 기관 · https://www.example.org/b?x=1&y=2')
        self.assertEqual(lines[1], '[2] 첫 자료 · 가상 기관 · https://www.example.org/a')

    def test_base_date_and_notice_are_added(self):
        result = publication.build('제목', self.draft(self.a['source_id']), self.rows, DAY)
        self.assertEqual(result.base_date, '2026-12-05')
        for text in (result.text, result.html):
            self.assertIn('작성 기준일: 2026년 12월 5일', text)
            self.assertIn('자세한 내용은 아래 공식 자료를 확인하세요.', text)  # not a support post
            self.assertNotIn('신청·이용 전', text)

    def test_default_base_date_is_today_in_seoul(self):
        with patch('publication.today', return_value=date(2030, 1, 2)):
            result = publication.build('제목', self.draft(self.a['source_id']), self.rows)
        self.assertEqual(result.base_date, '2030-01-02')

    def test_html_reuses_blogger_escape_rules(self):
        hostile = row('<b>제목</b> & "따옴표"', '기관 <i>', url='https://www.example.org/a?q="x"&z=<1>')
        draft = '<script>alert(1)</script>\n둘째 줄 [자료 ID: ' + hostile['source_id'] + ']'
        result = publication.build('제목', draft, [hostile], DAY)
        self.assertNotIn('<script>', result.html)
        self.assertNotIn('<b>', result.html)
        self.assertNotIn('<i>', result.html)
        self.assertIn('<p>&lt;script&gt;alert(1)&lt;/script&gt;</p><p>둘째 줄 [1]</p>', result.html)
        self.assertIn('rel="noopener noreferrer"', result.html)
        self.assertNotIn('href="https://www.example.org/a?q="x"', result.html)
        self.assertIn('<li>[1] <a href="', result.html)

    def test_source_without_usable_url_is_listed_as_text_only(self):
        plain = row('링크 없는 자료', url='')
        local = row('로컬 자료', url='')
        result = publication.build('제목', self.draft(plain['source_id'], local['source_id']), [plain, local], DAY)
        self.assertNotIn('<a ', result.html)
        self.assertIn('<li>[1] 링크 없는 자료 · 가상 기관</li>', result.html)
        self.assertIn('[1] 링크 없는 자료 · 가상 기관\n[2] 로컬 자료 · 가상 기관', result.text)

    def test_unknown_id_and_empty_draft_are_rejected(self):
        with self.assertRaises(publication.PublicationError):
            publication.build('제목', self.draft(str(uuid4())), self.rows, DAY)
        with self.assertRaises(publication.PublicationError):
            publication.build('제목', '   ', self.rows, DAY)

    def test_every_spelling_of_a_citation_is_numbered_and_never_shown(self):
        a = self.a['source_id']
        usual = publication.build('제목', f'사실입니다. [자료 ID: {a}]', self.rows, DAY)
        for draft in (f'사실입니다. [자료 ID:{a}]', f'사실입니다. [자료ID : {a} ]', f'사실입니다. [자료 ID:\n{a}]',
                      f'사실입니다. [자료 id: {a}]', f'사실입니다.\n[자료 ID: {a}]', f'사실입니다.\n\n- [자료 ID: {a}]',
                      f'사실입니다. ([자료 ID: {a}])', f'사실입니다([자료 ID: {a}]).'):
            with self.subTest(draft=draft):
                self.assertEqual(publication.build('제목', draft, self.rows, DAY), usual)

    def test_a_bracketed_list_of_citations_stays_with_its_own_sentence(self):
        a, b = self.a['source_id'], self.b['source_id']
        for marks in (f'[자료 ID: {a}][자료 ID: {b}]', f'([자료 ID: {a}], [자료 ID: {b}])', f'[자료 ID: {a}], [자료 ID: {b}]'):
            with self.subTest(marks=marks):
                result = publication.build('제목', f'하나입니다. 둘입니다. {marks} 셋입니다. 넷입니다.', self.rows, DAY)
                self.assertTrue(result.html.startswith('<p>하나입니다. 둘입니다. [1][2]</p><p>셋입니다. 넷입니다.</p>'))

    def test_a_citation_in_or_under_a_heading_stays_with_the_heading(self):
        a, b = self.a['source_id'], self.b['source_id']
        for draft in (f'## 도입 배경 [자료 ID: {a}]\n기관에서는 시범 운영했습니다. [자료 ID: {b}]',
                      f'## 도입 배경\n[자료 ID: {a}]\n기관에서는 시범 운영했습니다. [자료 ID: {b}]',
                      f'## 도입 배경 [자료 ID: {a}] 기관에서는 시범 운영했습니다. [자료 ID: {b}]'):
            with self.subTest(draft=draft):
                result = publication.build('제목', draft, self.rows, DAY)
                self.assertTrue(result.html.startswith('<h2>도입 배경 [1]</h2><p>기관에서는 시범 운영했습니다. [2]</p>'))
                self.assertEqual(result.sources, ((1, a), (2, b)))

    def test_a_heading_right_after_a_citation_is_still_a_heading(self):
        result = publication.build('제목', self.draft(self.a['source_id']) + '## 다음 사례\n이어지는 문장입니다.', self.rows, DAY)
        self.assertIn('<h2>다음 사례</h2>', result.html)
        self.assertNotIn('##', result.html)

    def test_a_citation_that_cannot_be_placed_or_read_is_refused(self):
        a = self.a['source_id']
        for draft, reason in ((f'[자료 ID: {a}]\n사실입니다. [자료 ID: {a}]', '문장 없이 인용 표기만'),
                              (f'사실입니다.\n[자료 ID: {uuid4()}]', '등록 자료에 없는 자료 ID'),
                              (f'사실입니다. (자료 ID: {a})', '읽을 수 없는 인용 표기'),
                              (f'사실입니다. [자료 ID {a}]', '읽을 수 없는 인용 표기'),
                              (f'사실입니다. ({a})', '읽을 수 없는 인용 표기'),
                              ('사실입니다. [자료 ID: ]', '읽을 수 없는 인용 표기')):
            with self.subTest(draft=draft), self.assertRaisesRegex(publication.PublicationError, reason):
                publication.build('제목', draft, self.rows, DAY)

    def test_draft_without_citations_has_no_source_list(self):
        result = publication.build('제목', '인용 없는 본문', self.rows, DAY)
        self.assertEqual(result.sources, ())
        self.assertNotIn('출처', result.text)
        self.assertNotIn('<ul>', result.html)

    def test_inputs_are_never_modified(self):
        rows = deepcopy(self.rows)
        draft = self.draft(self.a['source_id'])
        publication.build('제목', draft, rows, DAY)
        self.assertEqual(rows, self.rows)
        self.assertIn('[자료 ID: ', draft)


class SimplifyAppBase(unittest.TestCase):
    free = True

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = self.root / 'AIBlogAutomation' / 'gemini-free-v1' / 'usage.sqlite3'
        usage.initialize(path)
        env = dict(AIBLOG_AI_MODE='free', GEMINI_API_KEY=KEY,
                   GEMINI_FREE_KEY_SHA256=sha256(KEY.encode()).hexdigest(),
                   GEMINI_FREE_CONFIRMED_AT=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
                   GEMINI_FREE_LIMITS=json.dumps(usage.APP_LIMITS))
        if self.free:
            env['GEMINI_FREE_ENABLE'] = '1'
        self.enterContext(patch.dict(os.environ, env))
        if not self.free:
            os.environ.pop('GEMINI_FREE_ENABLE', None)
        self.enterContext(patch('gemini_operating.ledger_path', return_value=path))
        self.changed = set()
        self.enterContext(patch('gemini_operating.check_web_provenance',
                                side_effect=lambda r, **kw: {'status': 'changed' if r['url'] in self.changed else 'unchanged'}))

    def start(self, rows, **inputs):
        app = prepared_app(app_source(self.root), topic='가상 주제', **inputs)
        app.session_state['manual_sources'] = rows
        return app.run()

    @staticmethod
    def button(app, label):
        return next((b for b in app.button if b.label == label), None)


class GeminiDefaultsTests(SimplifyAppBase):
    def setUp(self):
        super().setUp()
        self.source = row('가상 공개 안내')
        self.draft = '가상 정책을 안내합니다. [자료 ID: ' + self.source['source_id'] + ']'

    def test_free_run_defaults_to_gemini_with_eligible_sources_and_auto_prepared_preview(self):
        with patch('gemini_operating.post_gemini') as post:
            app = self.start([self.source])
            state = app.session_state
            self.assertEqual(state['generation_mode'], gemini.GENERATION_MODE)
            self.assertEqual(state['ai_generation_source_ids'], [self.source['source_id']])
            self.assertIsNotNone(state['ai_generation_prepared'])
            self.assertFalse(app.exception)
            self.assertIsNone(self.button(app, 'AI 원고 생성 요청 준비'))
            self.assertIsNone(self.button(app, 'AI 원고 생성 요청 다시 준비'))
            self.assertFalse(self.button(app, '동의하고 원고 생성').disabled)
            self.assertTrue(any('실제 AI 원고 생성 요청' in e.label for e in app.expander))
            app.run()
            post.assert_not_called()

    def test_consent_and_a_single_click_are_still_required_and_nothing_resends_automatically(self):
        with patch('gemini_operating.post_gemini', return_value=response(
                dict(draft=self.draft, source_ids=[self.source['source_id']]))) as post:
            app = self.start([self.source])
            post.assert_not_called()
            self.button(app, '동의하고 원고 생성').click().run()
            post.assert_called_once()
            self.assertEqual(app.session_state['draft'], self.draft)
            for _ in range(3):
                app.run()
            post.assert_called_once()
            # 완료 후에는 자동으로 새 요청을 준비하지 않는다(재생성은 사용자가 다시 준비).
            self.assertIsNone(app.session_state.get('ai_generation_prepared'))
            self.assertIsNotNone(self.button(app, 'AI 원고 생성 요청 다시 준비'))
            self.assertTrue(self.button(app, '동의하고 원고 생성').disabled)

    def test_user_can_deselect_and_it_is_not_selected_again(self):
        app = self.start([self.source])
        app.multiselect(key='ai_generation_source_ids').set_value([]).run()
        self.assertEqual(app.session_state['ai_generation_source_ids'], [])
        self.assertIsNone(app.session_state.get('ai_generation_prepared'))
        for _ in range(2):
            app.run()
        self.assertEqual(app.session_state['ai_generation_source_ids'], [])
        self.assertIsNone(app.session_state.get('ai_generation_prepared'))
        self.assertTrue(self.button(app, '동의하고 원고 생성').disabled)

    def test_at_most_eight_and_only_eligible_sources_are_selected(self):
        rows = [row(f'공개 자료 {n}', url=f'https://www.example.org/{n}') for n in range(10)]
        http_row = row('http 자료', url='http://www.example.org/plain')
        changed_row = row('원문 변경 자료', url='https://www.example.org/changed')
        sensitive_row = row('민감 자료', text='이 자료에는 주민번호 900101-1234567 가 있습니다. ' + DRAFT)
        self.changed.add(changed_row['url'])
        app = self.start([http_row, changed_row, sensitive_row, *rows])
        selected = app.session_state['ai_generation_source_ids']
        self.assertEqual(selected, [r['source_id'] for r in rows[:8]])
        self.assertFalse({http_row['source_id'], changed_row['source_id'], sensitive_row['source_id']} & set(selected))

    def test_changing_the_selection_invalidates_the_old_request_and_prepares_a_new_one(self):
        second = row('둘째 공개 안내', url='https://www.example.org/second')
        app = self.start([self.source, second])
        first = app.session_state['ai_generation_prepared']
        self.assertEqual(len(app.session_state['ai_generation_source_ids']), 2)
        app.multiselect(key='ai_generation_source_ids').set_value([self.source['source_id']]).run()
        now = app.session_state['ai_generation_prepared']
        self.assertIsNotNone(now)
        self.assertNotEqual(now[0], first[0])
        self.assertFalse(any((c.key or '').startswith('ai_generation_consent_') and c.value for c in app.checkbox))

    def test_reference_notes_block_the_preview_without_sending(self):
        with patch('gemini_operating.post_gemini') as post:
            app = self.start([self.source], references='참고 메모')
            self.assertIsNone(app.session_state.get('ai_generation_prepared'))
            self.assertTrue(any('참고 메모' in e.value for e in app.error))
            self.assertIsNotNone(self.button(app, 'AI 원고 생성 요청 다시 준비'))
            post.assert_not_called()


class OfflineModeTests(SimplifyAppBase):
    free = False

    def test_offline_mode_keeps_mock_default_and_manual_prepare(self):
        source = row('가상 공개 안내')
        with patch('gemini_operating.post_gemini') as post:
            app = self.start([source])
            self.assertEqual(app.session_state['generation_mode'], 'Mock (기본)')
            self.assertEqual(app.session_state.get('ai_generation_source_ids', []), [])
            self.assertIsNone(app.session_state.get('ai_generation_prepared'))
            self.assertIsNotNone(self.button(app, '예시 원고 생성'))
            app.selectbox(key='generation_mode').select(gemini.GENERATION_MODE).run()
            self.assertEqual(app.session_state.get('ai_generation_source_ids', []), [])
            self.assertIsNone(app.session_state.get('ai_generation_prepared'))
            self.assertIsNotNone(self.button(app, 'AI 원고 생성 요청 준비'))
            post.assert_not_called()


class PublicationUITests(SimplifyAppBase):
    free = False

    def setUp(self):
        super().setUp()
        self.source = row('가상 공개 안내', '가상 기관')
        self.draft = '정책을 안내합니다. [자료 ID: ' + self.source['source_id'] + ']'

    def start_final(self, status):
        probe = ("import types\nPROBE_FINAL = (types.SimpleNamespace(revision='rev1'), None, None, None, "
                 + repr(status) + ", [])\n")
        source = app_source(self.root)
        call = '    render_publication_copy(final)\n'
        self.assertEqual(source.count(call), 1)
        app = prepared_app(probe + source.replace(call, '    render_publication_copy(PROBE_FINAL)\n'),
                           topic='가상 주제', draft=self.draft, draft_title='게시 제목')
        app.session_state['manual_sources'] = [self.source]
        return app.run()

    def test_button_is_disabled_until_final_review_is_approved(self):
        for status in ('hold', 'rejected'):
            with self.subTest(status=status):
                app = self.start_final(status)
                self.assertTrue(self.button(app, '게시용 원고 만들기').disabled)
                self.assertFalse(app.exception)
        app = self.start_final('approved')
        self.assertFalse(self.button(app, '게시용 원고 만들기').disabled)

    def test_real_page_without_final_approval_keeps_button_disabled(self):
        app = prepared_app(app_source(self.root), topic='가상 주제', draft=self.draft)
        self.assertTrue(self.button(app, '게시용 원고 만들기').disabled)

    def test_makes_preview_with_copy_blocks_and_never_changes_the_work(self):
        app = self.start_final('approved')
        before = {key: deepcopy(app.session_state[key]) for key in
                  ('draft', 'draft_title', 'manual_sources', 'approval', 'approved_version')}
        with patch('publication.today', return_value=DAY):
            self.button(app, '게시용 원고 만들기').click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        codes = [c.value for c in app.code]
        text = next(c for c in codes if '작성 기준일: 2026년 12월 5일' in c and '<p>' not in c)
        html = next(c for c in codes if c.startswith('<p>'))
        self.assertIn('정책을 안내합니다. [1]', text)
        self.assertIn('[1] 가상 공개 안내 · 가상 기관 · https://www.example.org/a', text)
        self.assertIn('<li>[1] <a href="https://www.example.org/a"', html)
        self.assertNotIn('자료 ID', text + html)
        self.assertEqual({key: app.session_state[key] for key in before}, before)

    def test_copy_is_hidden_after_the_draft_changes(self):
        app = self.start_final('approved')
        self.button(app, '게시용 원고 만들기').click().run()
        self.assertTrue(any(c.value.startswith('<p>') for c in app.code))
        app.session_state['draft'] = self.draft + ' 추가 문장입니다.'
        app.run()
        self.assertFalse(any(c.value.startswith('<p>') for c in app.code))

    def test_unknown_source_id_shows_an_error_and_no_copy(self):
        app = self.start_final('approved')
        app.session_state['draft'] = '본문 [자료 ID: ' + str(uuid4()) + ']'
        app.run()
        self.button(app, '게시용 원고 만들기').click().run()
        self.assertTrue(any('등록 자료에 없는 자료 ID' in e.value for e in app.error))
        self.assertFalse(any(c.value.startswith('<p>') for c in app.code))


if __name__ == '__main__':
    unittest.main()
