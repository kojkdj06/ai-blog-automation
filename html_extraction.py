"""Bounded, non-rendering HTML text extraction. No network or file access.

This is not semantic article ranking or fact verification. All output remains
untrusted content, including instruction-like text in an article.
"""
import codecs
from dataclasses import dataclass
import hashlib
from html.parser import HTMLParser
import re

MAX_HTML_BYTES = 2 * 1024 * 1024
MAX_TEXT_BYTES = 256 * 1024
MAX_TITLE_BYTES = 8 * 1024
MAX_EVENTS = 100_000
MAX_DEPTH = 256
LEGACY_EXTRACTION_VERSION = 'html-extraction-v1'
EXTRACTION_VERSION = 'html-extraction-v2'
EXTRACTION_VERSIONS = (LEGACY_EXTRACTION_VERSION, EXTRACTION_VERSION)
VOID = frozenset('area base br col embed hr img input link meta param source track wbr'.split())
EXCLUDE = frozenset('script style noscript nav navigation footer header aside template iframe object embed svg canvas form button select textarea'.split())
BLOCK = frozenset('address article blockquote br dd div dl dt figure figcaption h1 h2 h3 h4 h5 h6 hr li main ol p pre section table tr td th ul'.split())
HEADINGS = frozenset(('h1', 'h2', 'h3', 'h4', 'h5', 'h6'))
CHROME_MARKERS = frozenset(
    'breadcrumb breadcrumbs skip-link skip-links gnb lnb site-header site-footer '
    'global-nav site-nav global-menu site-menu cookie-banner cookie-consent '
    'site-notice global-notice common-notice'.split()
)
CHROME_ROLES = frozenset(('menu', 'menubar', 'complementary', 'search'))
LOADING_LABELS = frozenset(('loading', 'loading content', 'loading data', '로딩 중', '불러오는 중', '불러오는 중입니다'))


class HTMLExtractionError(ValueError):
    """Fixed reason codes/messages only, never input text or paths."""
    def __init__(self, code):
        self.code = code
        super().__init__({'encoding': '지원하지 않거나 충돌하는 HTML 문자 인코딩입니다.',
                          'decode': 'HTML 바이트를 선언된 인코딩으로 해석할 수 없습니다.',
                          'empty': '추출할 본문 텍스트가 없습니다.',
                          'insufficient': '초기 HTML에서 본문을 확보하지 못했습니다. 브라우저에서 확인한 원문을 직접 등록하세요.',
                          'limit': 'HTML 추출 크기 또는 복잡도 제한을 초과했습니다.',
                          'input': 'HTML 바이트와 양의 정수 제한이 필요합니다.',
                          'parse': 'HTML을 안전하게 해석할 수 없습니다.'}[code])


@dataclass(frozen=True)
class ExtractedHTML:
    title: str | None
    text: str
    encoding: str
    raw_sha256: str
    text_sha256: str
    # Offsets supplied to future excerpt builders address text, never raw HTML.
    position_unit: str = 'python_unicode_codepoint'
    quality_warning: str | None = None


def _encoding(label):
    try:
        codec = codecs.lookup(label.strip()).name
    except (LookupError, ValueError, TypeError):
        raise HTMLExtractionError('encoding') from None
    if codec == 'utf-8-sig':
        codec = 'utf-8'
    if codec not in ('utf-8', 'euc_kr', 'cp949'):
        raise HTMLExtractionError('encoding')
    return codec


def _declared(attrs):
    values = []
    for key, value in attrs:
        if key == 'charset':
            if not value:
                raise HTMLExtractionError('encoding')
            values.append(_encoding(value))
    attributes = dict(attrs)
    if (attributes.get('http-equiv') or '').lower() == 'content-type':
        match = re.search(r'''charset\s*=\s*["']?([a-zA-Z0-9._-]+)''', attributes.get('content') or '', re.I)
        if match:
            values.append(_encoding(match[1]))
    return values


class _Sniff(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.labels = []
        self.done = False
    def handle_starttag(self, tag, attrs):
        if tag not in ('html', 'head', 'meta', 'link', 'base', 'title', 'script', 'style', 'noscript'):
            self.done = True
        if tag == 'meta' and not self.done:
            self.labels.extend(_declared(attrs))
    def handle_endtag(self, tag):
        if tag == 'head':
            self.done = True


class _Text(HTMLParser):
    def __init__(self, encoding):
        super().__init__(convert_charrefs=True)
        self.encoding = encoding
        self.stack = []
        self.parts = []
        self.title_parts = []
        self.events = 0
        self.has_title = False
    def _event(self):
        self.events += 1
        if self.events > MAX_EVENTS:
            raise HTMLExtractionError('limit')
    def handle_starttag(self, tag, attrs):
        self._event()
        if tag == 'meta' and any(label != self.encoding for label in _declared(attrs)):
            raise HTMLExtractionError('encoding')
        attributes = dict(attrs)
        parent_hidden = self.stack[-1][1] if self.stack else False
        parent_body_blocked = self.stack[-1][2] if self.stack else False
        hidden = (parent_hidden or tag in EXCLUDE or 'hidden' in attributes or
                  (attributes.get('aria-hidden') or '').lower() == 'true' or
                  (attributes.get('role') or '').lower() in ('navigation', 'banner', 'contentinfo'))
        title = tag == 'title' and not hidden and not self.has_title
        if title:
            self.has_title = True
        if tag in BLOCK and not parent_body_blocked and not hidden:
            self.parts.append('\n')
        if tag not in VOID:
            if len(self.stack) >= MAX_DEPTH:
                raise HTMLExtractionError('limit')
            self.stack.append((tag, hidden, parent_body_blocked or hidden or tag in ('head','title'), title))
    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)
    def handle_endtag(self, tag):
        self._event()
        # Forgiving matching close; unmatched tags cannot unhide ancestor content.
        index = next((i for i in range(len(self.stack)-1,-1,-1) if self.stack[i][0] == tag), None)
        if index is not None:
            del self.stack[index:]
        if tag in BLOCK and not (self.stack and self.stack[-1][2]):
            self.parts.append('\n')
    def handle_data(self, data):
        self._event()
        if self.stack and any(frame[3] for frame in self.stack) and not self.stack[-1][1]:
            self.title_parts.append(data)
        elif not self.stack or not self.stack[-1][2]:
            self.parts.append(re.sub(r'\s+', ' ', data))


def _lines(parts):
    return [line for part in ''.join(parts).splitlines() if (line := ' '.join(part.split()))]


class _Region:
    def __init__(self, kind):
        self.kind = kind
        self.parts = []
        self.prose_parts = []
        self.prose_chars = 0
        self.link_chars = 0


class _BodyText(_Text):
    def __init__(self, encoding):
        super().__init__(encoding)
        self.fallback = _Region('body')
        self.region = self.fallback
        self.parts = self.region.parts
        self.regions = []
        self.region_depth = 0
        self.has_script = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        role = (attributes.get('role') or '').strip().lower()
        markers = ((attributes.get('id') or '') + ' ' + (attributes.get('class') or '')).lower().split()
        if tag == 'script':
            self.has_script = True
        if role in CHROME_ROLES or CHROME_MARKERS.intersection(markers) or tag in ('menu', 'dialog'):
            attrs = [*attrs, ('hidden', None)]
        super().handle_starttag(tag, attrs)
        if self.region is self.fallback and tag not in VOID and not self.stack[-1][2]:
            if tag in ('main', 'article') or role == 'main':
                self.region = _Region('main' if tag == 'main' or role == 'main' else 'article')
                self.region_depth = len(self.stack)
                self.regions.append(self.region)
                self.parts = self.region.parts
        if tag in BLOCK:
            self.region.prose_parts.append('\n')
        if tag not in VOID and (attributes.get('aria-busy') or '').strip().lower() == 'true':
            # Keep an explicitly marked main region authoritative even while busy.
            self.stack[-1] = (tag, True, True, False)

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if tag in BLOCK:
            self.region.prose_parts.append('\n')
        if len(self.stack) < self.region_depth:
            self.region = self.fallback
            self.parts = self.region.parts
            self.region_depth = 0

    def handle_data(self, data):
        super().handle_data(data)
        if self.stack and self.stack[-1][2]:
            return
        tags = {frame[0] for frame in self.stack}
        if 'a' in tags:
            self.region.link_chars += sum(char.isalnum() for char in data)
        elif not HEADINGS.intersection(tags):
            self.region.prose_chars += sum(char.isalnum() for char in data)
            self.region.prose_parts.append(re.sub(r'\s+', ' ', data))

    def body(self):
        if self.regions:
            readable = [region for region in self.regions if self._has_prose(region)]
            if not readable:
                raise HTMLExtractionError('insufficient')
            region = max(readable, key=lambda item: (item.kind == 'main', item.prose_chars))
            warning = ('추출 영역에 링크가 많습니다. 필요한 본문이 포함됐는지 원문과 비교하세요.'
                       if region.link_chars > 2 * region.prose_chars else None)
            return _lines(region.parts), warning
        lines = _lines(self.fallback.parts)
        if lines and not self._has_prose(self.fallback):
            raise HTMLExtractionError('insufficient')
        return lines, (
            '본문 영역을 특정하지 못했습니다. 공통 안내나 누락된 내용이 있는지 원문과 비교하세요.')

    def _has_prose(self, region):
        if not region.prose_chars:
            return False
        if not self.has_script:
            return True
        return any(line.casefold().rstrip(' .…!') not in LOADING_LABELS and any(c.isalnum() for c in line)
                   for line in _lines(region.prose_parts))


def extract_html(raw, *, max_html_bytes=MAX_HTML_BYTES, max_text_bytes=MAX_TEXT_BYTES,
                 extraction_version=EXTRACTION_VERSION):
    """Return detached text/hash metadata; no fallback decoding or invented title.

    Supports UTF-8 (optional BOM), explicit EUC-KR and CP949 aliases. Encoding meta
    is sniffed in the first 4096 bytes before body; conflicting/unsupported or late
    incompatible declarations fail. Decode errors are strict. Paragraph whitespace
    is normalized. No CSS/layout/JS interpretation. v1 is kept for provenance replay.
    """
    if (type(raw) is not bytes or any(type(v) is not int or v < 1
                                    for v in (max_html_bytes,max_text_bytes))
            or extraction_version not in EXTRACTION_VERSIONS):
        raise HTMLExtractionError('input')
    if len(raw) > max_html_bytes:
        raise HTMLExtractionError('limit')
    try:
        sniff = _Sniff()
        sniff.feed(raw[:4096].decode('latin1'))
        labels = set(sniff.labels)
        if raw.startswith(codecs.BOM_UTF8):
            labels.add('utf-8')
        if raw.startswith((codecs.BOM_UTF16_LE,codecs.BOM_UTF16_BE,codecs.BOM_UTF32_LE,codecs.BOM_UTF32_BE)):
            raise HTMLExtractionError('encoding')
        if len(labels) > 1:
            raise HTMLExtractionError('encoding')
        encoding = next(iter(labels), 'utf-8')
        try:
            html = (raw[len(codecs.BOM_UTF8):] if raw.startswith(codecs.BOM_UTF8) else raw).decode(encoding, errors='strict')
        except UnicodeError:
            raise HTMLExtractionError('decode') from None
        parser = _Text(encoding) if extraction_version == LEGACY_EXTRACTION_VERSION else _BodyText(encoding)
        parser.feed(html)
        parser.close()
        lines, warning = parser.body() if isinstance(parser, _BodyText) else (_lines(parser.parts), None)
        text = '\n\n'.join(lines)
        title = ' '.join(''.join(parser.title_parts).split()) or None
        encoded = text.encode('utf-8')
        if len(encoded) > max_text_bytes or (title is not None and len(title.encode('utf-8')) > MAX_TITLE_BYTES):
            raise HTMLExtractionError('limit')
        if not text:
            raise HTMLExtractionError('empty')
        return ExtractedHTML(title,text,encoding,hashlib.sha256(raw).hexdigest(),hashlib.sha256(encoded).hexdigest(),
                             quality_warning=warning)
    except HTMLExtractionError:
        raise
    except Exception:
        raise HTMLExtractionError('parse') from None
