"""구독 AI(공식 CLI)로 문장-근거 대조 '의견'을 받는 경로. 결과는 제안일 뿐이며 판정은 사람이 한다.

규칙(설계 문서 'AI 근거 검토 자동화 설계 조사' 선택지 C):
- 실행 모드는 기본 꺼짐. 실행 파일이 AIBLOG_SUBSCRIPTION_REVIEW=<공급자 키>를 넣었을 때만 켜진다.
- 버튼 1번(동의 1번) = CLI 실행 1회 = 문장 최대 3개. 자동 재시도·다른 AI·API 키로의 자동 전환 없음.
- 실행 전: 공급자 목록(코드 고정)·약관 상태 확인 → API 키 등 환경변수 제거(허용 목록) → 로그인 방식이
  구독 로그인인지 확인 → 원장 1건 예약. 하나라도 어긋나면 실행하지 않는다.
- 보내는 것: 공개 HTTPS로 수집했고 원본 추적이 '변경 없음'인 등록 자료의 구절과 앞뒤 120자, 원고 문장, 제목.
  직접 붙여 넣은 자료·참고 메모·연락처가 들어간 문맥은 보내지 않는다.
- 결과는 기존 parse_response로 검사(인용 위치가 원문과 정확히 같아야 하고 하나라도 틀리면 전체 거부).
- 결과는 최종 검수 기록에 쓰지 않는다. 간편 검수 화면에 'AI 의견(제안)'으로만 보여 준다.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import uuid

from claim_review import review_claims
from gemini_operating import _response_scan, _sensitive, _verify_public
from gemini_wire import semantic_envelope
from manual_sources import revision
from review_providers import RUNNERS, ProviderError, get, visible
from semantic_review import (INSTRUCTIONS, SemanticReviewError, SemanticSourceError, build_request, parse_response,
                             response_schema)
import subscription_usage as usage

ENV_SWITCH = 'AIBLOG_SUBSCRIPTION_REVIEW'
MAX_SENTENCES, MAX_CANDIDATES = 3, 3
MAX_STDOUT = 256 * 1024
LOGIN_TIMEOUT = 30
CONSENT = ('보낼 내용(원고 문장·공개 자료 구절과 앞뒤 문맥)이 공개 자료이며 개인정보·비공개 정보가 없음을 확인했고, '
           '내 구독 계정으로 1회 보내는 것에 동의합니다.')
ATTENTION = ('contradicts_in_context', 'omits_qualifications', 'insufficient_evidence', 'undetermined')
DIMENSION_LABELS = dict(business='사업', target='대상', period='기간', amount='금액', conditions='조건')
OPINIONS, PREVIEW, MESSAGE = 'subscription_opinions', 'subscription_preview', 'subscription_message'
SYSTEM_SUFFIX = (' missing_dimensions는 outcome이 omits_qualifications일 때만 채우고, 다른 outcome에서는 빈 배열로 두세요.'
                 ' 응답은 지정된 JSON 형식 하나로만 하세요. 도구를 사용하지 마세요.')


class SubscriptionReviewError(ValueError):
    """화면에 보여 줄 고정 문구와 코드. 원격 응답 본문·키·경로를 담지 않는다."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def active_provider(environ=None):
    """실행 파일이 켠 공급자. 꺼져 있거나 목록 밖·약관 미확인이면 None(다른 공급자로 바꾸지 않음)."""
    key = (os.environ if environ is None else environ).get(ENV_SWITCH, '')
    if not key:
        return None
    try:
        return get(key)
    except ProviderError:
        return None


def same_vendor_warning(provider, environ=None):
    """원고를 쓴 AI와 같은 회사 AI로 검토하면 경고 문구."""
    environ = os.environ if environ is None else environ
    writer = 'openai' if environ.get('AIBLOG_AI_MODE') == 'legacy-openai' else 'google'
    if provider.vendor == writer:
        return '원고를 쓴 AI와 같은 회사의 AI가 검토합니다. 같은 계열 AI는 자기 글의 오류를 놓치기 쉬우니 더 꼼꼼히 확인하세요.'
    return ''


def identity(state, provider):
    values = [state.get('active_work_id'), state.get('draft', ''), state.get('draft_title', ''),
              revision(state.get('manual_sources', [])), provider.key]
    return sha256(json.dumps(values, ensure_ascii=False).encode('utf-8')).hexdigest()


def opinions(state, provider):
    """현재 원고·자료·공급자에 맞는 AI 의견만. 하나라도 바뀌면 지운다."""
    data = state.get(OPINIONS)
    current = identity(state, provider)
    if not isinstance(data, dict) or data.get('identity') != current:
        data = dict(identity=current, items={}, runs=0)
        state[OPINIONS] = data
        state.pop(PREVIEW, None)
    return data


def _public(root, row):
    try:
        _verify_public(root, [row])
        return True
    except Exception:
        return False


def _safe_text(text):
    try:
        _sensitive(text, public=True, contacts=True)
        return True
    except Exception:
        return False


def plan(state, rows, review, root, provider):
    """다음에 보낼 문장(최대 3개)과 후보(문장당 최대 3개). (selections, 건너뛴 문장 {sentence_id: 이유}).

    rows는 간편 검수의 사실 문장 줄(simple_review.fact_rows). 이미 의견이 있는 문장은 건너뛴다."""
    done = opinions(state, provider)['items']
    sources = {row['source_id']: row for row in state.get('manual_sources', [])}
    public = {sid: _public(root, row) for sid, row in sources.items()}
    by_id = {s['sentence_id']: s for s in review['sentences']}
    selections, skipped = {}, {}
    for row in rows:
        sid = row['sentence']['sentence_id']
        if sid in done or sid in selections:
            continue
        sentence = by_id.get(sid)
        if sentence is None or not sentence['candidates']:
            skipped[sid] = '근거 후보 없음'
            continue
        chosen = []
        for record in sentence['candidates']:
            candidate = record['candidate']
            if record['source_link'] != {'status': 'linked'} or not public.get(candidate['source_id']):
                continue
            text = sources[candidate['source_id']]['text']
            window = text[max(0, candidate['start'] - 120):candidate['end'] + 120]
            if not _safe_text(' '.join((sentence['text'], candidate['title'], candidate['excerpt'], window))):
                continue
            chosen.append(candidate['candidate_id'])
            if len(chosen) == MAX_CANDIDATES:
                break
        if not chosen:
            skipped[sid] = '공개 자료 근거가 없거나 연락처 등 보낼 수 없는 내용이 있어 보내지 않음'
            continue
        if len(selections) < MAX_SENTENCES:
            selections[sid] = chosen
    return selections, skipped


def _ledger_digest(args, prompt):
    return sha256(json.dumps([args, prompt.decode('utf-8')], ensure_ascii=False).encode('utf-8')).hexdigest()


def prepare(state, rows, root, provider):
    """현재 상태로 보낼 요청을 만든다(로컬 계산만, 외부 호출 없음). 보낼 문장이 없으면 None."""
    draft, title = state.get('draft', ''), state.get('draft_title', '')
    sources = state.get('manual_sources', [])
    try:
        review = review_claims(draft, sources, title)
    except Exception:
        raise SubscriptionReviewError('LOCAL_REVIEW', '근거 후보를 다시 계산하지 못했습니다. 원고·자료를 확인하세요.') from None
    selections, skipped = plan(state, rows, review, root, provider)
    if not selections:
        return None, skipped
    ids = {cid for values in selections.values() for cid in values}
    candidates = {r['candidate']['candidate_id']: r['candidate'] for s in review['sentences'] for r in s['candidates']}
    chosen_sources = {candidates[cid]['source_id'] for cid in ids}
    try:
        _verify_public(root, [row for row in sources if row['source_id'] in chosen_sources])
        prepared = build_request(review, draft, sources, title, selections=selections, model=provider.request_model,
                                 context_radius=120, provenance=dict.fromkeys(chosen_sources, 'unchanged'))
        _sensitive(json.dumps(prepared['input'], ensure_ascii=False), public=True, contacts=True)
    except SemanticReviewError:
        raise SubscriptionReviewError('REQUEST', '대조 요청을 만들지 못했습니다. 선택 범위가 64KiB를 넘었을 수 있습니다.') from None
    except Exception:
        raise SubscriptionReviewError('NOT_PUBLIC', '공개 자료 확인 또는 민감정보 검사를 통과하지 못해 보내지 않습니다.') from None
    runner = RUNNERS[provider.key]
    args = provider.check_args(runner['run_args'](response_schema(), INSTRUCTIONS + SYSTEM_SUFFIX))
    prompt = json.dumps(prepared['input'], ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    summary = dict(recipient=provider.recipient, sentences=len(prepared['input']['claims']),
                   sources=len(chosen_sources), chars=len(prompt.decode('utf-8')))
    return dict(prepared=prepared, args=args, prompt=prompt, digest=_ledger_digest(args, prompt),
                provider=provider.key, summary=summary), skipped


def _resolve(provider, env, which):
    found = which(provider.executable, path=env.get('PATH'))
    if not found:
        raise SubscriptionReviewError('NOT_INSTALLED', 'claude 프로그램을 찾지 못했습니다. 집 PC에 Claude Code가 설치되어 있는지 확인하세요.')
    if os.name == 'nt' and Path(found).suffix.lower() != '.exe':
        # .cmd/.bat는 명령 해석기를 거치므로 인자(JSON 형식)가 안전하게 전달된다고 보장할 수 없다.
        raise SubscriptionReviewError('UNSAFE_EXECUTABLE', 'claude가 .exe 실행 파일이 아닙니다(.cmd 등). 공식 설치 프로그램으로 '
                                                          '설치한 claude.exe만 사용합니다.')
    return found


def execute(job, consent_id, *, runner=subprocess.run, which=shutil.which, environ=None, ledger=None):
    """동의 1번에 CLI 실행 1번. 실패하면 SubscriptionReviewError(자동 재시도·전환 없음)."""
    provider = active_provider(environ)
    if provider is None or provider.key != job['provider']:
        raise SubscriptionReviewError('DISABLED', '구독 AI 대조가 켜져 있지 않습니다. 실행 파일에서 켠 경우에만 쓸 수 있습니다.')
    steps = RUNNERS[provider.key]
    args = provider.check_args(list(job['args']))
    if _ledger_digest(args, job['prompt']) != job['digest']:
        raise SubscriptionReviewError('CHANGED', '보낼 내용이 바뀌었습니다. 다시 준비하세요.')
    env = provider.environment(os.environ if environ is None else environ)
    exe = _resolve(provider, env, which)
    with tempfile.TemporaryDirectory(prefix='aiblog-review-') as empty:
        try:
            status = runner([exe, *provider.check_args(steps['login_args']())], env=env, cwd=empty,
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=LOGIN_TIMEOUT)
            steps['login_ok'](status.stdout[:MAX_STDOUT].decode('utf-8', 'replace'))
        except ProviderError as error:
            raise SubscriptionReviewError(error.code, str(error)) from None
        except (OSError, subprocess.SubprocessError):
            raise SubscriptionReviewError('LOGIN_UNKNOWN', 'Claude 로그인 상태를 확인하지 못해 실행하지 않았습니다.') from None
        try:
            path = ledger or usage.ledger_path(provider)
            usage.ensure(path)
            usage.reserve(path, provider, request_id=consent_id, digest=job['digest'],
                          sentences=job['summary']['sentences'])
        except usage.UsageError as error:
            raise SubscriptionReviewError('USAGE', str(error)) from None

        def fail(code, message, state):
            try:
                usage.settle(path, consent_id, state)
            except usage.UsageError:
                pass
            return SubscriptionReviewError(code, message + ' 자동으로 다시 보내지 않습니다. 사람이 줄별로 판정하세요.')

        try:
            done = runner([exe, *args], input=job['prompt'], env=env, cwd=empty, capture_output=True,
                          timeout=steps['timeout'])
        except subprocess.TimeoutExpired:
            raise fail('TIMEOUT', f'{steps["timeout"]}초 안에 답이 오지 않아 중단했습니다(처리 여부 불명).', 'uncertain') from None
        except (OSError, subprocess.SubprocessError):
            raise fail('RUN_FAILED', 'claude 프로그램을 실행하지 못했습니다.', 'uncertain') from None
        if len(done.stdout or b'') > MAX_STDOUT:
            raise fail('OUTPUT_LIMIT', 'Claude 응답이 너무 커서 사용하지 않습니다.', 'invalid_result')
        try:
            text = steps['extract']((done.stdout or b'').decode('utf-8'))
            _sensitive(_response_scan(text), stage='response_safety', public=True, contacts=True)
            result = parse_response(semantic_envelope(text), job['prepared'])
        except ProviderError as error:
            raise fail(error.code, str(error), 'failed') from None
        except SemanticSourceError:
            raise fail('CITATION', 'AI가 인용한 구절이 보낸 원문과 정확히 일치하지 않아 결과 전체를 버렸습니다.', 'invalid_result') from None
        except SemanticReviewError:
            raise fail('RESULT_SCHEMA', 'AI 결과 형식이 규칙과 맞지 않아 결과 전체를 버렸습니다.', 'invalid_result') from None
        except Exception:
            raise fail('RESULT_UNKNOWN', 'AI 결과를 검사하지 못해 사용하지 않습니다.', 'invalid_result') from None
        try:
            usage.settle(path, consent_id, 'completed')
        except usage.UsageError as error:
            raise SubscriptionReviewError('USAGE', str(error)) from None
        return result


def store(state, provider, job, result):
    """검사를 통과한 결과를 문장별 의견으로 정리해 세션에만 둔다(최종 검수 기록과 별개)."""
    data = opinions(state, provider)
    claims = {c['sentence_id']: c for c in job['prepared']['input']['claims']}
    items = dict(data['items'])
    for sid, claim in claims.items():
        candidates = {c['candidate_id']: c for c in claim['candidates']}
        entries = []
        for assessment in result['ai_result']['assessments']:
            if assessment['sentence_id'] != sid:
                continue
            candidate = candidates[assessment['candidate_id']]
            entries.append(dict(outcome=assessment['outcome'], reason=assessment['reason'],
                                missing=list(assessment['missing_dimensions']), source_title=candidate['source_title'],
                                quotes=[q['text'] for q in assessment['citations']]))
        conflicts = [r['reason'] for r in result['ai_result']['source_relations']
                     if r['sentence_id'] == sid and r['content_relation'] == 'potential_conflict']
        items[sid] = dict(entries=entries, conflicts=conflicts,
                          at=datetime.now(timezone.utc).isoformat(timespec='seconds'))
    data['items'] = items
    data['runs'] = data.get('runs', 0) + 1
    state[OPINIONS] = data


# 문장별 대표 의견 규칙 (화면에는 '확인 필요'와 '검토 완료(문제 못 찾음)' 두 가지만 보인다)
# 1. 자료 간 충돌 가능성 또는 불일치 후보가 하나라도 있으면 → 확인 필요 (다른 구절이 일치여도 경고).
# 2. 그렇지 않고 일치 후보 구절이 하나라도 있으면 → 그 구절 기준으로 '검토 완료, AI가 문제를 찾지 못함'.
#    (다른 구절의 근거 부족·판단 불가는 그 구절이 덜 관련된 것일 뿐이라 경고하지 않는다.
#     다른 구절이 지적한 빠진 조건은 참고로만 함께 적는다.)
# 3. 일치 후보가 없으면 → 확인 필요. 사유는 부분 일치(빠진 조건) > 근거 부족 > 판단 불가 순으로 하나를 고른다.
# 의견이 하나도 없으면 판단 불가로 본다. 어느 경우든 [일치]·[수정 필요]는 사람이 누른다.
ATTENTION_REASONS = {
    'contradicts_in_context': '원문과 다르게 읽힐 수 있음',
    'omits_qualifications': '조건·범위가 빠졌을 수 있음',
    'insufficient_evidence': '원문 근거가 부족함',
    'undetermined': 'AI가 판단하지 못함',
}
FALLBACK = ('omits_qualifications', 'insufficient_evidence', 'undetermined')
NO_ISSUE = '검토 완료 · AI가 문제를 찾지 못함 · 원문을 보고 사람이 확정'


def verdict(item):
    """문장 하나의 대표 의견. attention(확인 필요 여부), outcome(대표 평가), shown(근거로 보여 줄 의견들)."""
    entries = item['entries']
    by = lambda name: [e for e in entries if e['outcome'] == name]
    contradicts = by('contradicts_in_context')
    if contradicts or item['conflicts']:
        return dict(attention=True, outcome='contradicts_in_context' if contradicts else 'conflict', shown=contradicts)
    supports = by('supports_in_context')
    if supports:
        return dict(attention=False, outcome='supports_in_context', shown=supports)
    for name in FALLBACK:
        if by(name):
            return dict(attention=True, outcome=name, shown=by(name))
    return dict(attention=True, outcome='undetermined', shown=[])


def headline(item):
    """한 문장의 대표 평가(규칙은 verdict 참고)."""
    return verdict(item)['outcome']


def needs_attention(item):
    return verdict(item)['attention']


def _missing(entries):
    names = []
    for entry in entries:
        names += [m for m in entry['missing'] if m not in names]
    return ', '.join(DIMENSION_LABELS.get(m, m) for m in names)


def row_text(item):
    """문장 아래에 보일 글. ('warning'|'caption', 글)."""
    v = verdict(item)
    lines = []
    if v['attention']:
        reasons = []
        if v['outcome'] in ATTENTION_REASONS:
            reason = ATTENTION_REASONS[v['outcome']]
            missing = _missing(v['shown'])
            reasons.append(reason + (f' (빠진 것: {missing})' if missing else ''))
        if item['conflicts']:
            reasons.append('자료끼리 내용이 다를 수 있음')
        head = '확인 필요 · ' + ' · '.join(reasons) + ' — AI 제안, 판정은 사람이'
        for entry in v['shown']:
            lines.append(f'{entry["source_title"]}: {entry["reason"]}' + _quote(entry))
        for reason in item['conflicts']:
            lines.append('자료 간 차이: ' + reason)
        return 'warning', '  \n'.join([head] + ['· ' + line for line in lines])
    head = NO_ISSUE
    others = _missing([e for e in item['entries'] if e['outcome'] == 'omits_qualifications'])
    if others:
        head += f' (참고: 다른 구절에서 빠진 것 지적: {others})'
    for entry in v['shown']:
        lines.append(f'{entry["source_title"]}' + _quote(entry))
    return 'caption', '  \n'.join([head] + ['· ' + line for line in lines])


def _quote(entry):
    return (' · 근거 구절(원문 위치 확인됨): ‘' + ' / '.join(entry['quotes']) + '’') if entry['quotes'] else ''


# ---------------------------------------------------------------- 화면 (간편 검수 안에서만 쓴다)

def _prepare_action(state, rows, root, provider):
    state.pop(MESSAGE, None)
    state.pop(PREVIEW, None)
    try:
        job, skipped = prepare(state, rows, root, provider)
    except (SubscriptionReviewError, ProviderError) as error:
        state[MESSAGE] = ('error', str(error))
        return
    if job is None:
        state[MESSAGE] = ('info', '보낼 문장이 없습니다. 의견이 이미 있거나, 공개 자료 근거가 없는 문장만 남았습니다.')
        return
    job['consent_id'] = str(uuid.uuid4())
    job['skipped'] = len(skipped)
    state[PREVIEW] = job


def _run_action(state, rows, root, provider, consent_id, consent_key):
    preview = state.get(PREVIEW)
    state.pop(MESSAGE, None)
    if not preview or preview.get('consent_id') != consent_id or state.get(consent_key) is not True:
        state[MESSAGE] = ('error', '동의를 먼저 체크하세요.')
        return
    state.pop(PREVIEW, None)  # 동의 1번 = 1회. 결과와 상관없이 다시 쓰지 않는다.
    try:
        fresh, _ = prepare(state, rows, root, provider)
        if fresh is None or fresh['digest'] != preview['digest']:
            raise SubscriptionReviewError('CHANGED', '준비한 뒤 원고·자료가 바뀌었습니다. 다시 준비하세요.')
        result = execute(preview, consent_id)
    except (SubscriptionReviewError, ProviderError) as error:
        state[MESSAGE] = ('error', str(error))
        return
    store(state, provider, preview, result)
    state[MESSAGE] = ('success', f'AI 의견 {preview["summary"]["sentences"]}문장을 받았습니다. 각 줄의 판정은 직접 하세요.')


def render_panel(state, rows, root, *, guard=lambda f, *a: (lambda: f(*a))):
    """② 문장별 대조 위에 놓는 'AI 의견 받기' 칸. 공급자가 꺼져 있으면 아무것도 그리지 않는다."""
    provider = active_provider()
    if provider is None or rows is None:
        return
    import streamlit as st
    from workspace_ui import action_button, widget_key

    data = opinions(state, provider)
    with st.container(border=True):
        st.markdown(f'**AI 의견 받기 · {provider.label}**')
        st.caption('AI 의견은 제안일 뿐입니다. [일치]·[수정 필요]는 사람이 원문을 보고 직접 누르세요. '
                   'AI 의견은 최종 검수 기록에 들어가지 않습니다. 버튼 1번에 최대 3문장, 실패해도 자동으로 다시 보내지 않습니다.')
        warning = same_vendor_warning(provider)
        if warning:
            st.warning(warning)
        total = len(rows)
        st.caption(f'사실 문장 {total}개 중 AI 의견이 있는 문장 {sum(r["sentence"]["sentence_id"] in data["items"] for r in rows)}개')
        attention = [r for r in rows if (item := data['items'].get(r['sentence']['sentence_id'])) and needs_attention(item)]
        if attention:
            st.warning('확인 필요 문장: ' + ', '.join(f'문장 {r["number"]}' for r in attention)
                       + ' (AI가 다르게 읽힐 수 있음·조건 누락·근거 부족·판단 불가로 봄)')
        message = state.get(MESSAGE)
        if message:
            getattr(st, message[0])(message[1])
        preview = state.get(PREVIEW)
        if preview is None:
            action_button(st.button, 'AI에 보낼 문장 준비 (보내지 않음)', key='subscription_prepare',
                          on_click=guard(_prepare_action, state, rows, root, provider))
            return
        summary = preview['summary']
        st.info(f'받는 곳: {summary["recipient"]} · 문장 {summary["sentences"]}개 · 자료 {summary["sources"]}개 · '
                f'보낼 글자 수 {summary["chars"]:,}자'
                + (f' · 이번에 보내지 않는 문장 {preview["skipped"]}개(공개 자료 근거 없음 등)' if preview['skipped'] else ''))
        with st.expander('보낼 내용 전체 보기'):
            st.json(preview['prepared']['input'])
        consent_key = widget_key(state, 'subscription_consent_' + preview['consent_id'])
        st.checkbox(CONSENT, key=consent_key)
        cols = st.columns([4, 3, 3])
        with cols[0]:
            action_button(st.button, '동의하고 AI 의견 받기 (1회)', key='subscription_run_' + preview['consent_id'],
                          type='primary', disabled=state.get(consent_key) is not True,
                          on_click=guard(_run_action, state, rows, root, provider, preview['consent_id'], consent_key))
        with cols[1]:
            action_button(st.button, '취소', key='subscription_cancel_' + preview['consent_id'],
                          on_click=guard(lambda: state.pop(PREVIEW, None)))


def render_row(state, sentence_id):
    """문장 한 줄 아래의 AI 의견(있을 때만)."""
    provider = active_provider()
    if provider is None:
        return
    item = opinions(state, provider)['items'].get(sentence_id)
    if not item:
        return
    import streamlit as st
    kind, text = row_text(item)
    getattr(st, kind)(text)
