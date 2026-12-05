"""Publication copy of a final-reviewed draft: numbered citations + source list.

Pure, local text transformation. It never edits the draft, registered sources or evidence
records, never fetches anything and never sends data. HTML reuses blogger_draft's escape rules.
"""
from dataclasses import dataclass
from datetime import date, datetime
from html import escape
import re
from zoneinfo import ZoneInfo

from blogger_draft import BloggerDraftError, SourceLink, body_html, link_html, source_links

MARKER = re.compile(r'\[자료 ID: ([^\]\r\n]+)\]')
NOTICE = '신청·이용 전 공식 자료를 확인하세요.'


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


def _label(row):
    parts = [row['title']]
    if row.get('publisher'):
        parts.append(row['publisher'])
    return ' · '.join(parts)


def build(title, draft, sources, base_date=None):
    """Return a Publication for `draft`; `sources` are the registered manual-source rows."""
    if type(title) is not str or type(draft) is not str or not draft.strip():
        raise PublicationError('게시용 원고를 만들 제목과 원고가 필요합니다.')
    base = base_date or today()
    if type(base) is not date:
        raise PublicationError('작성 기준일이 올바르지 않습니다.')
    registered = {row['source_id']: row for row in sources}
    numbers = {}
    unknown = []

    def replace(match):
        ids = [part.strip() for part in re.split(r'[,;]', match.group(1)) if part.strip()]
        marks = []
        for source_id in ids:
            if source_id not in registered:
                unknown.append(source_id)
                continue
            marks.append('[' + str(numbers.setdefault(source_id, len(numbers) + 1)) + ']')
        return ''.join(marks)

    body = MARKER.sub(replace, draft)
    if unknown:
        raise PublicationError('등록 자료에 없는 자료 ID가 원고에 있습니다. 최종 검수를 다시 확인하세요.')
    ordered = tuple((number, source_id) for source_id, number in numbers.items())
    day = f'{base.year}년 {base.month}월 {base.day}일'
    lines = [f'[{number}] ' + _label(registered[source_id]) + (
        ' · ' + registered[source_id]['url'] if registered[source_id].get('url') else '')
        for number, source_id in ordered]
    text = body.rstrip() + '\n\n작성 기준일: ' + day + '\n' + NOTICE
    if lines:
        text += '\n\n출처\n' + '\n'.join(lines)

    html = body_html(body.rstrip())
    html += '<p>작성 기준일: ' + day + '<br>' + NOTICE + '</p>'
    if ordered:
        items = []
        for number, source_id in ordered:
            row = registered[source_id]
            try:
                link = source_links([SourceLink(row['title'], row['url'])])[0] if row.get('url') else None
            except BloggerDraftError:
                link = None
            if link:
                rest = ' · ' + row['publisher'] if row.get('publisher') else ''
                items.append(f'<li>[{number}] ' + link_html(link) + escape(rest) + '</li>')
            else:
                items.append(f'<li>[{number}] ' + escape(_label(row)) + '</li>')
        html += '<p>출처</p><ul>' + ''.join(items) + '</ul>'
    return Publication(title, text, html, ordered, base.isoformat())

