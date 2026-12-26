"""Site notices and body-shortage check for collected web text. Pure text rules: no network, no files.

- Site notices: short standalone paragraphs that describe the website itself (e.g. "신구법 비교는 시스템으로 자동
  생성한 것으로 참고용으로만 이용하시기 바라며 …"), not the topic. The trimmed copy (web_batch.clean_text) drops
  them as whole paragraphs, so it stays a subset of the original lines.
- Body shortage: a page whose text is only menus, buttons and site notices (the body is loaded later by script).
  Such a row is still registered, but it is left out of the automatic generation selection; the user can still
  choose it by hand. Computed from the row each time; nothing new is stored.
"""
import re

MAX_NOTICE_CHARS = 200   # only short standalone paragraphs can be a site notice
MIN_BODY_PARAGRAPH = 40  # shorter paragraphs are menu items, buttons or labels
MIN_BODY_CHARS = 300     # less real text than this: "본문 부족"

_NOTICE = re.compile(
    r'참고용으로만\s*(?:이용|활용|사용|참고)'
    r'|(?:시스템|프로그램|기계)(?:으로|에\s*의해|을\s*통해)\s*자동\s*(?:으로\s*)?(?:생성|변환|번역)'
    r'|자동\s*(?:번역|생성|변환)(?:된|한|되어|되었으므로)\s*.{0,40}(?:정확하지|차이가\s*있|다를\s*수|오류가\s*있)'
    r'|정확한\s*.{0,20}확인은\s*.{0,80}(?:확인해\s*주|확인하시기|확인하여\s*주|참고하시기|참조하시기)'
    r'|(?:이|본)\s*(?:페이지|화면)(?:에서|의)\s*제공하는\s*정보에\s*(?:대해|만족)'
    r'|(?:페이지|콘텐츠)\s*만족도|만족도\s*(?:조사|평가)\s*(?:하기|참여)'
    r'|(?:콘텐츠|페이지|자료)\s*(?:관리\s*)?담당(?:자|부서)\s*[:：]'
    r'|최종\s*(?:수정|업데이트)\s*일\s*[:：]'
    r'|(?:브라우저|해상도)에\s*최적화|최적화(?:되어|된)\s*.{0,20}(?:브라우저|해상도)'
    r'|자바\s*스크립트(?:를|가)\s*.{0,20}(?:사용|활성화|지원)')


def is_site_notice(paragraph):
    """A short standalone paragraph that talks about the website, not the topic."""
    text = ' '.join(str(paragraph).split())
    return bool(text) and len(text) <= MAX_NOTICE_CHARS and bool(_NOTICE.search(text))


_CONTROL_WORD = re.compile(r'(?:인쇄(?:하기)?|프린트(?:하기)?|목록(?:보기|으로)?|공유(?:하기)?|스크랩(?:하기)?|글자크기|확대|축소|이전|다음)$')


def is_page_control(paragraph):
    """A line made only of page buttons, e.g. "인쇄하기 목록"."""
    words = str(paragraph).split()
    return bool(words) and all(_CONTROL_WORD.match(word) for word in words)


def body_chars(text):
    """Characters in paragraphs long enough to be body text, site notices excluded."""
    total = 0
    for paragraph in str(text).split('\n\n'):
        line = ' '.join(paragraph.split())
        if len(line) >= MIN_BODY_PARAGRAPH and not is_site_notice(line):
            total += len(line)
    return total


def body_short(text):
    return body_chars(text) < MIN_BODY_CHARS


def row_body_short(row):
    """For a registered source row: the text the model would see (trimmed copy first)."""
    return body_short(row.get('clean_text') or row.get('text') or '')
