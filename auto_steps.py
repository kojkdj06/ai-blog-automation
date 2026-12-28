"""하루 1편 자동 초안의 실제 단계(3단계). 앱 화면이 쓰는 것과 같은 함수·원장·차단을 그대로 부른다.

- 검색: Tavily 1회 승인 → 1회 검색(tavily_free·tavily_provider·search_budget 원장 그대로).
- 수집: web_batch.collect_batch(앱의 '선택 자료 수집'과 같은 경로, 원본 보관·출처 기록 포함).
- 원고: gemini_operating.prepare_generation → approve → send_generation(앱 한도·원장·중복 차단 그대로).
  화면의 '동의하고 원고 생성' 대신, 사람이 주 1회 남긴 자동 실행 허용(permit.json, auto_daily.permit_problem)과
  실행 파일이 넣은 Gemini 확인 값이 있어야 한다. 이것이 이번 단계에서 바뀐 돈 규칙이다(Opus 독립 검토 대상).
- 대조: 없음. Claude 구독 대조는 무인 실행에 쓰지 않고, 사람이 앱 간편 검수 화면의 AI 검수 버튼으로만
  실행한다(2026-12-13 사용자 결정). 그래서 이 클래스에는 review 단계가 없다.
- 남은 양: 검색·원고 두 원장을 읽기만 한다(미확정 요청도 쓴 것으로 센다).
Blogger 업로드는 없다.
"""
from datetime import datetime, timezone
import uuid

import auto_daily
from auto_daily import AutoDailyError


class RealSteps:
    def __init__(self, root, *, environ=None):
        self.root = root
        self.environ = environ
        self.run_id = str(uuid.uuid4())

    # ------------------------------------------------------------ 남은 양(읽기만)
    def remaining(self, now=None):
        import gemini_operating
        import gemini_usage
        import tavily_free
        now = now or datetime.now(timezone.utc)
        left = dict(search=0, generate=0)
        try:
            used, limit = tavily_free.usage(self.root)
            left['search'] = max(0, limit - used)
        except Exception:
            pass
        try:
            confirmed = gemini_usage.configuration(now)
            # 사용 건수에는 결과를 모르는(미확정) 요청도 들어 있다. 미확정 기록은 풀리지 않으므로, 하나라도 있으면
            # 멈추게 하면 응답 시간 초과 한 번으로 자동 초안이 영영 멈춘다.
            # 토큰 한도나 오늘의 429 기록으로 거부될 날이면 검색과 주제를 쓰기 전에 멈춘다.
            left['generate'] = gemini_usage.sends_left(
                gemini_usage.ledger_path(), confirmed, now=now,
                input_reserve=gemini_operating.MAX_INPUT['generation'],
                output_reserve=gemini_operating.LIMITS['generation'])
        except Exception:
            pass
        return left

    # ------------------------------------------------------------ 단계
    def search(self, topic):
        import tavily_free
        from research import get_search_provider, ProviderUnavailableError
        from search_budget import BudgetError
        from tavily_provider import TavilyError
        ok, reason = tavily_free.availability()
        if not ok:
            raise AutoDailyError('SEARCH_OFF', reason)
        try:
            tavily_free.ensure_ledger(self.root)
            provider = get_search_provider('tavily')
            approval_id = str(uuid.uuid4())
            provider.approve(topic, work_id=self.run_id, approval_id=approval_id)
            rows = provider.search(topic, approval_id=approval_id, work_id=self.run_id)
        except (ProviderUnavailableError, TavilyError, BudgetError) as error:
            raise AutoDailyError('SEARCH', str(error)) from None
        return tavily_free.candidates(rows)

    def collect(self, urls):
        import web_batch
        _, rows = web_batch.collect_batch(urls, self.root)
        return rows

    def generate(self, topic, sources):
        import gemini_operating as gemini
        try:
            ids = set(gemini.default_generation_sources(sources, root=self.root))
            chosen = [row for row in sources if row['source_id'] in ids]
            if not chosen:
                raise AutoDailyError('NOT_PUBLIC', '원고에 보낼 수 있는 공개 자료가 없습니다.')
            body = gemini.prepare_generation(topic, '', chosen, root=self.root)
            # 사람의 화면 동의 대신: auto_daily.run_from_environment가 주 1회 허용을 확인한 뒤에만 여기까지 온다.
            consent = gemini.approve(body, str(uuid.uuid4()), public_confirmed=True)
            return gemini.send_generation(body, consent)
        except gemini.GeminiError as error:
            raise AutoDailyError('GEMINI', str(error)) from None

def build(root, environ=None):
    return RealSteps(root, environ=environ)


__all__ = ['RealSteps', 'build', 'auto_daily']
