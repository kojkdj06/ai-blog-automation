"""Sending the same request again after a Gemini server error: only HTTP 500 and 503, only when the person confirms
that it counts once more, one send per confirmation. Invented answers and a temporary ledger, no network."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import io
import json
import sqlite3
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from uuid import uuid4

import gemini_operating as gemini
from gemini_fixture import SEND, draft_answer
import gemini_usage as usage
from gemini_wire import ENDPOINT, request_hash
from manual_sources import make_source
import test_gemini_operating as operating
from test_gemini_operating import KEY, PUBLIC_TEXT, response
import test_generation_screen as screen
from test_generation_screen import GENERATE, PREPARE_AGAIN
import test_semantic_session as review_tests

# The table as the released app (697c5ca) creates and checks it. An existing ledger must keep opening in both directions.
RELEASED_SCHEMA = """CREATE TABLE attempts(
    id TEXT PRIMARY KEY, model TEXT NOT NULL, purpose TEXT NOT NULL,
    hash TEXT NOT NULL UNIQUE, started INTEGER NOT NULL, day TEXT NOT NULL,
    status TEXT NOT NULL, reserved_input INTEGER NOT NULL, reserved_output INTEGER NOT NULL,
    input INTEGER, output INTEGER, thoughts INTEGER)"""


def server_error(status):
    return HTTPError(ENDPOINT, status, KEY, {}, io.BytesIO(b''))


class ResendRuleTests(unittest.TestCase):
    setUp = operating.FreeGeminiTests.setUp
    body = operating.FreeGeminiTests.body

    def sql(self, statement, *values):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(statement, values).fetchall()

    def later(self):
        """Move the earlier attempts out of the one-minute window; the day's totals stay."""
        self.sql('UPDATE attempts SET started=started-61')

    def send(self, body, answer, *, resend_of=None):
        """One send. Returns (draft or None, how many requests left the app)."""
        given = dict(side_effect=answer) if isinstance(answer, Exception) else dict(return_value=answer)
        with patch(SEND, **given) as post:
            try:
                consent = gemini.approve(body, str(uuid4()), public_confirmed=True, resend_of=resend_of)
                return gemini.send_generation(body, consent), post.call_count
            except gemini.GeminiError:
                return None, post.call_count

    def fail(self, body, status, *, resend_of=None):
        self.assertEqual(self.send(body, server_error(status), resend_of=resend_of), (None, 1))
        self.later()
        return self.last_id()

    def last_id(self):
        return self.sql('SELECT id FROM attempts ORDER BY rowid DESC LIMIT 1')[0][0]

    def statuses(self):
        return [status for status, in self.sql('SELECT status FROM attempts ORDER BY rowid')]

    def test_500_and_503_can_be_sent_again_only_when_confirmed(self):
        for number, status in enumerate((500, 503)):
            with self.subTest(status=status):
                body = self.body(f'가상 주제 {number}')
                failed = self.fail(body, status)
                self.assertEqual(self.send(body, response(self.value)), (None, 0))
                sent, resend = gemini.already_sent(body)
                self.assertTrue(sent)
                self.assertEqual((resend.attempt_id, resend.http_status, resend.sends), (failed, status, 1))
                self.assertEqual(self.send(body, response(self.value), resend_of=failed), (self.draft, 1))
                self.later()
                # A finished request is closed for good, whatever is confirmed.
                self.assertEqual(gemini.already_sent(body), (True, None))
                for attempt in (None, failed, self.last_id()):
                    self.assertEqual(self.send(body, response(self.value), resend_of=attempt), (None, 0))

    def test_no_other_outcome_can_be_sent_again(self):
        answers = [server_error(status) for status in (302, 400, 401, 403, 404, 408, 429, 501, 502, 504, 599)]
        answers += [TimeoutError(), ConnectionResetError(), b'not json', b'{}',
                    response(self.value, finish='MAX_TOKENS'), response(dict(self.value, extra=True)),
                    response(self.value, output_count=gemini.LIMITS['generation'] + 1)]
        body = self.body()
        for answer in answers:
            with self.subTest(answer=str(answer)[:60]):
                self.sql('DELETE FROM attempts')
                self.assertEqual(self.send(body, answer), (None, 1))
                self.later()
                # The day's stop after a 429 or an overrun has its own test; here the same request must be refused by itself.
                self.sql("UPDATE attempts SET day='2020-01-01'")
                self.assertEqual(gemini.already_sent(body), (True, None))
                self.assertEqual(self.send(body, response(self.value), resend_of=self.last_id()), (None, 0))

    def test_unfinished_and_old_unnumbered_rows_stay_blocked(self):
        body = self.body()
        for status in ('reserved', 'http_error', 'http_error_5030', 'completed'):
            with self.subTest(status=status):
                self.sql('DELETE FROM attempts')
                failed = self.fail(body, 503)
                self.sql('UPDATE attempts SET status=?', status)
                self.assertEqual(gemini.already_sent(body), (True, None))
                self.assertEqual(self.send(body, response(self.value), resend_of=failed), (None, 0))

    def test_one_confirmation_is_one_send_and_every_send_counts(self):
        body = self.body()
        first = self.fail(body, 503)
        second = self.fail(body, 500, resend_of=first)
        self.assertEqual(self.send(body, response(self.value), resend_of=first), (None, 0))
        self.assertEqual(gemini.already_sent(body)[1].sends, 2)
        self.assertEqual(self.send(body, response(self.value), resend_of=second), (self.draft, 1))
        self.assertEqual(self.statuses(), ['http_error_503', 'http_error_500', 'completed'])
        self.assertEqual(usage.snapshot(self.path), (3, 3, 0))
        self.assertEqual(self.sql('SELECT DISTINCT reserved_input, reserved_output FROM attempts'),
                         [(len(body) + 1024, gemini.LIMITS['generation'])])

    def test_a_timeout_after_a_resend_closes_the_request(self):
        body = self.body()
        first = self.fail(body, 503)
        self.assertEqual(self.send(body, TimeoutError(), resend_of=first), (None, 1))
        self.later()
        self.assertEqual(gemini.already_sent(body), (True, None))
        for attempt in (first, self.last_id()):
            self.assertEqual(self.send(body, response(self.value), resend_of=attempt), (None, 0))

    def test_a_confirmation_belongs_to_one_failed_request(self):
        body, other = self.body('가상 주제 하나'), self.body('가상 주제 둘')
        failed = self.fail(body, 503)
        self.assertEqual(self.send(other, response(self.value), resend_of=failed), (None, 0))  # never sent before
        self.fail(other, 503)
        self.assertEqual(self.send(other, response(self.value), resend_of=failed), (None, 0))
        self.assertEqual(self.statuses(), ['http_error_503'] * 2)

    def test_two_windows_cannot_both_use_the_same_confirmation(self):
        body = self.body()
        failed = self.fail(body, 503)

        def reserve(number):
            try:
                usage.reserve(self.path, usage.configuration(), purpose='generation', request_id=str(number),
                              digest=request_hash(body), input_reserve=100, output_reserve=100, resend_of=failed)
                return True
            except usage.GeminiError:
                return False
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(pool.map(reserve, range(4))), 1)

    def test_the_free_limits_stop_a_resend(self):
        body = self.body()
        self.send(body, server_error(503))
        failed = self.last_id()  # still inside the same minute, for rpm
        for name, value in dict(rpm=1, rpd=1, requests_month=1, output_tpd=gemini.LIMITS['generation'],
                                input_tpd=len(body) + 1024).items():
            limits = json.dumps(dict(usage.APP_LIMITS, **{name: value}))
            with self.subTest(cap=name), patch.dict('os.environ', {'GEMINI_FREE_LIMITS': limits}):
                self.assertEqual(self.send(body, response(self.value), resend_of=failed), (None, 0))
        self.send(self.body('다른 가상 주제'), server_error(429))
        self.later()
        self.assertEqual(self.send(body, response(self.value), resend_of=failed), (None, 0))  # stopped for the day

    def test_a_ledger_of_the_released_app_works_and_still_blocks_there(self):
        self.assertEqual(self.sql('SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL'), [(RELEASED_SCHEMA,)])
        body = self.body()
        digest = request_hash(body)
        self.sql("INSERT INTO attempts VALUES('old','m','generation',?,1765000000,'2025-12-05','http_error_503',"
                 '5000,4096,NULL,NULL,NULL)', digest)
        before = self.sql('SELECT * FROM attempts')
        self.assertEqual(self.send(body, response(self.value), resend_of='old'), (self.draft, 1))
        self.assertEqual(self.sql("SELECT * FROM attempts WHERE id='old'"), before)  # the old record is not rewritten
        # The released app looks a request up by its plain hash.
        self.assertEqual(self.sql('SELECT id FROM attempts WHERE hash=?', digest), [('old',)])


class ResendScreenTests(unittest.TestCase):
    setUp = screen.GenerationScreenTests.setUp
    start = screen.GenerationScreenTests.start
    button = screen.GenerationScreenTests.button
    click = screen.GenerationScreenTests.click
    prepared = screen.GenerationScreenTests.prepared
    sources_box = screen.GenerationScreenTests.sources_box

    def confirm_box(self):
        return next((box for box in self.app.checkbox if box.label == gemini.RESEND_CONFIRM), None)

    def warnings(self):
        return ' '.join(warning.value for warning in self.app.warning)

    def test_a_503_is_sent_again_after_the_person_confirms_the_extra_count(self):
        with patch(SEND, side_effect=server_error(503)) as post:
            self.click(GENERATE)
            self.assertTrue(any('직접 다시 보낼 수 있습니다' in error.value for error in self.app.error))
            for _ in range(2):  # the same rule after every failure
                self.app.run()
                self.click(PREPARE_AGAIN)
                self.assertIn('1건 더 차감됩니다', self.warnings())
                self.assertIn('HTTP 503', self.warnings())
                self.assertFalse(self.confirm_box().value)
                self.assertTrue(self.button(GENERATE).disabled)
                self.app.session_state['test_generation_replay'] = self.prepared()
                sent = post.call_count
                self.app.run()
                self.click('가상 이전 실행 콜백')  # a click without the confirmation
                self.assertEqual(post.call_count, sent)
                self.click(PREPARE_AGAIN)
                self.confirm_box().check().run()
                self.click(GENERATE)
                self.assertEqual(post.call_count, sent + 1)
        first, *again = [call.args[0] for call in post.call_args_list]
        self.assertEqual(again, [first] * 2)
        with patch(SEND, return_value=draft_answer(self.answer, self.source['source_id'])) as post:
            self.click(PREPARE_AGAIN)
            self.confirm_box().check().run()
            self.click(GENERATE)
            post.assert_called_once()
            self.assertEqual(self.app.text_area(key='draft').value, self.answer)
            self.click(PREPARE_AGAIN)
            self.assertIsNone(self.confirm_box())
            self.assertIn(gemini.SAME_REQUEST, self.warnings())
            self.assertTrue(self.button(GENERATE).disabled)
            post.assert_called_once()

    def test_a_failure_in_another_window_asks_for_a_new_confirmation(self):
        with patch(SEND, side_effect=server_error(503)) as post:
            self.click(GENERATE)
            self.click(PREPARE_AGAIN)
            self.confirm_box().check().run()
            self.assertFalse(self.button(GENERATE).disabled)
            path, digest = gemini.ledger_path(), self.prepared()[1][0]
            _, resend = usage.recorded(path, digest)
            usage.reserve(path, usage.configuration(), purpose='generation', request_id='other window', digest=digest,
                          input_reserve=100, output_reserve=100, resend_of=resend.attempt_id)
            usage.settle(path, 'other window', 'http_error_503')
            self.app.run()
            self.assertFalse(self.confirm_box().value)
            self.assertTrue(self.button(GENERATE).disabled)
            post.assert_called_once()

    def test_a_click_after_the_confirmation_is_withdrawn_sends_nothing(self):
        with patch(SEND, side_effect=server_error(503)) as post:
            self.click(GENERATE)
            self.click(PREPARE_AGAIN)
            self.confirm_box().check().run()
            button = self.button(GENERATE)
            self.confirm_box().uncheck()  # not redrawn yet: the button on the screen is still enabled
            button.click().run()
            self.assertFalse(self.app.exception)
            post.assert_called_once()
            self.assertFalse(self.confirm_box().value)

    def test_the_warning_about_an_unanswered_request_stays_beside_a_resend_offer(self):
        with patch(SEND, side_effect=server_error(503)):
            self.click(GENERATE)
        other = make_source('다른 자료', '가상 기관', url='https://www.example.org/other', text=PUBLIC_TEXT)
        self.app.session_state['manual_sources'] = [self.source, other]
        self.app.run()
        self.sources_box().set_value([other['source_id']]).run()
        self.click(PREPARE_AGAIN)
        with patch(SEND, side_effect=TimeoutError()):
            self.click(GENERATE)
        self.sources_box().set_value([self.source['source_id']]).run()
        self.click(PREPARE_AGAIN)
        self.assertIsNotNone(self.confirm_box())
        self.assertIn('서버에서 처리됐을 수 있습니다', self.warnings())

    def test_a_504_offers_no_resend(self):
        with patch(SEND, side_effect=server_error(504)) as post:
            self.click(GENERATE)
            self.click(PREPARE_AGAIN)
            self.assertIsNone(self.confirm_box())
            self.assertIn(gemini.SAME_REQUEST, self.warnings())
            self.assertTrue(self.button(GENERATE).disabled)
            post.assert_called_once()


class ReviewResendScreenTests(unittest.TestCase):
    setUp = review_tests.ReviewUITests.setUp
    click = review_tests.ReviewUITests.click
    preview = review_tests.ReviewUITests.preview

    def test_the_meaning_check_asks_the_same_confirmation(self):
        self.preview()
        consent = next(box for box in self.app.checkbox if box.label == gemini.PUBLIC_CONSENT)
        consent.check().run()
        with patch(SEND, side_effect=server_error(503)) as post:
            self.click('AI 의미 대조 실행')
            post.assert_called_once()
        self.click('새 요청 준비 (새 동의 필요)')
        self.click('실제 전송 미리보기 생성')
        self.assertTrue(any('1건 더 차감됩니다' in warning.value for warning in self.app.warning))
        consent = next(box for box in self.app.checkbox if box.label.startswith(gemini.PUBLIC_CONSENT))
        self.assertIn(gemini.RESEND_CONFIRM, consent.label)
        self.assertFalse(consent.value)
        wire = self.app.session_state['semantic_preview']
        with patch(SEND, return_value=review_tests.review_answer(wire)) as post:
            consent.check().run()
            self.click('AI 의미 대조 실행')
            post.assert_called_once()
        self.assertFalse(self.app.exception)
        self.assertEqual(self.app.session_state['semantic_attempt']['phase'], 'succeeded')

    def test_an_agreement_without_the_warning_sends_nothing(self):
        self.preview()
        consent = next(box for box in self.app.checkbox if box.label == gemini.PUBLIC_CONSENT)
        path, wire = gemini.ledger_path(), self.app.session_state['semantic_preview']['wire']
        usage.reserve(path, usage.configuration(), purpose='review', request_id='other window',
                      digest=request_hash(wire), input_reserve=100, output_reserve=100)
        usage.settle(path, 'other window', 'http_error_503')  # after this screen was drawn
        with patch(SEND) as post:
            consent.check().run()
            self.click('AI 의미 대조 실행')
            post.assert_not_called()


if __name__ == '__main__':
    unittest.main()
