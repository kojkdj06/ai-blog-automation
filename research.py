"""외부 통신 없는 가상 검색 공급자."""
from datetime import datetime
from zoneinfo import ZoneInfo
from typing import Protocol

from search_types import SearchResult, from_legacy_mock, to_legacy_mock

SCENARIOS = ['최신 공식 자료', '과거·최신 공식 충돌', '언론·블로그 충돌', '공식 자료 없음', '검색 결과 없음']

def search_mock(topic, scenario=SCENARIOS[1]):
    now = datetime.now(ZoneInfo('Asia/Seoul')).isoformat()
    rows = [
        ('A', '2025년 가상 공식 안내', '가상 공식기관', '공식기관', '2025-01-01', {'amount': 50, 'age': [19, 34], 'income': True, 'eligibility': '소득·구직 상태 확인 필요'}, '2025'),
        ('B', '2026년 가상 공식 안내', '가상 공식기관', '공식기관', '2026-01-01', {'amount': 60, 'age': [19, 34], 'income': True, 'eligibility': '소득·구직 상태 확인 필요'}, '2026'),
        ('C', '2026년 가상 개인 블로그', '가상 개인 블로그', '개인 블로그', '2026-02-01', {'amount': 70, 'conditional': True, 'documents': False}, '2026'),
        ('D', '2026년 가상 언론 기사', '가상 언론', '언론', '2026-02-02', {'online': True, 'documents': True}, '2026'),
    ]
    ids = {SCENARIOS[0]: 'BD', SCENARIOS[1]: 'ABCD', SCENARIOS[2]: 'CD', SCENARIOS[3]: 'CD', SCENARIOS[4]: ''}[scenario]
    return [dict(id=i, title=t, source=s, source_type=k, published_at=d,
                 identifier='mock://'+i, claims=c, applicable_year=y,
                 policy='가상 청년 구직 지원', conditions='소득·취업 상태 및 별도 지원 조건 확인',
                 original=k == '공식기관', searched_at=now, mock=True, topic=topic)
            for i,t,s,k,d,c,y in rows if i in ids]


class SearchProvider(Protocol):
    def search(self, topic: str, scenario: str) -> list[SearchResult]:
        ...


class ProviderUnavailableError(ValueError):
    """선택한 공급자가 연결되지 않았습니다. Mock으로 자동 대체하지 않습니다."""


class MockSearchProvider:
    def search(self, topic: str, scenario: str = SCENARIOS[1]) -> list[SearchResult]:
        return [from_legacy_mock(row) for row in search_mock(topic, scenario)]


def get_search_provider(mode: str = 'mock') -> SearchProvider:
    if mode == 'mock':
        return MockSearchProvider()
    if mode == 'tavily':
        from tavily_provider import TavilyProvider
        return TavilyProvider.from_environment()
    raise ProviderUnavailableError(f"검색 공급자 '{mode}'는 연결되지 않았습니다. 외부 요청은 실행하지 않았습니다.")


def search_for_app(topic: str, scenario: str = SCENARIOS[1], mode: str = 'mock'):
    if mode != 'mock':
        # 실제 결과를 Mock 자료로 변환하기 전에 차단합니다.
        if mode == 'tavily':
            raise ProviderUnavailableError('Tavily 결과는 공통 검색 결과 경로를 사용해야 합니다.')
        get_search_provider(mode)
    results = get_search_provider(mode).search(topic, scenario)
    return [to_legacy_mock(result) for result in results]
