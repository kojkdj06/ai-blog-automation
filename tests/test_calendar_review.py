import json
import unittest
from datetime import date

from candidate_analysis import dated_spans, missing_schedule_dates
from claim_review import review_claims, validate_review, ClaimReviewError
from gemini_wire import MODEL
from manual_sources import make_source
from semantic_review import build_request

TOPIC = '공공시설 이용시간 및 휴무 일정 안내'
CALENDAR = '2026. 11\n\n02\n\n정기휴무\n\n20261102\n\n09\n\n정기휴무\n\n20261109\n\n16\n\n정기휴무\n\n20261116'
HOURS = '시설 운영시간\n\n화~금 09:00~21:00'


def markers(row):
    return f"[자료 ID: {row['source_id']}]"


class CalendarReviewTests(unittest.TestCase):
    def setUp(self):
        self.hours = make_source('운영시간', '운영기관', text=HOURS)
        self.calendar = make_source('월간 일정', '운영기관', text=CALENDAR)
        self.sources = [self.hours, self.calendar]
        self.first = f'시설 운영시간은 화~금 09:00~21:00입니다 {markers(self.hours)}.'
        self.second = f'2026년 11월 정기 휴무일은 2일·9일·16일입니다 {markers(self.calendar)}.'

    def test_korean_and_calendar_date_lists(self):
        expected = [date(2026, 11, day) for day in (2, 9, 16)]
        for text in (CALENDAR, self.second, '2026년 십일월 이일·구일·십육일',
                     '2026년 11월 2, 9, 16일'):
            with self.subTest(text=text):
                self.assertEqual([day for day, _, _ in dated_spans(text)], expected)
        self.assertEqual(dated_spans('2026년 11월 2일부터 16일까지'), [])
        self.assertEqual(dated_spans('2026-02-30'), [])
        self.assertEqual(dated_spans('식별번호 20261102 로 기록'), [])

    def test_calendar_window_is_cited_and_covers_every_date(self):
        draft = self.first + ' ' + self.second
        review = review_claims(draft, self.sources, TOPIC)
        workday, closure = review['sentences']
        chosen = closure['candidates'][0]['candidate']
        self.assertEqual(chosen['classification']['status'], 'review_only')
        self.assertEqual(chosen['source_id'], self.calendar['source_id'])
        self.assertEqual(chosen['excerpt'], CALENDAR[chosen['start']:chosen['end']])
        self.assertTrue(all(day in chosen['excerpt'] for day in ('20261102', '20261109', '20261116')))
        selections = {claim['sentence_id']: [claim['candidates'][0]['candidate']['candidate_id']]
                      for claim in (workday, closure)}
        prepared = build_request(review, draft, self.sources, TOPIC, model=MODEL, selections=selections)
        self.assertEqual([r['text'] for r in prepared['input']['claims']], [self.first, self.second])
        self.assertEqual(prepared['local_results'], [])
        self.assertEqual(json.loads(prepared['body'])['max_output_tokens'], 4000)

    def test_missing_or_changed_date_stays_unverified(self):
        draft = self.second.replace('16일', '17일')
        original = review_claims(self.second, self.sources, TOPIC)
        with self.assertRaises(ClaimReviewError):
            validate_review(original, draft, self.sources, TOPIC)
        review = review_claims(draft, self.sources, TOPIC)
        claim, = review['sentences']
        self.assertEqual(claim['candidates'], [])
        prepared = build_request(review, draft, self.sources, TOPIC, model=MODEL,
                                 selections={claim['sentence_id']: []})
        self.assertEqual(prepared['input']['claims'], [])
        self.assertEqual(prepared['local_results'],
                         [{'sentence_id': claim['sentence_id'], 'outcome': 'insufficient_evidence'}])

    def test_scope_coverage_is_a_warning_for_schedule_topics(self):
        draft = self.first + ' 방문 전 일정을 확인하는 것이 좋습니다.'
        self.assertEqual(missing_schedule_dates(TOPIC, draft, self.sources),
                         [date(2026, 11, day) for day in (2, 9, 16)])
        self.assertEqual(missing_schedule_dates(TOPIC, draft + ' ' + self.second, self.sources), [])
        self.assertEqual(missing_schedule_dates('시설 위치 안내', draft, self.sources), [])
