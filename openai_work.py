"""Streamlit-side binding for the shared, locally metered work approval."""
from dataclasses import dataclass, replace
import os

from manual_sources import revision
from openai_budget import (Approval, BudgetError, CHANGED, Permit, adopt_draft, authorize,
                           available, configured_limits, digest, latest, ledger_path, model_quote,
                           quote_request, revoke, sha, usd)
from openai_writer import DEFAULT_MODEL
from work_topic import request_owner, transition_pending

APPROVAL_KEY = 'openai_work_approval'


def draft_revision(title, text):
    return digest([title, text])


def work_binding(state):
    owner = request_owner(state)
    if not owner[0] or transition_pending(state):
        raise BudgetError(CHANGED)
    scope = digest([owner, state.get('references', ''), revision(state.get('manual_sources', [])),
                    state.get('ai_generation_source_ids', []), os.environ.get('OPENAI_MODEL', DEFAULT_MODEL),
                    os.environ.get('OPENAI_REVIEW_MODEL', ''), configured_limits()])
    return digest(owner[0]), scope, draft_revision(state.get('draft_title', ''), state.get('draft', ''))


@dataclass(frozen=True)
class Preview:
    approval: Approval
    kind: str
    request_hash: str
    prior: str | None
    reuse: bool


def cancel(state, approval):
    if state.get(APPROVAL_KEY) != approval:
        return
    state.pop(APPROVAL_KEY, None)
    revoke(ledger_path(), approval)


def refresh(state):
    approval = state.get(APPROVAL_KEY)
    if approval:
        try:
            if (approval.work, approval.scope, approval.draft) == work_binding(state):
                return approval
        except ValueError:
            pass
        try:
            cancel(state, approval)
        except BudgetError:
            # The local permit is discarded even if the ledger is unavailable.
            pass
    return None


def prepare(state, kind, body, approval_id):
    quote_request(kind, body)
    work, scope, draft = work_binding(state)
    path = ledger_path()
    active = refresh(state)
    prior = latest(path, work)
    if active is not None and active.id == prior and available(path, active, kind, sha(body)):
        return Preview(active, kind, sha(body), prior, True)
    return Preview(Approval(approval_id, work, scope, draft, configured_limits()), kind, sha(body), prior, False)


def consent(state, preview, body):
    if preview.request_hash != sha(body):
        raise BudgetError(CHANGED)
    approved = preview.approval
    if (approved.work, approved.scope, approved.draft) != work_binding(state):
        raise BudgetError(CHANGED)
    if preview.reuse:
        if refresh(state) != approved or not available(ledger_path(), approved, preview.kind, preview.request_hash):
            raise BudgetError(CHANGED)
    else:
        authorize(ledger_path(), approved, preview.prior, preview.kind, preview.request_hash)
        state[APPROVAL_KEY] = approved
    return Permit(approved, preview.request_hash)


def permit(state, confirmed, body):
    if (not isinstance(confirmed, Permit) or refresh(state) != confirmed.approval
            or confirmed.request_hash != sha(body)):
        raise BudgetError(CHANGED)
    return confirmed


def accept_generated(state, confirmed, title, text):
    if refresh(state) != confirmed.approval:
        raise BudgetError(CHANGED)
    new = draft_revision(title, text)
    adopt_draft(ledger_path(), confirmed.approval, new)
    return replace(confirmed.approval, draft=new)


def render_cost(st, kind, body, preview):
    quote = quote_request(kind, body)
    limits = configured_limits()
    st.caption(quote.caption())
    st.caption('로컬 비용 한도 · 호출별 ' + usd(limits[0]) + ' · 작업별 ' + usd(limits[1]) +
               ' · 월간 ' + usd(limits[2]))
    if preview.reuse:
        st.info('현재 작업 승인을 사용합니다. 이번 전송 내용을 확인하세요.')
        return
    caps = []
    for action, label, model in (
        ('generation', '원고 생성', os.environ.get('OPENAI_MODEL', DEFAULT_MODEL)),
        ('review', 'AI 사실 검토', os.environ.get('OPENAI_REVIEW_MODEL', '')),
    ):
        try:
            caps.append((label, model_quote(model, action)))
        except BudgetError:
            st.caption(label + ' 비용 미확인 또는 모델 미설정 · 전송 차단')
    st.info('작업 승인 한 번에 원고 생성과 AI 사실 검토를 각각 최대 1회 시도합니다. '
            '각 전송 내용은 실행 전에 확인합니다. 앱 재시작 시 승인을 복원하지 않습니다.')
    for label, cap in caps:
        st.caption(label + ' · ' + cap.caption())
    st.caption('두 호출의 예약 상한 합계 ' + usd(sum(cap.maximum for _, cap in caps)))
