"""검색 항목의 공통 계약. 검색 결과와 원문 근거는 별도 필드입니다."""
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from urllib.parse import urlparse
import json


@dataclass
class SearchResult:
    source_id: str
    title: str
    provider: str
    url: str | None = None
    source_type: str | None = None
    published_at: str | None = None
    collected_at: str | None = None
    original_access_status: str = 'unknown'
    evidence: list = field(default_factory=list)
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        for key in ('source_id', 'title', 'provider'):
            value = getattr(self, key)
            if type(value) is not str or not value.strip():
                raise ValueError(f'검색 결과 {key}: 비어 있지 않은 문자열이 필요합니다.')
        for key in ('url','source_type','published_at','collected_at'):
            value=getattr(self,key)
            if value is not None and (type(value) is not str or not value.strip()):
                raise ValueError(f'검색 결과 {key}: 문자열 또는 null이 필요합니다.')
        if self.url is not None:
            parsed=urlparse(self.url)
            if parsed.scheme not in ('http','https') or not parsed.netloc:
                raise ValueError('검색 결과 url: http(s) 원문 주소 또는 null이 필요합니다.')
        try:
            if self.published_at is not None:
                date.fromisoformat(self.published_at)
            if self.collected_at is not None:
                datetime.fromisoformat(self.collected_at)
        except ValueError as error:
            raise ValueError('검색 결과 날짜는 ISO 형식이어야 합니다.') from error
        if self.original_access_status not in ('unknown','not_fetched','fetched','failed','mock'):
            raise ValueError('검색 결과 original_access_status가 올바르지 않습니다.')
        if type(self.evidence) is not list or type(self.metadata) is not dict:
            raise ValueError('evidence는 목록, metadata는 객체여야 합니다.')
        for item in self.evidence:
            if type(item) is not dict or set(item) != {'text','location'}:
                raise ValueError('근거에는 text와 location이 필요합니다.')
            if type(item['text']) is not str or not item['text'].strip():
                raise ValueError('근거 발췌는 비어 있지 않은 문자열이어야 합니다.')
            if item['location'] is not None and type(item['location']) is not str:
                raise ValueError('근거 위치는 문자열 또는 null이어야 합니다.')
        if self.evidence and self.original_access_status != 'fetched':
            raise ValueError('실제 원문을 확보한 경우에만 evidence를 기록할 수 있습니다.')
        try:
            json.dumps(self.metadata, allow_nan=False)
        except (TypeError, ValueError) as error:
            raise ValueError('metadata는 JSON으로 저장 가능한 값이어야 합니다.') from error

    def to_dict(self):
        # 객체 생성 이후 변형된 값도 저장 경계에서 다시 검사합니다.
        self.__post_init__()
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        if type(data) is not dict:
            raise ValueError('공통 검색 결과는 객체여야 합니다.')
        try:
            return cls(**deepcopy(data))
        except TypeError as error:
            raise ValueError('공통 검색 결과의 필수 필드 또는 필드명이 올바르지 않습니다.') from error


def from_legacy_mock(record):
    if type(record) is not dict or record.get('mock') is not True:
        raise ValueError('Mock 자료만 기존 형식에서 변환할 수 있습니다.')
    return SearchResult(
        source_id=record.get('id'), title=record.get('title'), provider='mock',
        # mock:// 식별자는 웹 원문 URL이 아닙니다.
        url=None, source_type=record.get('source_type'), published_at=record.get('published_at'),
        collected_at=record.get('searched_at'), original_access_status='mock', evidence=[],
        metadata={'mock':True, 'legacy_record':deepcopy(record)})


def to_legacy_mock(result):
    """현재 Mock 검증기 전용 어댑터. 실제 검색 자료를 가상 근거로 바꾸지 않습니다."""
    result.to_dict()
    record=deepcopy(result.metadata.get('legacy_record'))
    if result.provider != 'mock' or result.metadata.get('mock') is not True or type(record) is not dict:
        raise ValueError('실제 검색 결과는 기존 Mock 검증기로 전달할 수 없습니다.')
    expected=from_legacy_mock(record).to_dict()
    if expected != result.to_dict():
        raise ValueError('공통 검색 결과와 기존 Mock 자료가 일치하지 않습니다.')
    record['search_result']=result.to_dict()
    return record
