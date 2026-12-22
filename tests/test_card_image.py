"""대표 이미지(제목 카드)와 주제 빈칸 안내. 외부 호출·파일 쓰기 없음."""
from datetime import date
from io import BytesIO
from pathlib import Path
import socket
import unittest
from unittest.mock import patch

from PIL import Image

from app_test_support import app_source, prepared_app
import card_image
import publication
from test_simplify_1 import PublicationUITests as PublicationBase
from workspace_ui import PAGES

DAY = date(2026, 12, 22)
LONG = '공무원이 생성형 AI로 업무 도구를 직접 만든다 — 정부·서울시 사례로 본 공공부문 AI 활용'
SECOND = '공공부문 AI 윤리기준과 생성형 AI 개인정보 처리 기준 정리'


class CardImageTests(unittest.TestCase):
    def test_png_size_format_and_same_input_gives_same_bytes(self):
        with patch.object(socket.socket, 'connect', side_effect=AssertionError('network')):
            first = card_image.build(SECOND, DAY)
            self.assertEqual(first, card_image.build(SECOND, DAY))
        image = Image.open(BytesIO(first))
        self.assertEqual((image.format, image.size), ('PNG', (1200, 630)))
        self.assertNotEqual(first, card_image.build(SECOND, date(2026, 12, 23)))

    def test_real_titles_fit_without_losing_words(self):
        for title in ('짧은 제목', SECOND, LONG):
            with self.subTest(title=title):
                size, lines, small = card_image.layout(title)
                self.assertLessEqual(len(lines), card_image.MAX_LINES)
                self.assertEqual(' '.join(lines + small), title.replace(' — ', ' '))
                font = card_image._font(card_image.FONT_PATH, size)
                self.assertTrue(all(font.getlength(line) <= 1200 - 2 * card_image.MARGIN for line in lines))

    def test_dash_title_is_split_into_same_size_title_and_smaller_subtitle(self):
        size, lines, small = card_image.layout(LONG)
        self.assertEqual(size, card_image.layout(SECOND)[0])  # 카드끼리 제목 크기가 같다
        self.assertEqual(' '.join(lines), '공무원이 생성형 AI로 업무 도구를 직접 만든다')
        self.assertEqual(small, ['정부·서울시 사례로 본 공공부문 AI 활용'])
        self.assertEqual(card_image.layout('2026-2027 계획')[2], [])  # 띄어 쓴 줄표만 부제로 본다
        long_main = '가나다 라마바 사아자 차카타 파하가 나다라 마바사 아자차 카타파 하가나 — 부제'
        size, lines, small = card_image.layout(long_main)  # 제목이 길면 나누지 않고 기존 방식
        self.assertEqual((small, ' '.join(lines)), ([], long_main))
        self.assertLess(size, card_image.TITLE_SIZES[0])

    def test_refuses_empty_too_long_unsupported_and_missing_font(self):
        for title in ('', '  ', None, '가나다라 ' * 40, '가' * 60, '제목 \U0001f600'):
            with self.subTest(title=title), self.assertRaises(card_image.CardImageError):
                card_image.build(title, DAY)
        with self.assertRaisesRegex(card_image.CardImageError, '글꼴 파일'):
            card_image.build('제목', DAY, Path('없는 글꼴.otf'))


class CardImageUITests(PublicationBase):
    # 부모의 화면 준비만 쓰고 부모 테스트는 다시 돌리지 않는다.
    def start_final(self, status):
        probe = ("import types\nPROBE_FINAL = (types.SimpleNamespace(revision='rev1'), None, None, None, "
                 + repr(status) + ", [])\n")
        source = app_source(self.root)
        for name in ('render_publication_copy', 'render_card_image'):
            call = f'    {name}(final)\n'
            self.assertEqual(source.count(call), 1)
            source = source.replace(call, f'    {name}(PROBE_FINAL)\n')
        app = prepared_app(probe + source, topic='가상 주제', draft=self.draft, draft_title=SECOND)
        app.session_state['manual_sources'] = [self.source]
        return app.run()

    def files(self):
        return sorted((str(p), p.read_bytes()) for p in self.root.rglob('*') if p.is_file())

    def downloads(self, app):
        return [e for e in app.get('download_button') if e.proto.label == '이미지 내려받기']

    def test_button_needs_final_approval(self):
        for status in ('hold', 'rejected'):
            with self.subTest(status=status):
                self.assertTrue(self.button(self.start_final(status), '대표 이미지 만들기').disabled)
        self.assertFalse(self.button(self.start_final('approved'), '대표 이미지 만들기').disabled)

    def test_makes_preview_and_download_without_touching_files_or_publication_html(self):
        app = self.start_final('approved')
        with patch('publication.today', return_value=DAY):
            self.button(app, '게시용 원고 만들기').click().run()
            html = [c.value for c in app.code]
            before = self.files()
            self.button(app, '대표 이미지 만들기').click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertEqual(app.session_state['card_image']['png'], card_image.build(SECOND, DAY))
        self.assertEqual(len(self.downloads(app)), 1)
        self.assertEqual([c.value for c in app.code], html)
        self.assertFalse(any('<img' in value for value in html))
        self.assertEqual(self.files(), before)

    def test_image_is_hidden_after_the_title_changes(self):
        app = self.start_final('approved')
        self.button(app, '대표 이미지 만들기').click().run()
        self.assertEqual(len(self.downloads(app)), 1)
        app.session_state['draft_title'] = '바뀐 제목'
        app.run()
        self.assertEqual(self.downloads(app), [])
        self.assertTrue(any('이전 대표 이미지를 숨겼습니다' in c.value for c in app.caption))

    def test_too_long_title_shows_the_reason(self):
        app = self.start_final('approved')
        app.session_state['draft_title'] = '가나다라 ' * 40
        app.run()
        self.button(app, '대표 이미지 만들기').click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any('제목이 길어' in e.value for e in app.error))
        self.assertEqual(self.downloads(app), [])

    def test_empty_topic_error_names_the_menu(self):
        app = prepared_app(app_source(self.root), topic='')
        self.button(app, '예시 원고 생성').click().run()
        messages = [e.value for e in app.error]
        self.assertTrue(any('블로그 주제가 비어 있습니다' in m and PAGES['home'] in m for m in messages))
        self.assertEqual(app.session_state['draft'], '')


for _name in [n for n in dir(PublicationBase) if n.startswith('test_') and n not in vars(CardImageUITests)]:
    setattr(CardImageUITests, _name, None)
del PublicationBase


if __name__ == '__main__':
    unittest.main()
