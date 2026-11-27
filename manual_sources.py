"""User-supplied evidence candidates. No fetching, execution, or fact verification."""
from datetime import date, datetime
import hashlib
import json
from urllib.parse import urlsplit
import uuid
from zoneinfo import ZoneInfo


def text_hash(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def validate_inputs(title, publisher, url, published_at, text):
    for label, value in [('자료 제목', title), ('발행기관 또는 출처', publisher), ('원문 텍스트', text)]:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(label + '은(는) 필수 항목입니다.')
    for value in (url, published_at):
        if not isinstance(value, str):
            raise ValueError('URL과 발행일은 문자열이어야 합니다.')
    if url:
        try:
            parts = urlsplit(url)
            valid = (parts.scheme in ('http', 'https') and bool(parts.hostname)
                     and not parts.username and not parts.password
                     and not any(c.isspace() or ord(c) < 32 for c in url))
            parts.port
        except ValueError:
            valid = False
        if not valid:
            raise ValueError('원문 URL은 http 또는 https 주소로 입력하세요. URL은 조회하지 않습니다.')
    if published_at:
        try:
            if date.fromisoformat(published_at).isoformat() != published_at:
                raise ValueError()
        except ValueError:
            raise ValueError('발행일은 YYYY-MM-DD 형식의 유효한 날짜로 입력하세요.') from None


def make_source(title, publisher, url='', published_at='', text='', previous=None):
    validate_inputs(title, publisher, url, published_at, text)
    now = datetime.now(ZoneInfo('Asia/Seoul')).isoformat()
    return dict(version=1, source_id=previous['source_id'] if previous else str(uuid.uuid4()),
                provider='user_manual', title=title, publisher=publisher, url=url,
                published_at=published_at, text=text, sha256=text_hash(text),
                registered_at=previous['registered_at'] if previous else now, updated_at=now,
                url_status='unconfirmed' if url else 'not_provided', verification_status='unverified')


FIELDS = {'version', 'source_id', 'provider', 'title', 'publisher', 'url', 'published_at',
          'text', 'sha256', 'registered_at', 'updated_at', 'url_status', 'verification_status'}


def validate_sources(rows):
    if type(rows) is not list:
        raise ValueError('사용자 제공 자료 목록이 올바르지 않습니다.')
    ids = set()
    for row in rows:
        if type(row) is not dict or set(row) != FIELDS:
            raise ValueError('사용자 제공 자료의 필드가 올바르지 않습니다.')
        if type(row['version']) is not int or row['version'] != 1:
            raise ValueError('사용자 제공 자료 버전이 올바르지 않습니다.')
        if any(type(row[k]) is not str for k in FIELDS - {'version'}):
            raise ValueError('사용자 제공 자료의 값은 문자열이어야 합니다.')
        validate_inputs(row['title'], row['publisher'], row['url'], row['published_at'], row['text'])
        if not row['source_id'] or row['source_id'] in ids:
            raise ValueError('사용자 제공 자료 ID가 비어 있거나 중복됩니다.')
        ids.add(row['source_id'])
        if (row['provider'] != 'user_manual' or row['verification_status'] != 'unverified'
                or row['url_status'] != ('unconfirmed' if row['url'] else 'not_provided')
                or row['sha256'] != text_hash(row['text'])):
            raise ValueError('사용자 제공 자료의 출처·검증 상태 또는 SHA-256이 올바르지 않습니다.')
        for key in ('registered_at', 'updated_at'):
            try:
                if datetime.fromisoformat(row[key]).utcoffset() is None:
                    raise ValueError()
            except ValueError:
                raise ValueError('사용자 제공 자료 시각에는 시간대가 필요합니다.') from None
    return rows


def revision(rows):
    validate_sources(rows)
    # Empty value preserves draft-version compatibility with older work files.
    return text_hash(json.dumps(rows, ensure_ascii=False, sort_keys=True)) if rows else ''
