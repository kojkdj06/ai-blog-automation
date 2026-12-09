"""Offline tests for 자료 찾기 (Tavily free search → batch collection). Tavily and web collection are mocked."""
import hashlib
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

from streamlit.testing.v1 import AppTest

from app_test_support import app_source
from search_budget import BudgetError, CreditLedger
from search_types import SearchResult
import tavily_free

KEY = 'synthetic-tavily-key-0000000000'
TOPIC = '가상 청년 정책 사례'
PERIOD = tavily_free.period_now()
SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'


def hit(title, url, content='검색 요약 문장입니다.'):
    return dict(title=title, url=url, content=content)


RESPONSE = {'results': [
    hit('일반 블로그 글', 'https://blog.example.com/a', '블로그 요약'),
    hit('행정안전부 보도자료', 'https://www.mois.go.kr/b', '공식 요약 ' + 'x' * 200),
    hit('http 주소', 'http://www.example.go.kr/c'),
    hit('공공기관 통계', 'https://www.nps.or.kr/d'),
    hit('다른 글', 'https://news.example.com/e'),
    hit('여섯째 공식', 'https://www.example.go.kr/f'),
], 'usage': {'credits': 1}}


def result(url, title='제목입니다', summary='요약'):
    return SearchResult(source_id='tavily:' + hashlib.sha256(url.encode()).hexdigest(), title=title, url=url,
                        provider='tavily', metadata={'summary': summary})


class PureTests(unittest.TestCase):
    def test_official_domains_come_first_https_only_at_most_five(self):
        rows = tavily_free.candidates([result(hit['url']) for hit in RESPONSE['results']])
        self.assertEqual(len(rows), 5)  # six results, one of them plain http
        self.assertTrue(all(row['url'].startswith('https://') for row in rows))
        self.assertEqual([row['official'] for row in rows], [True, True, True, False, False])
        self.assertEqual([row['site'] for row in rows[3:]], ['blog.example.com', 'news.example.com'])  # search order kept
        self.assertEqual([row['site'] for row in rows[:3]], ['www.mois.go.kr', 'www.nps.or.kr', 'www.example.go.kr'])
        many = tavily_free.candidates([result(f'https://s{i}.example.com/') for i in range(9)])
        self.assertEqual(len(many), tavily_free.MAX_CANDIDATES)

    def test_summary_is_shortened_to_one_line(self):
        row = tavily_free.candidates([result('https://a.go.kr/x', summary='가 ' * 200)])[0]
        self.assertLessEqual(len(row['summary']), tavily_free.SUMMARY_CHARS + 1)
        self.assertNotIn('\n', row['summary'])

    def test_official_domain_rule(self):
        for url in ('https://www.mois.go.kr/', 'https://www.nps.or.kr/', 'https://www.kihasa.re.kr/', 'https://kosis.kr/',
                    'https://www.korea.kr/x', 'https://eiec.kdi.re.kr/x', 'https://job.gg.go.kr/x'):
            self.assertTrue(tavily_free.is_official(url), url)
        for url in ('https://blog.example.com/', 'https://ko.wikipedia.org/x', 'https://notgo.kr.example.com/',
                    'https://x.or.kr/', 'https://x.re.kr/', 'https://www.consultant.re.kr/a',
                    'https://webzine.kacta.or.kr/a', 'https://fakenps.or.kr/', 'https://nps.or.kr.example.com/'):
            self.assertFalse(tavily_free.is_official(url), url)

    def test_monthly_limit_is_one_hundred_searches_of_one_credit(self):
        self.assertEqual(tavily_free.MONTHLY_SEARCHES, 100)
        self.assertEqual(tavily_free.LEDGER_TOTAL * 80 // 100, 100)

    def test_ledger_is_created_with_the_app_limit_outside_the_project(self):
        with TemporaryDirectory() as project, TemporaryDirectory() as store:
            path = Path(store) / tavily_free.STORE_FOLDER / f'tavily_budget_{PERIOD}.sqlite3'
            with patch.dict(os.environ, {'TAVILY_LEDGER_PATH': str(path)}):
                self.assertEqual(tavily_free.usage(project), (0, 100))
                self.assertFalse(path.exists())  # reading usage never creates the file
                ledger = tavily_free.ensure_ledger(project)
                self.assertEqual(ledger.stats()['free_total'], tavily_free.LEDGER_TOTAL)
                self.assertEqual(tavily_free.usage(project), (0, 100))

    def test_ledger_inside_the_project_or_with_another_name_is_not_created(self):
        with TemporaryDirectory() as project:
            inside = Path(project) / 'data' / tavily_free.STORE_FOLDER / f'tavily_budget_{PERIOD}.sqlite3'
            with patch.dict(os.environ, {'TAVILY_LEDGER_PATH': str(inside)}):
                with self.assertRaises(BudgetError):
                    tavily_free.ensure_ledger(project)
            self.assertFalse(inside.exists())
        with TemporaryDirectory() as project, TemporaryDirectory() as store:
            other = Path(store) / tavily_free.STORE_FOLDER / 'other.sqlite3'
            with patch.dict(os.environ, {'TAVILY_LEDGER_PATH': str(other)}):
                with self.assertRaises(BudgetError):
                    tavily_free.ensure_ledger(project)

    def test_availability_needs_key_switch_and_this_months_confirmation(self):
        sha = hashlib.sha256(KEY.encode()).hexdigest()
        good = {'TAVILY_API_KEY': KEY, 'TAVILY_ENABLE_NETWORK': '1', 'TAVILY_FREE_KEY_SHA256': sha,
                'TAVILY_FREE_CONFIRMED_PERIOD': PERIOD}
        with patch.dict(os.environ, good):
            self.assertEqual(tavily_free.availability(), (True, ''))
        for change in ({'TAVILY_API_KEY': ''}, {'TAVILY_ENABLE_NETWORK': '0'},
                       {'TAVILY_FREE_CONFIRMED_PERIOD': '2000-01'}, {'TAVILY_FREE_KEY_SHA256': 'f' * 64}):
            with patch.dict(os.environ, {**good, **change}):
                self.assertFalse(tavily_free.availability()[0], change)


class FindSourcesAppTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = Path(self.enterContext(TemporaryDirectory()))
        self.ledger = self.store / tavily_free.STORE_FOLDER / f'tavily_budget_{PERIOD}.sqlite3'
        self.env = {'TAVILY_API_KEY': KEY, 'TAVILY_ENABLE_NETWORK': '1',
                    'TAVILY_FREE_KEY_SHA256': hashlib.sha256(KEY.encode()).hexdigest(),
                    'TAVILY_FREE_CONFIRMED_PERIOD': PERIOD, 'TAVILY_LEDGER_PATH': str(self.ledger)}
        self.enterContext(patch.dict(os.environ, self.env))
        self.send = Mock(return_value=RESPONSE)
        self.enterContext(patch('tavily_provider.live_search', self.send))
        # Count every attempt to reach a non-loopback host (there must be none); loopback keeps working
        # because the test runner itself needs it.
        self.sockets = Mock()
        real_connect, real_create = socket.socket.connect, socket.create_connection

        def is_local(address):
            return isinstance(address, tuple) and address and address[0] in ('127.0.0.1', '::1', 'localhost')

        def connect(sock, address):
            if is_local(address):
                return real_connect(sock, address)
            self.sockets(address)
            raise OSError('blocked in test')

        def create(address, *args, **kwargs):
            if is_local(address):
                return real_create(address, *args, **kwargs)
            self.sockets(address)
            raise OSError('blocked in test')

        self.enterContext(patch.object(socket.socket, 'connect', connect))
        self.enterContext(patch('socket.create_connection', create))

    def open(self, topic=TOPIC):
        app = AppTest.from_string(app_source(self.root, routed=True))
        app.session_state['topic'] = topic
        app.run()
        app.sidebar.radio(key='workspace_page').set_value('sources').run()
        self.assertFalse(app.exception)
        return app

    def button(self, app, label):
        return next((b for b in app.button if b.label == label), None)

    def click(self, app, label):
        self.button(app, label).click().run()
        self.assertFalse(app.exception)

    def texts(self, app):
        return ' '.join([item.value for item in app.caption] + [item.value for item in app.info]
                        + [item.value for item in app.warning] + [item.value for item in app.error])

    def test_one_click_is_one_call_and_shows_usage_and_candidates(self):
        app = self.open()
        self.assertIn('0/100회', self.texts(app))
        self.assertFalse(self.button(app, '자료 찾기').disabled)
        self.send.assert_not_called()
        self.click(app, '자료 찾기')
        self.send.assert_called_once()
        payload = self.send.call_args.args[0]
        self.assertEqual((payload['query'], payload['search_depth'], payload['max_results']), (TOPIC, 'basic', 10))
        self.assertEqual(payload['include_domains_mode'], 'prefer')
        self.assertIn('1/100회', self.texts(app))
        boxes = [box for box in app.checkbox if box.key and 'find_pick_' in box.key]
        self.assertEqual(len(boxes), 5)
        self.assertEqual([box.value for box in boxes], [True, True, True, False, False])
        self.assertTrue(boxes[0].label.startswith('[공식] 행정안전부 보도자료'))
        self.assertIn('검색 요약(근거 아님)', self.texts(app))
        self.assertEqual(self.sockets.call_count, 0)
        self.assertEqual(app.session_state['manual_sources'] if 'manual_sources' in app.session_state else [], [])

    def test_reruns_never_search_again(self):
        app = self.open()
        self.click(app, '자료 찾기')
        for _ in range(3):
            app.run()
        self.assertEqual(self.send.call_count, 1)

    def test_a_failed_call_is_not_retried_and_keeps_the_reservation(self):
        self.send.side_effect = URLError('down')
        app = self.open()
        self.click(app, '자료 찾기')
        self.assertEqual(self.send.call_count, 1)
        self.assertIn('자동 재시도하지 않습니다', self.texts(app))
        app.run()
        self.assertEqual(self.send.call_count, 1)
        self.assertIn('1/100회', self.texts(app))  # reserved, not refunded

    def test_limit_blocks_the_call(self):
        self.ledger.parent.mkdir(parents=True)
        CreditLedger.initialize(self.ledger, PERIOD, tavily_free.LEDGER_TOTAL, used=100)
        app = self.open()
        self.assertIn('100/100회', self.texts(app))
        self.click(app, '자료 찾기')
        self.send.assert_not_called()
        self.assertTrue(any('20% 보호 한도' in item.value for item in app.warning))

    def test_missing_key_disables_the_button_and_direct_urls_still_work(self):
        with patch.dict(os.environ, {'TAVILY_API_KEY': ''}):
            app = self.open()
            self.assertTrue(self.button(app, '자료 찾기').disabled)
            self.assertIn('Tavily 키가 없어', self.texts(app))
            self.assertIsNotNone(self.button(app, '웹 원문 일괄 수집·등록'))
        self.send.assert_not_called()

    def test_expired_free_plan_confirmation_blocks(self):
        with patch.dict(os.environ, {'TAVILY_FREE_CONFIRMED_PERIOD': '2000-01'}):
            app = self.open()
            self.assertTrue(self.button(app, '자료 찾기').disabled)
            self.assertIn('무료 요금제 확인', self.texts(app))
        self.send.assert_not_called()

    def test_empty_topic_disables_the_button(self):
        app = self.open(' ')
        self.assertTrue(self.button(app, '자료 찾기').disabled)
        self.send.assert_not_called()

    def test_selected_sources_go_to_the_existing_batch_collection(self):
        collected = Mock(return_value=([], []))
        with patch('web_batch.collect_batch', collected):
            app = self.open()
            self.click(app, '자료 찾기')
            boxes = [box for box in app.checkbox if box.key and 'find_pick_' in box.key]
            boxes[1].set_value(False).run()
            boxes[3].set_value(True).run()
            self.click(app, '선택 자료 수집')
        collected.assert_called_once()
        urls = collected.call_args.args[0]
        self.assertEqual(sorted(urls), sorted(['https://www.mois.go.kr/b', 'https://www.example.go.kr/f',
                                               'https://blog.example.com/a']))
        self.assertNotIn('https://www.nps.or.kr/d', urls)  # unchecked by hand
        self.assertEqual(self.send.call_count, 1)

    def test_search_summaries_never_become_sources_or_evidence(self):
        collected = Mock(return_value=([], []))
        with patch('web_batch.collect_batch', collected):
            app = self.open()
            self.click(app, '자료 찾기')
            self.click(app, '선택 자료 수집')
        state = app.session_state
        self.assertEqual(state['manual_sources'] if 'manual_sources' in state else [], [])
        self.assertFalse(state['common_search_results'] if 'common_search_results' in state else [])
        self.assertNotIn('공식 요약', repr([row for row in (state['manual_sources'] if 'manual_sources' in state else [])]))

    def test_nothing_selected_does_not_collect(self):
        collected = Mock(return_value=([], []))
        with patch('web_batch.collect_batch', collected):
            app = self.open()
            self.click(app, '자료 찾기')
            for box in [box for box in app.checkbox if box.key and 'find_pick_' in box.key]:
                box.set_value(False)
            app.run()
            self.click(app, '선택 자료 수집')
        collected.assert_not_called()
        self.assertIn('하나 이상 선택', self.texts(app))


class LauncherTextTests(unittest.TestCase):
    def setUp(self):
        self.prompt = (SCRIPTS / 'Start-AIBlog-GeminiFree-Prompt.ps1').read_text(encoding='utf-8-sig')
        self.start = (SCRIPTS / 'Start-AIBlog.ps1').read_text(encoding='utf-8')

    def test_tavily_key_uses_dpapi_under_localappdata_with_the_same_choices(self):
        self.assertIn("AIBlogAutomation\\tavily-free-v1", self.prompt)
        self.assertIn('tavily-key.dpapi', self.prompt)
        self.assertIn('ConvertFrom-SecureString -SecureString $entered', self.prompt)
        self.assertIn('Enter=저장된 키 사용 / r=키 다시 입력 / d=저장된 키 삭제', self.prompt)
        self.assertIn('Enter만 누르세요', self.prompt)  # no key: skipped, not an error

    def test_monthly_free_plan_question_and_guard_variables(self):
        self.assertIn('Tavily 무료 요금제(Researcher)이고 결제 수단이 없음을 확인했습니까?', self.prompt)
        self.assertIn('(y/n)', self.prompt)
        for name in ('TAVILY_FREE_CONFIRMED_PERIOD', 'TAVILY_FREE_KEY_SHA256', 'TAVILY_ENABLE_NETWORK', 'TAVILY_LEDGER_PATH'):
            self.assertIn('$env:' + name, self.prompt)
        self.assertIn("'tavily_budget_' + $tavilyPeriod + '.sqlite3'", self.prompt)
        self.assertNotIn('data\\private', self.prompt)

    def test_tavily_switch_only_with_a_confirmed_key_and_variables_are_cleaned_up(self):
        self.assertIn('-GeminiFree -Tavily', self.prompt)
        self.assertIn('$names + $tavilyNames', self.prompt)
        self.assertIn("'public-https-tavily'", self.start)
        self.assertIn('The -Tavily switch needs -GeminiFree.', self.start)


if __name__ == '__main__':
    unittest.main()
