import unittest
from research import search_mock, SCENARIOS
from validator import evaluate_sources, validate

class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.sources = search_mock('가상 지원', SCENARIOS[1])
    def claims(self, text):
        return [r for r in validate(text, self.sources) if r['claim'] == text]
    def test_age_and_income_independently(self):
        text = '지원 연령은 19~39세이며 소득 조건은 없습니다.'
        rows = {r['error_type']: r for r in self.claims(text)}
        for kind in ('age', 'income'):
            self.assertEqual(rows[kind]['status'], 'review_needed')
            self.assertEqual(rows[kind]['source_ids'], ['B'])
            self.assertTrue(rows[kind]['reason'])
    def test_amount_and_eligibility_independently(self):
        rows = {r['error_type']: r for r in self.claims('월 60만 원을 누구나 지급받습니다.')}
        self.assertEqual(rows['amount']['status'], 'verified')
        self.assertEqual(rows['eligibility']['status'], 'review_needed')
    def test_definite_future(self):
        for text in ('내년에는 지원금이 반드시 인상될 것입니다.', '앞으로 지원금은 무조건 증가합니다.', '향후 지원은 확실히 확대됩니다.'):
            with self.subTest(text=text):
                rows = self.claims(text)
                row = next(r for r in rows if r['error_type']=='future_prediction')
                self.assertEqual(row['status'], 'insufficient')
                self.assertEqual(row['source_ids'], [])
                self.assertIn('추가 확인', row['reason'])
    def test_uncertain_future(self):
        for text in ('앞으로의 확대 여부는 추가 근거가 필요합니다.', '미래 인상을 확정할 수 없습니다.', '2027년 안내입니다.'):
            with self.subTest(text=text):
                rows = self.claims(text)
                self.assertFalse(any(r['error_type'] in ('future', 'future_prediction') for r in rows))
                self.assertTrue(rows)
                self.assertTrue(all(r['status']=='insufficient' for r in rows))
    def test_official_reason(self):
        reason = next(r['reason'] for r in evaluate_sources(self.sources) if r['source_id']=='B')
        for term in ('적용 연도', '원문 여부', '조건', '동일 사업'):
            self.assertIn(term, reason)
    def test_media_reason(self):
        reason = next(r['reason'] for r in evaluate_sources(self.sources) if r['source_id']=='D')
        self.assertIn('보도 내용과 공식 원문의 일치 여부', reason)
        self.assertNotIn('공식 자료도', reason)
        self.assertIn('2026', reason)
        self.assertIn('원문=False', reason)
    def test_blog_reason(self):
        reason = next(r['reason'] for r in evaluate_sources(self.sources) if r['source_id']=='C')
        self.assertIn('참고자료로 활용하되 공식 원문 교차확인', reason)
        self.assertNotIn('공식 자료도', reason)

if __name__=='__main__': unittest.main()
