"""대표 이미지(제목 카드) PNG를 이 PC 안에서 만든다. 네트워크·파일 쓰기 없음.

카드에는 검수한 제목과 고정 문구(블로그 이름·작성 기준일)만 넣는다. 본문 수치·사진·로고는 넣지 않는다.
"""
from datetime import date
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import re

from PIL import Image, ImageDraw, ImageFont

SIZE = (1200, 630)
BLOG_NAME = 'KOJ AI Portfolio'
FONT_PATH = Path(__file__).resolve().parent / 'fonts' / 'NotoSansKR-Bold.otf'
MARGIN = 90
MAX_LINES = 3
TITLE_SIZES = range(80, 43, -4)
SUBTITLE_SIZE = 46
SUBTITLE_GAP = 14
_DASH = re.compile(r'\s+[—–-]\s+')  # '제목 — 부제'
LINE_HEIGHT = 1.35
FOOTER_SIZE = 32
TOP, BOTTOM = (30, 58, 138), (37, 99, 235)  # 앱 테마의 파랑 두 색


class CardImageError(ValueError):
    pass


@lru_cache(maxsize=16)
def _font(path, size):
    try:
        return ImageFont.truetype(str(path), size, layout_engine=ImageFont.Layout.BASIC)
    except OSError:
        raise CardImageError('대표 이미지용 글꼴 파일(fonts 폴더)을 열 수 없습니다.') from None


def _check_glyphs(text, font):
    """글꼴에 없는 글자는 네모로 깨지므로 만들지 않고 알려 준다."""
    def shape(char):
        mask = font.getmask(char)
        return mask.size, bytes(mask)
    missing = shape('\U0010ffff')
    broken = [char for char in dict.fromkeys(text) if not char.isspace() and shape(char) == missing]
    if broken:
        raise CardImageError('글꼴에 없는 글자가 제목에 있어 만들지 않았습니다: ' + ' '.join(broken[:10]))


def _wrap(words, font, width):
    """띄어쓰기에서만 줄을 바꾼다. 한 어절이 폭을 넘으면 None."""
    lines = []
    for word in words:
        if font.getlength(word) > width:
            return None
        if lines and font.getlength(lines[-1] + ' ' + word) <= width:
            lines[-1] += ' ' + word
        else:
            lines.append(word)
    return lines


def _balanced(words, font, width):
    """줄 수는 그대로 두고 줄 길이를 고르게 해 마지막 줄에 한 단어만 남는 것을 줄인다."""
    best = _wrap(words, font, width)
    if best:
        for narrower in range(width - 20, width // 3, -20):
            lines = _wrap(words, font, narrower)
            if not lines or len(lines) > len(best):
                break
            best = lines
    return best


def _with_subtitle(title, path, width):
    """'제목 — 부제'이면 제목은 큰 글자 2줄, 부제는 작은 글자 2줄 이내로 나눈다. 안 되면 None."""
    parts = _DASH.split(title.strip(), maxsplit=1)
    if len(parts) != 2 or not all(part.strip() for part in parts):
        return None
    size = TITLE_SIZES[0]
    main = _balanced(parts[0].split(), _font(path, size), width)
    small = _balanced(parts[1].split(), _font(path, SUBTITLE_SIZE), width)
    return (size, main, small) if main and small and len(main) <= 2 and len(small) <= 2 else None


def layout(title, font_path=None):
    """(제목 글자 크기, 제목 줄, 부제 줄). 제목이 3줄에 들어갈 때까지 글자를 줄이고, 그래도 넘치면 만들지 않는다."""
    words = title.split() if type(title) is str else []
    if not words:
        raise CardImageError('대표 이미지에 넣을 제목이 없습니다. 원고 제목을 확인하세요.')
    path = font_path or FONT_PATH
    _check_glyphs(''.join(words), _font(path, TITLE_SIZES[-1]))
    width = SIZE[0] - 2 * MARGIN
    split = _with_subtitle(title, path, width)
    if split:
        return split
    for size in TITLE_SIZES:
        lines = _balanced(words, _font(path, size), width)
        if lines and len(lines) <= MAX_LINES:
            return size, lines, []
    raise CardImageError('제목이 길어 카드 3줄에 들어가지 않습니다. 원고 제목을 줄인 뒤 다시 만드세요.')


def build(title, day, font_path=None):
    """1200×630 PNG 바이트. 같은 입력이면 같은 결과."""
    if type(day) is not date:
        raise CardImageError('작성 기준일이 올바르지 않습니다.')
    path = font_path or FONT_PATH
    size, lines, small = layout(title, path)
    width, height = SIZE
    column = Image.new('RGB', (1, height))
    for y in range(height):
        column.putpixel((0, y), tuple(a + (b - a) * y // (height - 1) for a, b in zip(TOP, BOTTOM)))
    image = column.resize(SIZE)
    draw = ImageDraw.Draw(image)
    step = round(size * LINE_HEIGHT)
    footer_y = height - 95
    small_step = round(SUBTITLE_SIZE * LINE_HEIGHT)
    small_top = step * len(lines) + SUBTITLE_GAP
    block = small_top + small_step * len(small) if small else step * len(lines)
    top = 60 + (footer_y - 40 - 60 - block) // 2
    draw.rectangle((MARGIN - 34, top + 8, MARGIN - 24, top + block - 8), fill=(147, 197, 253))
    for index, line in enumerate(lines):
        draw.text((MARGIN, top + step * index + step // 2), line, font=_font(path, size), fill='white', anchor='lm')
    for index, line in enumerate(small):
        draw.text((MARGIN, top + small_top + small_step * index + small_step // 2), line,
                  font=_font(path, SUBTITLE_SIZE), fill=(191, 219, 254), anchor='lm')
    draw.line((MARGIN, footer_y - 36, width - MARGIN, footer_y - 36), fill=(147, 197, 253), width=2)
    draw.text((MARGIN, footer_y + 10), f'{BLOG_NAME} · 작성 기준일 {day:%Y.%m.%d}', font=_font(path, FOOTER_SIZE),
              fill=(219, 234, 254), anchor='lm')
    output = BytesIO()
    image.save(output, format='PNG')
    return output.getvalue()
