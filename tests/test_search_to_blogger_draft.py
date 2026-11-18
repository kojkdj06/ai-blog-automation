"""Exercise the search-to-draft handoffs in one offline Streamlit session."""
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
from blogger_oauth import BloggerConnection
from search_types import SearchResult
from source_provenance import lookup_provenance
from test_blogger_draft import response as blogger_response
from test_blogger_oauth import CONFIG, FakeBlogs, FakeCredentials, FakeFlow
from test_openai_writer import ENV, response as openai_response
from test_web_import import FakeFetcher, URL


class SearchToBloggerDraftTests(unittest.TestCase):
    def test_registered_web_source_reaches_review_and_private_draft(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name) / 'project'
        root.mkdir()
        config = root.parent / 'desktop.json'
        config.write_text(json.dumps(CONFIG), encoding='utf-8')

        topic = '가상 청년월세 지원사업'
        draft = f'{topic} 지원금은 월 20만원입니다.'
        summary_only = '검색요약_전용_문구'
        raw_html = f'<html><title>{topic} 공고</title><body><p>{draft}</p></body></html>'.encode()
        search_result = SearchResult('tavily-fixture', '검색 결과 제목', 'tavily', url=URL,
                                     metadata={'summary': summary_only})
        tavily = Mock()
        tavily.search.return_value = [search_result]
        fetcher = FakeFetcher(root / 'data/private/documents', raw=raw_html)
        oauth = BloggerConnection(flow_factory=lambda _: FakeFlow(FakeCredentials()),
                                   blogs_transport=FakeBlogs())
        # Use the real Blogger client and HTTP request builder. Only the opener is fake.
        opener = MagicMock()
        stream = opener.open.return_value.__enter__.return_value
        stream.status, stream.read.return_value = 201, blogger_response().body

        with (
            patch('web_import.get_document_fetcher', return_value=fetcher) as fetch_factory,
            patch.dict(os.environ, ENV),
            patch('openai_writer._post', return_value=openai_response(draft)) as ai_post,
            patch('blogger_ui.BloggerConnection', return_value=oauth),
            patch('blogger_transport.request.build_opener', return_value=opener),
        ):
            self.app = AppTest.from_string(app_source(root)).run()
            self.app.text_input(key='topic').set_value(topic).run()
            self.click('Mock 검색 실행')
            self.assertTrue(self.app.session_state['sources'])
            self.widget('selectbox', '검색 공급자', by_label=True).select('tavily').run()
            with patch('research.get_search_provider', return_value=tavily):
                self.click('Tavily 검색 실행')
            tavily.search.assert_called_once()
            self.assertEqual(self.app.session_state['sources'], [])
            self.click('원문 수집 URL로 선택')
            self.assertEqual(self.app.text_input(key='web_url').value, URL)
            fetch_factory.assert_not_called()

            self.app.checkbox(key='web_enabled').check().run()
            self.click('HTML 원문 수집')
            fetch_factory.assert_called_once()
            self.assertFalse(self.app.session_state.get('manual_sources', []))
            preview = self.app.session_state['web_preview']
            self.assertEqual(self.app.text_area(key='web_text').value, draft)
            self.app.text_input(key='web_publisher').set_value('가상 발행기관').run()
            self.click('확인한 웹 본문 등록')
            self.assertFalse(self.app.session_state.get('manual_sources', []))
            self.app.checkbox(key='web_confirm').check().run()
            self.click('확인한 웹 본문 등록')
            row, = self.app.session_state['manual_sources']
            source_id, final_url, text_hash = (row[key] for key in ('source_id', 'url', 'sha256'))
            self.assertEqual(source_id, preview.source_id)
            self.assertEqual(final_url, URL + '/final')
            self.assertEqual(text_hash, sha256(row['text'].encode()).hexdigest())
            provenance = lookup_provenance(root, row)
            self.assertEqual(provenance['status'], 'unchanged')
            self.assertEqual(provenance['metadata']['raw_sha256'], sha256(raw_html).hexdigest())
            self.assertEqual(provenance['metadata']['registered_text_sha256'], text_hash)

            self.app.selectbox(key='generation_mode').select('OpenAI (실제 API)').run()
            self.app.multiselect(key='ai_generation_source_ids').select(source_id).run()
            self.app.checkbox(key='ai_generation_consent').check().run()
            self.click('실제 AI 원고 생성')
            ai_post.assert_called_once()
            request = json.loads(ai_post.call_args.args[0])
            user_input = request['input'][0]['content'][0]['text']
            excerpt, = json.loads(user_input)['evidence_excerpts']
            self.assertEqual((excerpt['source_id'], excerpt['source_sha256']), (source_id, text_hash))
            self.assertEqual(excerpt['excerpt'], row['text'][excerpt['start']:excerpt['end']])
            self.assertNotIn(summary_only, user_input)
            self.assertEqual(self.app.text_area(key='draft').value, draft)
            self.review_draft(row)

            self.app.text_input(key='blogger_config_path').set_value(str(config)).run()
            self.click('OAuth 설정 불러오기')
            self.widget('checkbox', 'blogger_connect_allow_').check().run()
            self.click('Google 계정 연결')
            self.widget('checkbox', 'blogger_list_allow_').check().run()
            self.click('Blogger 블로그 목록 조회')
            self.widget('selectbox', 'blogger_target_').select('12345').run()
            self.approve_blogger()

            revised = draft + '\n신청 전 세부 조건을 확인하세요.'
            self.app.text_area(key='draft').set_value(revised).run()
            self.assertFalse(self.app.exception)
            self.assertIsNone(self.app.session_state['checked'])
            self.assertIsNone(self.app.session_state['evidence_candidates'])
            self.assertFalse(self.app.checkbox(key='approval').value)
            self.assertEqual(self.app.session_state['approved_version'], '')
            self.assertFalse(self.widget('checkbox', 'blogger_human_').value)
            self.assertFalse(self.widget('checkbox', 'blogger_transfer_').value)
            self.assertTrue(self.app.button(key='blogger_send').disabled)
            opener.open.assert_not_called()

            self.review_draft(row)
            self.widget('multiselect', 'blogger_sources_').select(source_id).run()
            preview_json, = [code.value for code in self.app.code if final_url in code.value]
            preview_content = json.loads(preview_json)['content']
            self.assertIn(revised.replace('\n', '<br>'), preview_content)
            self.assertIn(f'href="{final_url}"', preview_content)
            self.approve_blogger()
            self.click('Blogger 비공개 초안 1건 임시저장')
            opener.open.assert_called_once()
            sent = opener.open.call_args.args[0]
            self.assertEqual(sent.get_method(), 'POST')
            self.assertEqual(sent.full_url, 'https://www.googleapis.com/blogger/v3/blogs/12345/posts?isDraft=true')
            self.assertEqual(sent.data, preview_json.encode())
            self.assertTrue(any('67890' in item.value and 'DRAFT' in item.value
                                for item in self.app.success))
            self.assertFalse(self.app.session_state['publication_ready'])

    def click(self, label):
        next(button for button in self.app.button if button.label == label).click().run()
        self.assertFalse(self.app.exception)

    def widget(self, kind, value, *, by_label=False):
        return next(item for item in getattr(self.app, kind)
                    if (item.label == value if by_label else (item.key or '').startswith(value)))

    def review_draft(self, row):
        self.click('근거 후보 탐색')
        book = self.app.session_state['evidence_candidates']
        sentence = book['sentences'][0]
        self.assertEqual(len(sentence['candidates']), 1)
        candidate, = sentence['candidates']
        self.assertEqual((candidate['source_id'], candidate['source_sha256']),
                         (row['source_id'], row['sha256']))
        self.assertEqual(candidate['excerpt'], row['text'][candidate['start']:candidate['end']])
        self.widget('selectbox', 'candidate_choice_').select(candidate['candidate_id']).run()
        self.assertEqual(self.app.session_state['evidence_candidates']['selections'],
                         {sentence['sentence_id']: candidate['candidate_id']})
        self.click('원고 재검증')
        self.app.checkbox(key='approval').check().run()
        self.assertTrue(self.app.session_state['approval'])
        self.assertTrue(self.app.session_state['approved_version'])
        self.assertIsNotNone(self.app.session_state['checked'])

    def approve_blogger(self):
        self.widget('checkbox', 'blogger_human_').check().run()
        self.widget('checkbox', 'blogger_transfer_').check().run()
        self.assertFalse(self.app.button(key='blogger_send').disabled)
