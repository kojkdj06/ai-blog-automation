"""원문 자료 계약과 기본 Mock 수집기. 실제 수집은 명시적 factory 활성화로 분리합니다."""
import base64
import binascii
from copy import deepcopy
from dataclasses import dataclass, asdict
from datetime import datetime
import hashlib
from typing import Protocol
from zoneinfo import ZoneInfo

from fetch_policy import FetchPolicy, FetchPolicyError, validate_url
from search_types import SearchResult

FAILURE_STAGES = {'dns', 'tcp_connect', 'tls_handshake', 'http_headers', 'http_body', 'file_storage'}
TLS_CATEGORIES = {'untrusted_chain', 'self_signed', 'hostname_mismatch', 'expired', 'not_yet_valid',
                  'revoked', 'other_certificate_error', 'protocol_error'}

@dataclass
class FetchedDocument:
    source_id: str
    original_url: str | None = None
    final_url: str | None = None
    http_status: int | None = None
    content_type: str | None = None
    collected_at: str | None = None
    access_status: str = 'not_fetched'
    content_base64: str | None = None
    sha256: str | None = None
    error_type: str | None = None
    error_reason: str | None = None
    method: str = 'mock'
    storage_path: str | None = None
    failure_stage: str | None = None
    tls_verify_code: int | None = None
    tls_error_category: str | None = None

    def __post_init__(self):
        if type(self.source_id) is not str or not self.source_id.strip():
            raise ValueError('원문 source_id가 필요합니다.')
        for key in ('original_url','final_url','content_type','collected_at','content_base64','sha256','error_type','error_reason','storage_path'):
            value = getattr(self, key)
            if value is not None and (type(value) is not str or not value):
                raise ValueError(f'원문 {key}는 비어 있지 않은 문자열 또는 null이어야 합니다.')
        if self.http_status is not None and (type(self.http_status) is not int or not 100 <= self.http_status <= 599):
            raise ValueError('HTTP 상태 코드가 올바르지 않습니다.')
        if self.failure_stage is not None and (type(self.failure_stage) is not str or self.failure_stage not in FAILURE_STAGES):
            raise ValueError('실패 단계가 올바르지 않습니다.')
        if self.tls_error_category is not None and (type(self.tls_error_category) is not str or self.tls_error_category not in TLS_CATEGORIES):
            raise ValueError('TLS 오류 범주가 올바르지 않습니다.')
        if self.tls_verify_code is not None and (type(self.tls_verify_code) is not int or self.tls_verify_code < 0):
            raise ValueError('TLS 검증 코드는 음수가 아닌 정수 또는 null이어야 합니다.')
        if self.collected_at is not None:
            try:
                moment = datetime.fromisoformat(self.collected_at)
                if moment.tzinfo is None:
                    raise ValueError('시간대 필요')
            except ValueError:
                raise ValueError('수집 시각에 ISO 형식과 시간대가 필요합니다.') from None
        if self.method not in ('mock','real') or self.access_status not in ('not_fetched','mock_fetched','fetched','failed','blocked'):
            raise ValueError('수집 방식 또는 상태가 올바르지 않습니다.')
        success = self.access_status in ('mock_fetched','fetched')
        if success:
            if any(value is not None for value in (self.failure_stage,self.tls_verify_code,self.tls_error_category)):
                raise ValueError('성공 자료에는 실패 진단을 기록할 수 없습니다.')
            if (self.access_status == 'mock_fetched') != (self.method == 'mock'):
                raise ValueError('Mock 원문과 실제 확보 원문 상태를 구분해야 합니다.')
            if not self.content_base64 or not self.sha256 or not self.content_type or not self.collected_at:
                raise ValueError('확보한 원문에는 내용·해시·유형·시각이 필요합니다.')
            body = self.content_bytes()
            if not body or hashlib.sha256(body).hexdigest() != self.sha256:
                raise ValueError('원문 SHA-256 해시가 일치하지 않습니다.')
            FetchPolicy().check_response(self.content_type, body, 0)
            if self.error_type is not None or self.error_reason is not None:
                raise ValueError('성공 상태에는 실패 사유를 기록할 수 없습니다.')
            if self.http_status is not None and not 200 <= self.http_status < 300:
                raise ValueError('실패한 HTTP 상태를 수집 성공으로 기록할 수 없습니다.')
            for url in (self.original_url,self.final_url):
                if url is not None:
                    validate_url(url)
            if self.method == 'real' and (self.original_url is None or self.final_url is None or self.http_status is None):
                raise ValueError('실제 확보 원문에는 URL과 HTTP 응답 정보가 필요합니다.')
        else:
            if self.content_base64 is not None or self.sha256 is not None or self.storage_path is not None:
                raise ValueError('원문 미확보 상태에는 내용·해시를 기록할 수 없습니다.')
            if self.access_status in ('failed','blocked') and (not self.error_type or not self.error_reason):
                raise ValueError('실패·차단 상태에는 오류 유형과 사유가 필요합니다.')

    def content_bytes(self):
        if self.content_base64 is None:
            return None
        try:
            return base64.b64decode(self.content_base64, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError('원문 바이트의 Base64 표현이 올바르지 않습니다.') from None

    def to_dict(self):
        self.__post_init__()
        return asdict(self)

    @classmethod
    def from_dict(cls, data):
        if type(data) is not dict:
            raise ValueError('원문 자료는 객체여야 합니다.')
        try:
            return cls(**deepcopy(data))
        except TypeError:
            raise ValueError('원문 자료의 필드 구조가 올바르지 않습니다.') from None


class DocumentFetcher(Protocol):
    def fetch(self, source: SearchResult) -> FetchedDocument:
        ...


@dataclass(frozen=True)
class MockFixture:
    body: bytes | None = None
    content_type: str | None = None
    http_status: int | None = None
    elapsed_seconds: float = 0
    error_type: str | None = None
    error_reason: str | None = None


class MockDocumentFetcher:
    def __init__(self, fixtures=None, policy=None):
        # 검색 요약은 절대 복사하지 않습니다. 별도로 정의한 가상 원문만 사용합니다.
        self.fixtures = deepcopy(fixtures) if fixtures is not None else {
            name: MockFixture(f'<!doctype html><html><body>Mock 테스트 원문 {name}. 실제 정책 자료가 아닙니다.</body></html>'.encode('utf-8'), 'text/html')
            for name in 'ABCD'
        }
        self.policy = policy or FetchPolicy()

    def fetch(self, source):
        if not isinstance(source, SearchResult):
            raise ValueError('SearchResult 자료가 필요합니다.')
        source.to_dict()
        now = datetime.now(ZoneInfo('Asia/Seoul')).isoformat()
        result = dict(source_id=source.source_id, original_url=source.url, collected_at=now, method='mock')
        try:
            if source.url is not None:
                validate_url(source.url)
        except FetchPolicyError as exc:
            return FetchedDocument(**result, access_status='blocked', error_type=exc.code, error_reason=str(exc))
        fixture = self.fixtures.get(source.source_id)
        if fixture is None:
            return FetchedDocument(**result, access_status='failed', error_type='fixture_missing', error_reason='해당 자료의 Mock 원문이 없습니다. 검색 요약으로 대체하지 않습니다.')
        if not isinstance(fixture, MockFixture):
            raise ValueError('Mock 원문 설정에는 MockFixture가 필요합니다.')
        if fixture.error_type:
            return FetchedDocument(**result, access_status='failed', error_type=fixture.error_type,
                                   error_reason=fixture.error_reason or 'Mock 수집 실패 상황입니다.')
        if fixture.http_status is not None and (type(fixture.http_status) is not int or not 200 <= fixture.http_status < 300):
            code = fixture.http_status if type(fixture.http_status) is int and 100 <= fixture.http_status <= 599 else None
            return FetchedDocument(**result, http_status=code, access_status='failed', error_type='http_error', error_reason='Mock HTTP 실패 응답입니다.')
        try:
            self.policy.check_response(fixture.content_type, fixture.body, fixture.elapsed_seconds)
        except FetchPolicyError as exc:
            return FetchedDocument(**result, access_status='failed', error_type=exc.code, error_reason=str(exc))
        return FetchedDocument(**result, access_status='mock_fetched', http_status=fixture.http_status,
                               content_type=fixture.content_type,
                               content_base64=base64.b64encode(fixture.body).decode('ascii'),
                               sha256=hashlib.sha256(fixture.body).hexdigest())


class FetcherUnavailableError(ValueError):
    pass


def get_document_fetcher(mode='mock', **kwargs) -> DocumentFetcher:
    if mode == 'mock':
        return MockDocumentFetcher(**kwargs)
    if mode == 'real' and kwargs.get('enabled') is True:
        from http_fetcher import HTTPDocumentFetcher
        return HTTPDocumentFetcher(**kwargs)
    raise FetcherUnavailableError('실제 원문 수집기는 연결되지 않았습니다. 네트워크 요청과 Mock 자동 대체를 수행하지 않습니다.')
