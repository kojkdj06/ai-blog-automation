"""Publication copy of a final-reviewed draft: headings, short paragraphs, numbered citations, source list.

Pure, local text transformation. It never edits the draft, registered sources or evidence records,
never fetches anything and never sends data. The copy only rearranges sentences that already exist in
the draft (summary box, paragraphs) and quotes numbers that already appear in it (comparison table).
HTML is simple Blogger-safe markup with a few inline styles; every text is escaped.
The Blogger private draft (blogger_draft) sends exactly this copy, so both ways of posting look the same.
"""
from dataclasses import dataclass
from datetime import date, datetime
from html import escape
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from case_evidence import split_inline_heading

MARKER = re.compile(r'\[자료 ID: ([^\]\r\n]+)\]')
_MARKER_SPELLINGS = re.compile(r'\[\s*자료\s*ID\s*[:：]\s*([^\]\r\n]+?)\s*\]', re.I)
_MARKER_LIST = re.compile(r'(\[자료 ID: [^\]\r\n]+\])\s*[,;·]\s*(?=\[자료 ID: )')
_MARKERS_IN_BRACKETS = re.compile(r'\(\s*((?:\[자료 ID: [^\]\r\n]+\]\s*)+)\)')
_UNREAD_MARKER = re.compile(r'(?:\[\s*자료\s*ID|자료\s*ID\s*[:：]).{0,20}', re.S | re.I)
NOTICE_SUPPORT = '신청·이용 전 공식 자료를 확인하세요.'
NOTICE_GENERAL = '자세한 내용은 아래 공식 자료를 확인하세요.'
NOTICE = NOTICE_SUPPORT  # kept for older callers
PARAGRAPH_SENTENCES = 3
SUMMARY_LINES = 3
MAX_URL_CHARS = 4096

# A post is a support/application post only when it talks about applying for something.
SUPPORT_WORDS = re.compile(r'신청|접수|지원금|지원 ?사업|지원 대상|보조금|바우처|모집')

# Republishing pages: show the original agency named near the start of the body.
REPUBLISHERS = {'korea.kr': '정책브리핑', 'eiec.kdi.re.kr': 'KDI 경제교육·정보센터'}
AGENCY = (r'[가-힣]{2,12}(?:부|처|청|위원회|공단|진흥원|연구원|특별시|광역시|특별자치시|특별자치도)')
_DATED_AGENCY = re.compile(r'\d{4}\s*[.\-]\s*\d{1,2}\s*[.\-]\s*\d{1,2}\.?\s+(' + AGENCY + r')(?![가-힣])')
_SOURCE_AGENCY = re.compile(r'(?:출처|제공|자료)\s*[:：]\s*(' + AGENCY + r')(?![가-힣])')
_LEADING_AGENCY = re.compile(r'(?<![가-힣])(' + AGENCY + r')\s*\((?:장관|청장|처장|위원장|원장|이사장|시장)')
_HEAD_CHARS = 3000

_SENTENCE = re.compile(r'\S.*?(?:[.!?](?:\s*\[자료 ID: [^\]\r\n]+\])*(?=\s|$)|$)', re.S)
_UNIT = r'(?:%|퍼센트|억\s?원|만\s?원|천\s?원|원|명|건|개월|개|곳|배|시간|분|초|일|주|년|점|회|대|톤|㎡|km|kg)'
_QUALIFIER = r'(?:\s?(?:내외|수준|이상|이하|가량|정도|약))?'
_NUMBER = (r'(?:약\s?)?\d[\d,]*(?:\.\d+)?(?:\s?~\s?\d[\d,]*(?:\.\d+)?)?\s?' + _UNIT + r'?' + _QUALIFIER)
_PAIR = re.compile(r'(' + _NUMBER + r')\s?에서\s+(' + _NUMBER + r')\s?(?:으)?로')
_LABEL_END = re.compile(r'(에서는|에는|에서|에|은|는|이|가)$')
_LEAD_WORDS = {'또한', '그리고', '특히', '한편', '구체적으로', '이를', '통해'}


class PublicationError(ValueError):
    pass


@dataclass(frozen=True)
class Publication:
    title: str
    text: str
    html: str
    sources: tuple  # ((number, source_id), ...) in order of first appearance
    base_date: str


def today():
    return datetime.now(ZoneInfo('Asia/Seoul')).date()


def republisher_attribution(row):
    """"행정안전부 보도자료(정책브리핑)" for a republishing page, or '' when the original agency is not found."""
    url = row.get('url') or ''
    host = urlsplit(url).hostname.lower() if safe_link(url) else ''
    site = next((name for domain, name in REPUBLISHERS.items() if host == domain or host.endswith('.' + domain)), '')
    if not site:
        return ''
    head = str(row.get('text') or '')[:_HEAD_CHARS]
    found = (_DATED_AGENCY.search(head) or _SOURCE_AGENCY.search(head) or _LEADING_AGENCY.search(head))
    if not found:
        return ''
    kind = ' 보도자료' if '보도자료' in head or 'pressRelease' in url else ''
    return f'{found.group(1)}{kind}({site})'


def citation(row):
    """What the source list shows about one registered source. Its collected text is read here only to name the
    original agency of a republishing page and is not passed on."""
    return dict(source_id=row['source_id'], title=row['title'],
                publisher=republisher_attribution(row) or row.get('publisher') or '', url=row.get('url') or '')


def safe_link(url):
    """Only an http(s) address without credentials, spaces or control characters becomes a link."""
    try:
        parts = urlsplit(url)
        parts.port
    except ValueError:
        return False
    return (len(url) <= MAX_URL_CHARS and parts.scheme in ('https', 'http') and bool(parts.hostname)
            and not parts.username and not parts.password and '\\' not in url
            and not any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url))


def _label(row):
    return ' · '.join(part for part in (row['title'], row['publisher']) if part)


def _is_support_post(title, text, cited):
    haystack = ' '.join([title, text] + [row['title'] for row in cited])
    return bool(SUPPORT_WORDS.search(title)) or len(SUPPORT_WORDS.findall(haystack)) >= 2


def notice_for(title, draft, cited):
    """Closing sentence by post type: application wording only for support/application posts."""
    return NOTICE_SUPPORT if _is_support_post(title, MARKER.sub('', draft), cited) else NOTICE_GENERAL


def _cited_ids(text):
    return [part.strip() for found in MARKER.findall(text) for part in re.split(r'[,;]', found) if part.strip()]


def _only_citations(text):
    return bool(MARKER.search(text)) and not re.search(r'\w', MARKER.sub('', text))


def _blocks(draft):
    """[('h', heading) | ('p', text)] in order. Inline " ## 제목 " patterns without line breaks become headings.

    A line with nothing but citations belongs to the block before it."""
    blocks = []
    for line in draft.replace('\r\n', '\n').replace('\r', '\n').split('\n'):
        line = ' '.join(line.split())
        if not line:
            continue
        for piece in re.split(r'(?:^|\s|(?<=\]))(?=## )', line):
            if not piece:
                continue
            if _only_citations(piece):
                if blocks:
                    kind, content = blocks[-1]
                    blocks[-1] = (kind, content + ' ' + ''.join(found.group(0) for found in MARKER.finditer(piece)))
                continue  # nothing before it: build() refuses the draft
            if not piece.startswith('## '):
                blocks.append(('p', piece))
                continue
            heading, rest = split_inline_heading(piece)
            if not heading:
                body = piece[3:].strip()
                # no safe split point: a line without sentence punctuation is the heading itself
                if not re.search(r'[.!?]', MARKER.sub('', body)):
                    heading, rest = body, ''
                else:
                    heading, rest = '', body
            if heading:
                blocks.append(('h', heading.strip()))
            if rest.strip():
                blocks.append(('p', rest.strip()))
    return blocks


def _sentences(paragraph):
    """[(text without markers, [source ids])] for one block of prose."""
    result, early = [], []
    for match in _SENTENCE.finditer(paragraph):
        raw = match.group(0)
        ids = _cited_ids(raw)
        if _only_citations(raw):  # e.g. "문장입니다. ([자료 ID: …])"
            (result[-1][1] if result else early).extend(ids)
            continue
        text = re.sub(r'\s+([.!?])', lambda found: found.group(1), ' '.join(MARKER.sub('', raw).split()))
        if text:
            result.append((text, early + ids))
            early = []
    return result


def _groups(sentences):
    """Chunks of 2–3 sentences (a single sentence stays alone)."""
    count = len(sentences)
    if count <= PARAGRAPH_SENTENCES:
        return [sentences]
    sizes = []
    left = count
    while left > 0:
        if left == 4:
            sizes += [2, 2]
            break
        take = PARAGRAPH_SENTENCES if left != 1 else 1
        sizes.append(take)
        left -= take
    if sizes[-1] == 1:  # 3k+1 handled above; defensive
        sizes[-2:] = [sizes[-2] + 1]
    groups, index = [], 0
    for size in sizes:
        groups.append(sentences[index:index + size])
        index += size
    return groups


def _mark(ids, numbers):
    marks = []
    for source_id in ids:
        number = numbers[source_id]
        if f'[{number}]' not in marks:
            marks.append(f'[{number}]')
    return ''.join(marks)


# 앞 문장을 받아야 뜻이 통하는 시작말: 요약에 홀로 서면 무엇을 말하는지 알 수 없다.
_DANGLING = re.compile(r'^(?:이번|이를|이는|이에|이와|이러한|이런|이같은|이 같은|이로써|이로 인해|이 [가-힣]|그 [가-힣]|그러나|그리고|해당 |또한|특히|아울러|한편|다만)')


def _dangling(text):
    return bool(_DANGLING.match(text.strip()))


def _summary_sentences(structure, numbers):
    """Up to three existing sentences (verbatim, with their own citation numbers), one per section first."""
    chosen, seen_sections, pool = [], set(), []
    section = 0
    for kind, content in structure:
        if kind == 'h':
            section += 1
            continue
        for text, ids in content:
            if 25 <= len(text) <= 140 and ids:
                pool.append((section, text, tuple(ids)))
    # Per section, sentences with numbers first (document order within each group). Round 1 takes one from
    # every section; later rounds add more, again preferring sentences with numbers.
    by_section = {}
    for entry in pool:
        by_section.setdefault(entry[0], []).append(entry)
    # 앞 문장에 기대는 문장('이번 안내서에서는…')은 뒤로: 같은 절의 홀로 서는 문장을 먼저 고른다.
    queues = {key: sorted(items, key=lambda item: (_dangling(item[1]),
                                                   not any(char.isdigit() for char in item[1])))
              for key, items in by_section.items()}
    for key in sorted(queues):
        if queues[key] and len(chosen) < SUMMARY_LINES:
            chosen.append(queues[key].pop(0))
    while len(chosen) < SUMMARY_LINES and any(queues.values()):
        best = min((key for key in queues if queues[key]),
                   key=lambda key: (_dangling(queues[key][0][1]),
                                    not any(char.isdigit() for char in queues[key][0][1]), key))
        chosen.append(queues[best].pop(0))
    if len(chosen) < SUMMARY_LINES:
        return []
    chosen = chosen[:SUMMARY_LINES]
    order = {entry: index for index, entry in enumerate(pool)}
    chosen.sort(key=order.__getitem__)
    return [text + (' ' + _mark(ids, numbers) if _mark(ids, numbers) else '') for _, text, ids in chosen]


def comparison_rows(text):
    """[(label, before, after)] for "A에서 B로" number pairs in `text`; at least two or nothing."""
    rows = _pairs(text)
    return rows if len(rows) >= 2 else []


def _pairs(text):
    """Rows whose item name (the noun phrase before the first value) can be found; values stay as written."""
    text = ' '.join(MARKER.sub('', text).split())
    rows = []
    for match in _PAIR.finditer(text):
        before = text[:match.start()]
        clause = re.split(r'[,.!?]\s*', before)[-1]
        label = ''
        words = []
        for word in clause.split():
            if not words and word in _LEAD_WORDS:
                continue
            ending = _LABEL_END.search(word)
            if ending:
                stem = word[:ending.start()]
                words.append(stem) if stem else None
                label = ' '.join(words)
                break
            words.append(word)
        if not label or len(label) > 20 or re.search(r'\d', label):
            continue
        row = (label, match.group(1).strip(), match.group(2).strip())
        if row not in rows:
            rows.append(row)
    return rows


def _table_html(rows):
    cell = 'border:1px solid #cccccc;padding:6px;'
    head = ''.join(f'<th style="{cell}background:#f3f3f3;">{name}</th>' for name in ('항목', '이전', '이후'))
    body = ''.join('<tr>' + ''.join(f'<td style="{cell}">{escape(value)}</td>' for value in row) + '</tr>'
                   for row in rows)
    return f'<table style="border-collapse:collapse;width:100%;margin:12px 0;"><tr>{head}</tr>{body}</table>'


def build(title, draft, sources, base_date=None):
    """Return a Publication for `draft`; `sources` are registered manual-source rows or their citation() rows.

    The result depends on the title, the draft, the sources it cites and the date, nothing else."""
    if type(title) is not str or type(draft) is not str or not draft.strip():
        raise PublicationError('게시용 원고를 만들 제목과 원고가 필요합니다.')
    base = base_date or today()
    if type(base) is not date:
        raise PublicationError('작성 기준일이 올바르지 않습니다.')
    registered = {row['source_id']: citation(row) for row in sources}
    draft = _MARKER_SPELLINGS.sub(lambda found: f'[자료 ID: {found.group(1)}]', draft)
    draft = _MARKERS_IN_BRACKETS.sub(r'\1', _MARKER_LIST.sub(r'\1', draft))  # "([자료 ID: …], [자료 ID: …])"
    cited = _cited_ids(draft)
    if any(source_id not in registered for source_id in cited):
        raise PublicationError('등록 자료에 없는 자료 ID가 원고에 있습니다. 최종 검수를 다시 확인하세요.')
    structure = []  # ('h', [(heading, ids)]) | ('p', [(sentence, ids), ...])
    for kind, content in _blocks(draft):
        structure.append((kind, _sentences(content) if kind == 'p' else
                          [(' '.join(MARKER.sub(' ', content).split()), _cited_ids(content))]))
    used = [source_id for _, content in structure for _, ids in content for source_id in ids]
    if sorted(used) != sorted(cited):
        raise PublicationError('원고 맨 앞에 문장 없이 인용 표기만 있습니다. "3. 원고 작성 및 편집"에서 해당 문장 끝으로 옮긴 뒤 '
                               '다시 검수하세요.')
    numbers = {}
    for source_id in used:
        numbers.setdefault(source_id, len(numbers) + 1)
    ordered = tuple((number, source_id) for source_id, number in numbers.items())

    # Paragraphs: 2–3 sentences, citation numbers once at the paragraph end (same number written once).
    parts = []  # ('h', text) | ('p', text)
    for kind, content in structure:
        if kind == 'h':
            heading, ids = content[0]
            parts.append(('h', ' '.join(part for part in (heading, _mark(ids, numbers)) if part)))
            continue
        for group in _groups(content):
            ids = []
            for _, sentence_ids in group:
                ids += [source_id for source_id in sentence_ids if source_id not in ids]
            sentence_text = ' '.join(text for text, _ in group)
            marks = _mark(ids, numbers)
            parts.append(('p', sentence_text + (' ' + marks if marks else '')))
            # A table follows the paragraph that holds its figures (only when the draft has two or more pairs).
            if len(comparison_rows(draft)) >= 2:
                rows = _pairs(sentence_text)
                if rows:
                    parts.append(('t', rows))
    notice = notice_for(title, draft, [registered[source_id] for _, source_id in ordered])
    summary = _summary_sentences(structure, numbers)
    day = f'{base.year}년 {base.month}월 {base.day}일'

    text_parts = []
    if summary:
        text_parts.append('핵심 요약\n' + '\n'.join('- ' + line for line in summary))
    for kind, content in parts:
        if kind == 't':
            text_parts.append('수치 비교\n' + '\n'.join(f'- {label}: {before} → {after}'
                                                    for label, before, after in content))
        else:
            text_parts.append('## ' + content if kind == 'h' else content)
    text = '\n\n'.join(text_parts) + '\n\n작성 기준일: ' + day + '\n' + notice
    unread = [found.group(0) for found in _UNREAD_MARKER.finditer(text)]
    unread += [source_id for source_id in registered if source_id in title + ' ' + text]
    if unread:
        raise PublicationError('읽을 수 없는 인용 표기가 원고에 있습니다: "' + ' '.join(unread[0].split()) + '…" '
                               '"3. 원고 작성 및 편집"에서 [자료 ID: …] 형식으로 고치거나 지운 뒤 다시 검수하세요.')
    lines = [f'[{number}] ' + _label(registered[source_id]) + (
        ' · ' + registered[source_id]['url'] if registered[source_id]['url'] else '')
        for number, source_id in ordered]
    if lines:
        text += '\n\n출처\n' + '\n'.join(lines)

    html = ''
    if summary:
        html += ('<div style="border:1px solid #cccccc;background:#f7f7f7;padding:12px 16px;margin:12px 0;">'
                 '<p style="margin:0 0 6px 0;"><b>핵심 요약</b></p><ul style="margin:0;padding-left:20px;">'
                 + ''.join(f'<li>{escape(line)}</li>' for line in summary) + '</ul></div>')
    for kind, content in parts:
        if kind == 't':
            html += _table_html(content)
        else:
            html += ('<h2>' + escape(content) + '</h2>') if kind == 'h' else ('<p>' + escape(content) + '</p>')
    html += '<p>작성 기준일: ' + day + '<br>' + escape(notice) + '</p>'
    if ordered:
        items = []
        for number, source_id in ordered:
            row = registered[source_id]
            if safe_link(row['url']):
                rest = ' · ' + row['publisher'] if row['publisher'] else ''
                items.append(f'<li>[{number}] <a href="' + escape(row['url'], quote=True)
                             + '" rel="noopener noreferrer">' + escape(row['title']) + '</a>' + escape(rest) + '</li>')
            else:
                items.append(f'<li>[{number}] ' + escape(_label(row)) + '</li>')
        html += '<p>출처</p><ul>' + ''.join(items) + '</ul>'
    return Publication(title, text, html, ordered, base.isoformat())
