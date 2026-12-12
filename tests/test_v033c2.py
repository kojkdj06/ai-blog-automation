"""Offline UI presentation regressions; all saved work lives in a temporary root."""
import ast
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest
from app_test_support import app_source, choose_mock_search
from search_types import SearchResult


class UserInterfaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = Path('app.py').read_text(encoding='utf-8')
        self.app = AppTest.from_string(app_source(self.root)).run()
        self.assertFalse(self.app.exception)

    def click(self, label):
        next(b for b in self.app.button if b.label == label).click().run()
        self.assertFalse(self.app.exception)

    def search(self):
        self.app.text_input(key='topic').set_value('연습 주제').run()
        choose_mock_search(self.app)
        self.click('Mock 검색 실행')

    def test_five_sections_and_save_controls_in_first_section(self):
        self.assertEqual([h.value for h in self.app.header], [
            '1. 작업 입력 및 저장·불러오기', '2. 자료 검색 및 원문 수집',
            '3. 원고 작성 및 편집', '4. 근거 확인 및 원고 검토',
            '7. Blogger 비공개 초안 임시저장'])
        sections = [c for c in self.app.main.children.values() if c.type == 'flex_container']
        # Streamlit containers contain all save controls before the search section.
        first = next(c for c in sections if any(
            h.value.startswith('1.') for h in c.get('header')))
        self.assertEqual([b.label for b in first.get('button')],
                         ['새 작업 저장', '기존 작업 변경사항 저장'])
        self.assertTrue(any('현재 선택한 저장 파일: 없음' == c.value for c in self.app.caption))

    def test_overview_shows_initial_and_current_draft_without_granting_approval(self):
        self.assertIn('**등록 자료** 0건 · **원고** 미작성', [m.value for m in self.app.markdown])
        self.assertIn('**품질 평가** 미시작 · **최종 사람 검수** 보류 · **Blogger 비공개 초안** 전송 대기',
                      [m.value for m in self.app.markdown])
        self.assertIn('다음 권장 행동 · 1단계에서 블로그 주제를 입력하세요.', [c.value for c in self.app.caption])
        self.app.text_input(key='topic').set_value('가상 주제').run()
        self.assertIn('다음 권장 행동 · 2단계에서 참고할 원문을 등록하세요.', [c.value for c in self.app.caption])
        self.app.text_area(key='draft').set_value('가상 공고문입니다.').run()
        self.assertIn('**등록 자료** 0건 · **원고** 작성됨', [m.value for m in self.app.markdown])
        self.assertFalse(self.app.session_state['approval'])
        self.assertFalse(self.app.session_state['publication_ready'])

    def test_mock_cards_show_source_summary_status_and_warning(self):
        self.search()
        self.assertTrue(any('출처: 가상 공식기관' == c.value for c in self.app.caption))
        self.assertTrue(any(m.value.startswith('검색 요약:') for m in self.app.markdown))
        self.assertTrue(any('원문 수집: 미시도' == m.value for m in self.app.markdown))
        self.assertGreater(len([w for w in self.app.warning
                                if '연습용 자료 — 실제 원문 아님' in w.value]), 1)

    def test_revalidation_warning_prefix_preserves_claim_and_status(self):
        self.search()
        cases = [
            ('온라인 신청 및 증빙서류 조건은 공식 신청 안내를 확인해야 합니다.', 'documents', 'review_needed', '보완 필요'),
            ('(보완필요) 온라인 신청 및 증빙서류 조건은 공식 신청 안내를 확인해야 합니다.', 'documents', 'review_needed', '보완 필요'),
            ('이 문장은 별도 검토 대상입니다.', 'uncovered', 'insufficient', '근거 부족'),
            ('2026년 기본 지원 금액은 월 60만 원입니다.', 'amount', 'verified', '규칙 일치'),
        ]
        for draft, kind, status, caption in cases:
            with self.subTest(draft=draft):
                self.app.text_area(key='draft').set_value(draft).run()
                self.click('원고 재검증')
                result = next(r for r in self.app.session_state['verification']
                              if r['error_type'] == kind)
                self.assertEqual(result['claim'], draft)
                self.assertEqual(result['status'], status)
                expected = draft if status == 'verified' or draft.startswith('(보완필요)') else '(보완필요) ' + draft
                self.assertIn(expected, [m.value for m in self.app.markdown])
                self.assertFalse(any('(보완필요) (보완필요)' in m.value for m in self.app.markdown))
                self.assertIn('연습 규칙 결과: ' + caption, [c.value for c in self.app.caption])
                self.assertEqual(self.app.text_area(key='draft').value, draft)
                self.assertFalse(self.app.session_state['publication_ready'])

    def test_pending_revalidation_keeps_warning_without_duplicate_prefix(self):
        self.search()
        for prefix in ('', '(보완필요) '):
            with self.subTest(prefix=prefix):
                draft = prefix + '2026년 기본 지원 금액은 월 60만 원입니다.'
                self.app.text_area(key='draft').set_value(draft).run()
                self.click('원고 재검증')
                self.app.text_area(key='references').set_value('변경 자료 ' + prefix).run()
                self.assertTrue(any(w.value.startswith('재검증 필요:') for w in self.app.warning))
                self.assertIn('(보완필요) 2026년 기본 지원 금액은 월 60만 원입니다.',
                              [m.value for m in self.app.markdown])
                self.assertFalse(any('(보완필요) (보완필요)' in m.value for m in self.app.markdown))
                self.assertEqual(self.app.text_area(key='draft').value, draft)

    def test_all_json_calls_are_inside_collapsed_expanders(self):
        tree = ast.parse(self.source)
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and n.func.attr == 'json']
        self.assertTrue(calls)
        for call in calls:
            node = parents[call]
            found = False
            while node in parents:
                if isinstance(node, ast.With):
                    for item in node.items:
                        ctx = item.context_expr
                        if (isinstance(ctx, ast.Call) and isinstance(ctx.func, ast.Attribute)
                                and ctx.func.attr == 'expander'):
                            self.assertTrue(any(k.arg == 'expanded' and isinstance(k.value, ast.Constant)
                                                and k.value.value is False for k in ctx.keywords))
                            found = True
                node = parents[node]
            self.assertTrue(found, 'JSON must stay in a collapsed developer expander')

    def test_mock_collection_and_approval_do_not_enable_publication(self):
        self.search()
        next(b for b in self.app.button if b.label == 'Mock 원문 수집').click().run()
        self.assertFalse(self.app.exception)
        self.assertTrue(any('연습용 자료만 확보' in c.value for c in self.app.caption))
        self.click('예시 원고 생성')
        self.click('원고 재검증')
        self.app.checkbox(key='approval').check().run()
        self.assertTrue(any('사용자 승인 (현재 원고 버전): 승인됨' == m.value
                            for m in self.app.markdown))
        self.assertIn('게시 가능 여부: 불가 — 근거 재검토가 필요합니다.', [i.value for i in self.app.info])
        self.assertFalse(self.app.session_state['publication_ready'])
        self.assertTrue(self.app.session_state['evidence_review_required'])

    def test_real_summary_card_never_becomes_verified(self):
        next(w for w in self.app.selectbox if w.label == '검색 공급자').select('tavily').run()
        provider = Mock()
        provider.search.return_value = [SearchResult('real', '실제 검색 제목', 'tavily',
            url='https://example.org/article', metadata={'summary': '검색 요약만 있음'})]
        with patch('research.get_search_provider', return_value=provider):
            self.click('Tavily 검색 1회 승인')
            self.click('Tavily 검색 실행')
        self.assertTrue(any(m.value == '검색 요약: 검색 요약만 있음' for m in self.app.markdown))
        self.assertTrue(any(c.value == '출처: https://example.org/article' for c in self.app.caption))
        self.click('실제 수집 비활성 사유 기록')
        self.assertTrue(any('수집 안내:' in i.value for i in self.app.info))
        self.assertFalse(self.app.session_state['publication_ready'])
        self.assertEqual(self.app.session_state['sources'], [])

    def test_new_save_and_existing_save_keep_schema_and_selection(self):
        self.search()
        self.click('예시 원고 생성')
        self.click('새 작업 저장')
        filename = self.app.selectbox(key='selected_file').value
        self.assertTrue(any(c.value == '현재 선택한 저장 파일: ' + filename for c in self.app.caption))
        target = self.root / 'data' / filename
        before = json.loads(target.read_text(encoding='utf-8'))
        self.app.text_area(key='draft').set_value('변경 원고').run()
        self.click('기존 작업 변경사항 저장')
        after = json.loads(target.read_text(encoding='utf-8'))
        self.assertEqual(after['work_id'], before['work_id'])
        self.assertEqual(after['v0.2']['schema_version'], before['v0.2']['schema_version'])
        self.assertEqual(after['원고'], '변경 원고')
        self.click('불러오기')
        self.assertEqual(self.app.text_area(key='draft').value, '변경 원고')


if __name__ == '__main__':
    unittest.main()
