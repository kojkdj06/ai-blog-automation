"""하루 1편 자동 초안의 실제 단계(3단계). 앱 화면이 쓰는 것과 같은 함수·원장·차단을 그대로 부른다.

- 검색: Tavily 1회 승인 → 1회 검색(tavily_free·tavily_provider·search_budget 원장 그대로).
- 수집: web_batch.collect_batch(앱의 '선택 자료 수집'과 같은 경로, 원본 보관·출처 기록 포함).
- 원고: gemini_operating.prepare_generation → approve → send_generation(앱 한도·원장·중복 차단 그대로).
  화면의 '동의하고 원고 생성' 대신, 사람이 주 1회 남긴 자동 실행 허용(permit.json, auto_daily.permit_problem)과
  실행 파일이 넣은 Gemini 확인 값이 있어야 한다. 이것이 이번 단계에서 바뀐 돈 규칙이다(Opus 독립 검토 대상).
- 대조: subscription_review.prepare → execute(Claude 구독 CLI, API 키 제거·로그인 방식 확인·재시도 0 그대로).
- 남은 양: 세 원장을 읽기만 한다(미확정 기록이 하나라도 있으면 0으로 본다).
Blogger 업로드는 없다(4단계).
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
        self.opinion_state = None

    # ------------------------------------------------------------ 남은 양(읽기만)
    def remaining(self, now=None):
        import gemini_usage
        import subscription_review
        import subscription_usage
        import tavily_free
        now = now or datetime.now(timezone.utc)
        left = dict(search=0, generate=0, review=0)
        try:
            used, limit = tavily_free.usage(self.root)
            left['search'] = max(0, limit - used)
        except Exception:
            pass
        try:
            confirmed = gemini_usage.configuration(now)
            daily, monthly, pending = gemini_usage.snapshot(gemini_usage.ledger_path(), now)
            if not pending:
                left['generate'] = max(0, min(confirmed.limits['rpd'] - daily,
                                              confirmed.limits['requests_month'] - monthly))
        except Exception:
            pass
        try:
            provider = subscription_review.active_provider(self.environ)
            path = subscription_usage.ledger_path(provider)
            if path.is_file():
                daily, monthly, pending = subscription_usage.snapshot(path, now)
            else:
                daily = monthly = pending = 0  # 처음 쓸 때 실행 경로가 폴더째 새로 만든다
            if not pending:
                limits = subscription_usage.APP_LIMITS
                left['review'] = max(0, min(limits['per_day'] - daily, limits['per_month'] - monthly))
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

    def review(self, topic, draft, sources, book, sentence_ids):
        import subscription_review as sr
        provider = sr.active_provider(self.environ)
        if provider is None:
            raise AutoDailyError('REVIEW_OFF', '구독 AI 대조가 켜져 있지 않습니다(실행 파일 설정).')
        state = self.opinion_state
        if state is None or state.get('draft') != draft:
            state = self.opinion_state = dict(active_work_id=self.run_id, draft=draft, draft_title=topic,
                                              manual_sources=list(sources))
        by_id = {s['sentence_id']: s for s in book['sentences']}
        rows = [dict(sentence=by_id[sid]) for sid in sentence_ids if sid in by_id]
        try:
            job, _ = sr.prepare(state, rows, self.root, provider)
            if job is None:
                return {}
            result = sr.execute(job, str(uuid.uuid4()), environ=self.environ)
        except sr.SubscriptionReviewError as error:
            raise AutoDailyError('REVIEW', str(error)) from None
        sr.store(state, provider, job, result)
        items = sr.opinions(state, provider)['items']
        return {sid: items[sid] for sid in sentence_ids if sid in items}


def build(root, environ=None):
    return RealSteps(root, environ=environ)


__all__ = ['RealSteps', 'build', 'auto_daily']
