"""Official-source preference in the Tavily request and candidate list (Mock only; nothing is sent)."""
import hashlib
import os
import unittest
from unittest.mock import patch

from search_types import SearchResult
import tavily_free
import tavily_provider as tavily


def result(url):
    return SearchResult(source_id='tavily:' + hashlib.sha256(url.encode()).hexdigest(), title='제목', url=url,
                        provider='tavily', source_type=None, published_at=None, collected_at='2026-12-07T00:00:00+09:00',
                        original_access_status='not_fetched', evidence=[], metadata={'summary': '요약'})


class PayloadTests(unittest.TestCase):
    def test_payload_prefers_official_domains_without_restricting_and_stays_basic(self):
        payload = tavily.search_payload('생성형 AI 보안 수칙')
        self.assertEqual(payload['search_depth'], 'basic')  # 1 credit per request
        self.assertIs(payload['auto_parameters'], False)  # auto parameters cost 2 credits
        self.assertEqual(payload['max_results'], 10)
        self.assertEqual(payload['include_domains_mode'], 'prefer')  # never 'restrict': other sites still appear
        for domain in ('go.kr', 'or.kr', 're.kr', 'korea.kr', 'mois.go.kr'):
            self.assertIn(domain, payload['include_domains'])
        self.assertIn('blog.naver.com', payload['exclude_domains'])
        self.assertFalse(set(payload['include_domains']) & set(payload['exclude_domains']))
        self.assertLessEqual(len(payload['include_domains']), 300)
        self.assertLessEqual(len(payload['exclude_domains']), 150)
        self.assertTrue(all(tavily_free.is_official('https://' + domain + '/') or domain.count('.') == 1
                            for domain in payload['include_domains']))
        self.assertEqual(payload, tavily.search_payload('생성형 AI 보안 수칙'))  # deterministic for approval binding

    def test_live_search_refuses_any_other_payload_and_is_off_by_default(self):
        payload = tavily.search_payload('주제')
        with patch.dict(os.environ, {'TAVILY_ENABLE_NETWORK': ''}), patch('urllib.request.urlopen') as net:
            with self.assertRaises(tavily.TavilyError):
                tavily.live_search(payload, 'k', allow_network=True)
        with patch.dict(os.environ, {'TAVILY_ENABLE_NETWORK': '1'}), \
                patch('tavily_provider.require_free_plan'), patch('urllib.request.OpenerDirector.open') as net:
            for changed in (dict(payload, include_domains_mode='restrict'), dict(payload, search_depth='advanced'),
                            dict(payload, max_results=20)):
                with self.assertRaises(tavily.TavilyError) as caught:
                    tavily.live_search(changed, 'k', allow_network=True)
                self.assertEqual(caught.exception.code, 'invalid_query')
        net.assert_not_called()


class CandidateTests(unittest.TestCase):
    def test_ten_results_show_official_first_up_to_eight(self):
        urls = ['https://blog-a.example.com/1', 'https://news.example.com/2', 'https://www.mois.go.kr/3',
                'https://shop.example.com/4', 'https://www.pipc.go.kr/5', 'https://news.example.com/6',
                'https://www.korea.kr/7', 'https://x.example.com/8', 'https://y.example.com/9',
                'http://www.nts.go.kr/10']
        rows = tavily_free.candidates([result(url) for url in urls])
        self.assertEqual(len(rows), tavily_free.MAX_CANDIDATES)
        self.assertEqual([row['official'] for row in rows[:3]], [True, True, True])
        self.assertEqual([row['url'] for row in rows[:3]],
                         ['https://www.mois.go.kr/3', 'https://www.pipc.go.kr/5', 'https://www.korea.kr/7'])
        self.assertNotIn('http://www.nts.go.kr/10', [row['url'] for row in rows])  # HTTPS only, unchanged
        self.assertIn('https://blog-a.example.com/1', [row['url'] for row in rows])  # other sites still listed


if __name__ == '__main__':
    unittest.main()
