import copy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from app_test_support import app_source, prepared_app
import evidence_candidates
from evidence_candidates import CURRENT_METHOD, build_candidates, validate_book, select_candidate, context_revision
from manual_sources import make_source, revision
from storage import validate_work


DRAFT = '청년 취업 지원금은 월 60만원입니다.\n해양 생태계를 연구합니다.'
ORIGINAL = '청년 취업 지원금은 월 60만원입니다. 신청 기간은 11월입니다.'


class CandidateContractTests(unittest.TestCase):
    def setUp(self):
        self.sources = [make_source('지원 안내', '제공 기관', text=ORIGINAL)]
        self.book = build_candidates(DRAFT, self.sources)

    def test_split_offsets_and_duplicate_sentence_identity(self):
        text = '  같은 문장입니다. 같은 문장입니다.\n마지막 문장'
        rows = build_candidates(text, [])['sentences']
        self.assertEqual(len(rows), 3)
        self.assertEqual(len({r['sentence_id'] for r in rows}), 3)
        for row in rows:
            self.assertEqual(text[row['start']:row['end']], row['text'])

    def test_exact_and_keywords_and_no_candidate(self):
        rows = self.book['sentences']
        self.assertEqual(rows[0]['candidates'][0]['match_kind'], 'substring')
        self.assertEqual(rows[1]['candidates'], [])
        keyword = build_candidates('청년 지원금은 조건에 따라 다릅니다.', self.sources)
        self.assertEqual(keyword['sentences'][0]['candidates'][0]['match_kind'], 'keywords')

    def test_candidate_provenance_and_excerpt_offsets(self):
        candidate = self.book['sentences'][0]['candidates'][0]
        source = self.sources[0]
        self.assertEqual(candidate['source_id'], source['source_id'])
        self.assertEqual(candidate['source_sha256'], source['sha256'])
        self.assertEqual(candidate['title'], source['title'])
        self.assertEqual(candidate['publisher'], source['publisher'])
        self.assertEqual(candidate['excerpt'], source['text'][candidate['start']:candidate['end']])
        self.assertNotIn('verified', candidate)

    def test_long_excerpt_is_bounded_original_substring(self):
        source = make_source('긴 자료', '기관', text=('지원금 ' * 500))
        book = build_candidates('지원금 안내입니다.', [source])
        self.assertLessEqual(len(book['sentences'][0]['candidates']), 5)
        for c in book['sentences'][0]['candidates']:
            self.assertLessEqual(len(c['excerpt']), 400)
            self.assertEqual(source['text'][c['start']:c['end']], c['excerpt'])

    def test_selection_and_deselection_without_mutating_input(self):
        sentence = self.book['sentences'][0]
        chosen = select_candidate(self.book, sentence['sentence_id'], sentence['candidates'][0]['candidate_id'])
        self.assertEqual(self.book['selections'], {})
        validate_book(chosen, DRAFT, self.sources)
        cleared = select_candidate(chosen, sentence['sentence_id'], '')
        self.assertEqual(cleared['selections'], {})
        for sid, cid in [('wrong', ''), (sentence['sentence_id'], 'wrong'),
                         (self.book['sentences'][1]['sentence_id'], sentence['candidates'][0]['candidate_id'])]:
            with self.assertRaises(ValueError):
                select_candidate(self.book, sid, cid)

    def test_stale_draft_title_source_edit_and_deletion_rejected(self):
        for draft, sources, title in [(DRAFT + '변경', self.sources, ''),
                                       (DRAFT, self.sources, '새 제목'), (DRAFT, [], ''),
                                       (DRAFT, [make_source('새 제목', '기관', text=ORIGINAL)], '')]:
            with self.subTest(title=title, draft=draft), self.assertRaises(ValueError):
                validate_book(self.book, draft, sources, title)

    def test_tampered_excerpt_identity_and_selection_rejected(self):
        for field, value in [('excerpt', 'invented'), ('source_id', 'mock'),
                             ('source_sha256', '0' * 64), ('start', False), ('publisher', 'fake')]:
            bad = copy.deepcopy(self.book)
            bad['sentences'][0]['candidates'][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_book(bad, DRAFT, self.sources)
        bad = copy.deepcopy(self.book)
        bad['selections'] = {'wrong': 'wrong'}
        with self.assertRaises(ValueError):
            validate_book(bad, DRAFT, self.sources)

    def test_repeated_validation_rebuilds_once_and_never_trusts_the_given_book(self):
        evidence_candidates._expected_book.cache_clear()
        sentence = self.book['sentences'][0]
        chosen = select_candidate(self.book, sentence['sentence_id'], sentence['candidates'][0]['candidate_id'])
        with patch.object(evidence_candidates, 'build_candidates', wraps=build_candidates) as build:
            for book in (self.book, chosen, self.book):
                self.assertIs(validate_book(book, DRAFT, self.sources), book)
            bad = copy.deepcopy(self.book)
            bad['sentences'][0]['candidates'][0]['excerpt'] = 'invented'
            for book in (bad, dict(self.book, version=True), dict(self.book, selections={'wrong': 'wrong'}),
                         dict(chosen, selections={sentence['sentence_id']: 'wrong'})):
                with self.assertRaises(ValueError):
                    validate_book(book, DRAFT, self.sources)
            self.assertEqual(build.call_count, 1)
            changed = [dict(self.sources[0], publisher='다른 기관')]
            for draft, sources, title in ((DRAFT + ' ', self.sources, ''), (DRAFT, changed, ''), (DRAFT, self.sources, '제목')):
                with self.assertRaises(ValueError):
                    validate_book(self.book, draft, sources, title)
            self.assertEqual(build.call_count, 4)

    def test_wrong_input_types_are_refused_like_any_other_mismatch(self):
        broken = [dict(self.sources[0], text=b'bytes')]
        for book, draft, sources, title in ((dict(self.book, method=['lexical_v3']), DRAFT, self.sources, ''),
                                            (self.book, None, self.sources, ''), (self.book, DRAFT, self.sources, ['제목']),
                                            (self.book, DRAFT, broken, ''), (self.book, DRAFT, None, '')):
            with self.assertRaises(ValueError):
                validate_book(book, draft, sources, title)

    def test_legacy_and_additive_json(self):
        data = {'블로그 주제': 'topic', '참고자료': '', '저장한 날짜와 시간': 'old'}
        validate_work(data)
        data['원고'] = DRAFT
        data['v0.2'] = {'manual_sources': self.sources, 'evidence_candidates': self.book}
        validate_work(data)
        data['원고'] = '다른 원고'
        with self.assertRaises(ValueError):
            validate_work(data)

    def test_mock_sources_never_enter_manual_contract(self):
        from research import search_for_app
        with self.assertRaises(ValueError):
            build_candidates(DRAFT, search_for_app('주제'))
        self.assertEqual(build_candidates(DRAFT, [])['sentences'][0]['candidates'], [])

    def test_empty_and_deterministic_context(self):
        self.assertEqual(build_candidates('', [])['sentences'], [])
        self.assertEqual(build_candidates(DRAFT, self.sources), self.book)
        self.assertEqual(self.book['context_revision'], context_revision(DRAFT, self.sources))


class CandidateAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        code = app_source(self.root)
        self.code = code
        self.app = prepared_app(code, manual_new_title='푸른꿈사업', manual_new_publisher='제공 기관', manual_new_text=ORIGINAL, draft_title='푸른꿈사업', draft=DRAFT)
        self.click('자료 등록')

    def click(self, label):
        next(b for b in self.app.button if b.label == label).click().run()
        self.assertFalse(self.app.exception)

    def find_select(self):
        self.click('근거 후보 탐색')
        book = self.app.session_state['evidence_candidates']
        candidate = book['sentences'][0]['candidates'][0]
        next(w for w in self.app.selectbox if w.label == '근거 후보 선택 (사실 검증 아님)').select(
            candidate['candidate_id']).run()
        self.assertFalse(self.app.exception)
        return copy.deepcopy(self.app.session_state['evidence_candidates'])

    def save(self):
        self.click('새 작업 저장')
        return self.root / 'data' / self.app.selectbox(key='selected_file').value

    def assert_cleared(self):
        self.assertIsNone(self.app.session_state['evidence_candidates'])
        self.assertFalse(any(w.label == '근거 후보 선택 (사실 검증 아님)' for w in self.app.selectbox))

    def test_display_candidates_no_match_and_no_publication(self):
        selected = self.find_select()
        self.assertTrue(selected['selections'])
        self.assertTrue(any(i.value == '근거 후보 없음' for i in self.app.info))
        self.assertTrue(any(t.value == '출처: 제공 기관' for t in self.app.text))
        comparisons = [[item.value for item in column.get('markdown')]
                       for column in self.app.get('column')]
        self.assertTrue(any('**등록 원문 발췌**' in column
                            and any('**60만원**' in value for value in column)
                            for column in comparisons))
        self.assertFalse(self.app.session_state['publication_ready'])
        self.assertTrue(self.app.session_state['evidence_review_required'])

    def test_save_fresh_session_reload_selection_and_approval(self):
        selected = self.find_select()
        self.click('원고 재검증')
        self.app.checkbox(key='approval').check().run()
        target = self.save()
        self.assertEqual(json.loads(target.read_text(encoding='utf-8'))['v0.2']['evidence_candidates'], selected)
        self.app = AppTest.from_string(self.code).run()
        self.click('불러오기')
        self.assertEqual(self.app.session_state['evidence_candidates'], selected)
        self.assertTrue(self.app.session_state['approval'])
        choice = next(w for w in self.app.selectbox if w.label == '근거 후보 선택 (사실 검증 아님)')
        self.assertEqual(choice.value, next(iter(selected['selections'].values())))
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_draft_change_clears_before_save_and_return_does_not_restore(self):
        self.find_select()
        self.save()
        self.app.text_area(key='draft').set_value(DRAFT + '변경').run()
        self.assert_cleared()
        self.click('기존 작업 변경사항 저장')
        self.click('불러오기')
        self.assert_cleared()
        self.app.text_area(key='draft').set_value(DRAFT).run()
        self.click('근거 후보 탐색')
        self.assertEqual(self.app.session_state['evidence_candidates']['selections'], {})

    def test_title_change_clears(self):
        self.find_select()
        self.app.text_input(key='draft_title').set_value('새 제목').run()
        self.assert_cleared()

    def test_source_edit_clears(self):
        self.find_select()
        row = self.app.session_state['manual_sources'][0]
        prefix = 'manual_edit_' + row['source_id'] + '_' + revision([row]) + '_'
        self.app.text_area(key=prefix + 'text').set_value(ORIGINAL + '수정')
        self.click('자료 수정 반영')
        self.assert_cleared()

    def test_source_delete_clears(self):
        self.find_select()
        self.click('자료 삭제')
        self.assert_cleared()
        self.click('근거 후보 탐색')
        self.assertTrue(all(not s['candidates'] for s in self.app.session_state['evidence_candidates']['sentences']))

    def test_deselection_revokes_approval_and_research_discards_choices(self):
        self.find_select()
        self.click('원고 재검증')
        self.app.checkbox(key='approval').check().run()
        next(w for w in self.app.selectbox if w.label == '근거 후보 선택 (사실 검증 아님)').select('').run()
        self.assertFalse(self.app.session_state['approval'])
        self.assertIsNone(self.app.session_state['checked'])
        self.assertEqual(self.app.session_state['evidence_candidates']['selections'], {})
        self.find_select()
        self.click('근거 후보 탐색')
        self.assertEqual(self.app.session_state['evidence_candidates']['selections'], {})

    def test_legacy_load_clears_previous_candidates(self):
        self.find_select()
        target = self.root / 'data' / 'legacy.json'
        target.parent.mkdir(exist_ok=True)
        target.write_text(json.dumps({'블로그 주제': 'old', '참고자료': '', '저장한 날짜와 시간': 'old'}), encoding='utf-8')
        before = target.read_bytes()
        self.app.run()
        self.app.selectbox(key='selected_file').select('legacy.json').run()
        self.click('불러오기')
        self.assert_cleared()
        self.assertEqual(target.read_bytes(), before)



class SavedWorkStillOpensTests(unittest.TestCase):
    """작업 파일을 열 때 근거 후보를 다시 계산해 저장된 것과 한 글자라도 다르면 열지 않는다.

    아래 값이 달라졌으면 근거 후보 규칙(case_evidence 등)이 바뀌어 사용자가 전에 저장한 파일이 열리지 않는다는 뜻이다.
    값을 고치기 전에 규칙을 되돌리거나, CURRENT_METHOD에 새 이름을 붙이고 이전 방식도 열리게 한다."""

    EXPECTED = '3b5799d7841426ae3ff0fbdab5a47b4682cb781e0f1585b1640e77200ab3a79a'

    def test_the_rules_of_the_current_method_have_not_changed(self):
        fixture = json.loads((Path(__file__).parent / 'fixtures' / 'repro_case_post.json').read_text(encoding='utf-8'))
        cases = [(fixture['draft_body'], fixture['sources'], fixture['draft_title'])]
        for excerpt, claim in (('문서 작성 시간이 크게 줄었다고 밝혔다.', '문서 작성 시간이 크게 달라졌다고 오늘 밝혔습니다'),
                               ('상담 건수가 1,200건으로 늘었다고 오늘 밝혔다.', '상담 건수가 1,200건으로 줄었다고 밝혔습니다'),
                               ('신청 대상은 청년이며 신청 기간은 3월 5일까지다.', '청년은 3월 5일까지 신청할 수 있습니다')):
            source = make_source('가상 사례 자료', '가상 기관', url='https://www.example.org/1', published_at='2026-12-01',
                                 text='가상 기관은 공무원이 만든 상담 도구 덕분에 ' + excerpt)
            source.update(source_id='sample', registered_at='2026-12-01T00:00:00+09:00', updated_at='2026-12-01T00:00:00+09:00')
            cases.append((f'가상 기관은 공무원이 만든 상담 도구 덕분에 {claim} [자료 ID: sample].', [source], '가상 제목'))
        books = [build_candidates(*case, method=CURRENT_METHOD) for case in cases]
        text = json.dumps([CURRENT_METHOD, books], ensure_ascii=False, sort_keys=True)
        self.assertEqual(sha256(text.encode('utf-8')).hexdigest(), self.EXPECTED)


if __name__ == '__main__':
    unittest.main()
