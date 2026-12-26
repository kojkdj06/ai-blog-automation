"""Batch web collection: several URLs in order, each tried once, registered as unverified sources.

Reuses web_import.collect_preview (same network rules, raw-file archive and provenance sidecar).
Adds automatic publisher/date metadata and a noise-trimmed copy of the text. The original extracted
text and its hashes are stored unchanged; the trimmed copy is a separate row field. No retries.
"""
from datetime import date
from html.parser import HTMLParser
import re
from urllib.parse import urlsplit

from html_extraction import HTMLExtractionError, extract_html
from manual_sources import make_source
from site_notice import body_short, is_page_control, is_site_notice
from source_provenance import ProvenanceError, save_provenance
from web_import import WebImportError, collect_preview

MAX_URLS = 8
MAX_TITLE = 200
MAX_PUBLISHER = 100

# Longest matching domain suffix wins. Only well-known public institutions.
PUBLISHERS = {
    'mois.go.kr': '행정안전부',
    'korea.kr': '정책브리핑(대한민국 정책포털)',
    'seoul.go.kr': '서울특별시',
    'eiec.kdi.re.kr': 'KDI 경제정보센터',
    'kdi.re.kr': 'KDI 한국개발연구원',
    'moef.go.kr': '기획재정부',
    'mohw.go.kr': '보건복지부',
    'molit.go.kr': '국토교통부',
    'moel.go.kr': '고용노동부',
    'msit.go.kr': '과학기술정보통신부',
    'mss.go.kr': '중소벤처기업부',
    'fsc.go.kr': '금융위원회',
    'fss.or.kr': '금융감독원',
    'kinfa.or.kr': '서민금융진흥원',
    'nts.go.kr': '국세청',
    'nps.or.kr': '국민연금공단',
    'bokjiro.go.kr': '복지로',
    'gov.kr': '정부24',
    'bok.or.kr': '한국은행',
    'wikipedia.org': '위키백과',
}

PUBLISHED_KEYS = ('article:published_time', 'og:article:published_time', 'datepublished', 'dc.date.issued',
                  'dc.date', 'pubdate', 'publishdate', 'article:published')
_DATE = re.compile(r'(?<!\d)((?:19|20)\d{2})\s*[.\-/]\s*(\d{1,2})\s*[.\-/]\s*(\d{1,2})(?!\d)')
_NOISE = re.compile(
    r'^(?:loading\.*|로딩\s*중\.*|공유(?:하기)?|sns\s*공유.*|페이스북|트위터|카카오(?:톡|스토리)?|밴드|url\s*복사|링크\s*복사'
    r'|인쇄|프린트|글자\s*크기.*|글자\s*(?:확대|축소)|본문\s*바로가기|메뉴(?:\s*(?:바로가기|열기|닫기))?|전체\s*메뉴'
    r'|목록|목록으로|맨\s*위로|top|스크랩|좋아요|이전|다음|닫기|검색|로그인|회원가입|사이트맵|home|홈)$', re.I)


class WebBatchError(ValueError):
    pass


def parse_urls(text):
    """One URL per line (blank lines and repeats ignored). More than MAX_URLS is rejected, not truncated."""
    urls = list(dict.fromkeys(line.strip() for line in str(text).splitlines() if line.strip()))
    if not urls:
        raise WebBatchError('수집할 URL을 한 줄에 하나씩 입력하세요.')
    if len(urls) > MAX_URLS:
        raise WebBatchError(f'한 번에 최대 {MAX_URLS}개까지 수집할 수 있습니다. 현재 {len(urls)}개입니다.')
    return urls


class _Meta(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.values = {}

    def handle_starttag(self, tag, attrs):
        if tag != 'meta':
            return
        attrs = {key.lower(): value for key, value in attrs if value is not None}
        name = (attrs.get('property') or attrs.get('name') or attrs.get('itemprop') or '').strip().lower()
        content = (attrs.get('content') or '').strip()
        if name and content:
            self.values.setdefault(name, content)

    handle_startendtag = handle_starttag


def read_meta(raw, encoding='utf-8'):
    """First value of each <meta property|name|itemprop> in the document head region."""
    try:
        parser = _Meta()
        parser.feed(raw[:200_000].decode(encoding, errors='replace'))
        return parser.values
    except Exception:
        return {}


def _clean_name(value):
    value = ' '.join(str(value).split())
    if not value or len(value) > MAX_PUBLISHER or any(ord(c) < 32 for c in value):
        return ''
    return value


def publisher_for(meta, url):
    """og:site_name, then the institution table, then the plain domain."""
    name = _clean_name(meta.get('og:site_name', ''))
    if name:
        return name
    host = (urlsplit(url).hostname or '').lower().rstrip('.')
    for domain in sorted(PUBLISHERS, key=len, reverse=True):
        if host == domain or host.endswith('.' + domain):
            return PUBLISHERS[domain]
    return host[4:] if host.startswith('www.') else host


def _valid_date(year, month, day):
    try:
        return date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return ''


def published_for(meta, text):
    """(YYYY-MM-DD, basis). basis is 'meta', 'body_estimate' (first date pattern in the body) or ''."""
    for key in PUBLISHED_KEYS:
        found = _DATE.search(meta.get(key, '')) or re.match(r'(\d{4})(\d{2})(\d{2})', meta.get(key, ''))
        if found:
            iso = _valid_date(*found.groups())
            if iso:
                return iso, 'meta'
    for found in _DATE.finditer(text):
        iso = _valid_date(*found.groups())
        if iso:
            return iso, 'body_estimate'
    return '', ''


_QUOTES = str.maketrans('‘’‚‛“”„‟', "''''" + '""""')


def _norm(value):
    # Compare curly and straight quotes alike: a page title may use ‘’ while the body heading uses '.
    return ' '.join(value.translate(_QUOTES).split()).casefold()


_SITE_SUFFIX = re.compile(r'\s+(?:-|–|—|<)\s+|\s+\|\s*')
MIN_TITLE = 8      # shortest title left after cutting a site suffix
MIN_HEADING = 4    # shortest title worth searching for in the body


def site_title(title):
    """Title without the trailing site/section part (" - 보도자료", " | 사이트", " < 분류"). Kept whole when the
    remainder would be too short to be a title."""
    title = ' '.join(str(title or '').split())
    head = _SITE_SUFFIX.split(title, maxsplit=1)[0].strip()
    return head if len(head) >= MIN_TITLE else title


# Paragraphs that start the page footer: after the article body, copyright/comment/related-article blocks.
_TAIL = re.compile(
    r'^(?:목록보기|관련\s*주제\s*자료|이전\s*다음\s*기사|이전다음기사|이전\s*글|다음\s*글|관련\s*기사|추천하기\s*\d*|스크랩\s*열기'
    r'|[“"]?이\s*자료는\s.{0,50}전재|이\s*자료는\s*텍스트에\s*한하여|<\s*자료출처\s*=|본\s*저작물은\s.{0,10}공공누리'
    r'|저작권\s*정책|공공누리\s*(?:유형|담당자)|댓글은\s*자유롭게|댓글\s*운영|게시물\s*운영원칙|정책브리핑\s*게시물'
    r'|(?:copyright|ⓒ|©)\b|무단\s*(?:전재|복제)|(?:뉴스레터\s*구독|기사\s*공유|sns\s*공유)\s*$)', re.I)
_HEAD_NOISE = re.compile(
    r'^(?:뉴스레터\s*구독|말하기\s*속도|본문\s*듣기.*|글자\s*크기\s*설정|첨부\s*파일|.{0,300}바로\s*보기|최신\s*자료|스크랩\s*열기|x|네이버\s*(?:블로그|blog)|메일\s*전송|소스\s*복사)$', re.I)


def _heading_index(paragraphs, key):
    """First paragraph that is the title line itself (not a sentence that merely mentions it), early in the text."""
    if len(key) < MIN_HEADING:
        return None
    total = sum(len(p) + 2 for p in paragraphs)
    offset = 0
    for index, paragraph in enumerate(paragraphs):
        if offset > 0.8 * total:
            break
        norm = _norm(paragraph)
        if norm.startswith(key) and len(norm) <= len(key) + 40:
            return index
        offset += len(paragraph) + 2
    return None


def clean_text(title, text):
    """Drop menu/share/"Loading..." noise before the article and footer blocks after it; '' means "no trimmed copy".

    Rules (paragraphs are separated by blank lines; only whole paragraphs are removed, so the result is
    always made of original lines): (1) start at the title line (title without its site suffix); without
    a title line, drop leading noise or very short paragraphs; (2) drop standalone noise words among the first
    paragraphs; (3) cut at the first footer marker (copyright, related articles, comment policy) once some body
    has been kept; (4) drop short site-notice paragraphs anywhere (site_notice.is_site_notice). A result that
    would leave almost nothing is refused.
    """
    paragraphs = text.split('\n\n')
    start = 0
    key = _norm(site_title(title))
    found = _heading_index(paragraphs, key) if key else None
    if found is not None:
        start = found
    else:
        while (start < min(len(paragraphs), 30) and len(paragraphs[start].strip()) < 30
               and (_NOISE.match(paragraphs[start].strip()) or len(paragraphs[start].strip()) <= 12)):
            start += 1
    kept = paragraphs[start:]
    noise = lambda line: (_NOISE.match(line) or (found is not None and _HEAD_NOISE.match(line))
                          or (is_page_control(line) and not _TAIL.match(line)))  # "목록보기" is the footer marker for (3)
    head = [p for p in kept[:15] if not noise(p.strip())]
    kept = head + kept[15:]
    size = 0
    for index, paragraph in enumerate(kept):
        if size >= 100 and _TAIL.match(paragraph.strip()):
            kept = kept[:index]
            break
        size += len(paragraph)
    # (4) Site notices anywhere in the body (e.g. a hidden "참고용으로만 이용" popup). Never the title line.
    kept = [p for index, p in enumerate(kept) if (found is not None and index == 0) or not is_site_notice(p)]
    result = '\n\n'.join(kept).strip()
    if not result or result == text.strip() or len(result) < min(200, 0.3 * len(text)):
        return ''
    return result


def _display_date(item):
    return item['published_at'] + (' (추정)' if item['basis'] == 'body_estimate' and item['published_at'] else '')


def table(items):
    """Rows for the result table: status, title, publisher, date, characters, reason."""
    return [{'결과': item['status'], '제목': item['title'] or item['url'], '출처': item['publisher'],
             '발행일': _display_date(item), '글자 수': f"{item['chars']:,}" if item['chars'] else '', '사유': item['reason']} for item in items]


SHORT_STATUS = '등록(본문 부족)'
SHORT_REASON = ('사이트 메뉴·안내 문구만 수집되고 본문이 거의 없습니다. 원고 생성 자동 선택에서 빠집니다'
                '(직접 선택은 가능). 본문이 보이는 다른 주소를 찾아 보세요.')


def _collect_note(text, trimmed):
    """Reason column for a registered row: body shortage first, then how many site notices were left out."""
    notes = []
    if body_short(trimmed or text):
        notes.append(SHORT_REASON)
    kept = set(trimmed.split('\n\n')) if trimmed else None
    dropped = sum(1 for p in text.split('\n\n') if is_site_notice(p) and p not in kept) if kept else 0
    if dropped:
        notes.append(f'사이트 안내 문구 {dropped}개 문단은 원고 생성에 쓰지 않습니다(원문 보관은 그대로).')
    return ' '.join(notes)


def collect_batch(urls, root, *, existing=(), collect=None):
    """Collect each URL once, in order. Returns (items, new_rows); failures are skipped with a reason."""
    collect = collect or collect_preview
    seen = {row['url'] for row in existing if row.get('url')}
    items, rows = [], []
    for url in urls:
        item = dict(url=url, status='실패', title='', publisher='', published_at='', basis='', chars=0, reason='')
        items.append(item)
        try:
            preview = collect(url, root, enabled=True)
            if preview.final_url in seen:
                item.update(status='건너뜀', title=preview.title or '', reason='이미 등록된 자료입니다.')
                continue
            with open(preview.storage_path, "rb") as stored:
                raw = stored.read()
            meta = read_meta(raw, extract_html(raw).encoding)
            title = site_title(preview.title)[:MAX_TITLE]
            publisher = publisher_for(meta, preview.final_url)
            published_at, basis = published_for(meta, preview.text)
            trimmed = clean_text(title, preview.text)
            if not title:
                title = (publisher + ' 웹 자료')[:MAX_TITLE]
            row = make_source(title, publisher, url=preview.final_url, published_at=published_at,
                              text=preview.text, clean_text=trimmed, published_basis=basis)
            row['source_id'] = preview.source_id
            save_provenance(root, preview, row)
        except WebImportError as error:
            item['reason'] = str(error)
        except (HTMLExtractionError, ProvenanceError, OSError):
            item['reason'] = '원본 보관·출처 기록을 확인하지 못했습니다. 저장 위치를 확인하세요.'
        except ValueError:
            item['reason'] = '자료 형식을 확인하지 못했습니다(제목·출처·본문 길이).'
        except Exception:
            item['reason'] = '수집 처리 중 오류가 발생했습니다.'
        else:
            seen.add(row['url'])
            rows.append(row)
            status = SHORT_STATUS if body_short(trimmed or preview.text) else '등록(미검증)'
            item.update(status=status, title=title, publisher=publisher, published_at=published_at, basis=basis,
                        chars=len(preview.text), reason=_collect_note(preview.text, trimmed))
    return items, rows

