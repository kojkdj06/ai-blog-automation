from workspace_ui import action_button, bind
"""Live review controls and explicit archival into the current work."""
from work_topic import draft_pending, transition_pending, request_owner, owns_response
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import uuid

from claim_review import review_claims, validate_review
from final_review import SemanticFailure, review_revision
from manual_sources import revision
from openai_review import OpenAIReviewError, prepare_review, run_review
import openai_work
import gemini_operating as gemini
from ai_mode import legacy_openai_enabled
from semantic_review import validate_result
from recovery_restore import restore_incomplete
from semantic_records import (SemanticRecordError, append_record, create_record,
                              evaluate_currentness, validate_records)
from storage import AI_REVIEW_RECORDS


OUTCOME_LABELS = {
    'supports_in_context': '제공 문맥에서 뒷받침하는 것으로 보임 — 사실 확인 아님',
    'omits_qualifications': '조건·범위 누락 의심',
    'contradicts_in_context': '제공 문맥과 모순 의심',
    'insufficient_evidence': '근거 부족',
    'undetermined': '판단 불가',
}


def reset(state):
    for key in list(state):
        if key.startswith('semantic_'):
            del state[key]
    state['semantic_epoch'] = str(uuid.uuid4())


def restore_keys(state):
    # Streamlit trigger/button values cannot be assigned during transaction rollback.
    # Remove the epoch instead; old buttons disappear when widgets are rebuilt.
    return tuple(k for k in state if k.startswith('semantic_') and not
                 re.fullmatch(r'semantic_(local|prepare|execute|retry|ack|archive)_[0-9a-f-]{36}',k))


def identity(state):
    values=[state.get('active_work_id'),state.get('draft',''),state.get('draft_title',''),
            revision(state.get('manual_sources',[])),
            os.environ.get('OPENAI_REVIEW_MODEL','') if legacy_openai_enabled() else gemini.MODEL]
    return hashlib.sha256(json.dumps(values,ensure_ascii=False).encode()).hexdigest()


def synchronize(state):
    """Before own widgets/callbacks: never carry ownership across work changes."""
    if restore_incomplete(state):
        return False
    try:
        current=identity(state)
    except Exception:
        reset(state)
        state['semantic_error']='검토 입력 자료가 올바르지 않습니다. 자료를 확인하세요.'
        return False
    if state.get('semantic_owner')!=current:
        reset(state)
        state['semantic_owner']=current
        return False
    return True


def clear_request(state):
    if 'semantic_consent_epoch' in state:
        state.pop('semantic_consent_' + state['semantic_consent_epoch'], None)
    for key in ('semantic_preview', 'semantic_result', 'semantic_ack_revision', 'semantic_ack_at',
                'semantic_ack_record_id', 'semantic_consent_revision', 'semantic_error', 'semantic_archive_error',
                'semantic_budget_preview', 'semantic_budget_error', 'semantic_budget_permit'):
        state.pop(key,None)
    state['semantic_consent_epoch']=str(uuid.uuid4())
    # A running attempt is never made retryable by an ordinary widget change.


def _review_binding(state):
    return review_revision(state), state['semantic_epoch']


def _fail_review(state, binding, stage, message):
    clear_request(state)
    state['semantic_error'] = message
    if binding != _review_binding(state):
        return
    previous = state.get('semantic_failure')
    if (isinstance(previous, SemanticFailure) and not previous.resolved and previous.stage == 'result'
            and (previous.revision, previous.semantic_epoch) == binding):
        stage = 'result'  # Preparing a new request does not repair an invalidated result.
    state['semantic_failure'] = SemanticFailure(*binding, stage, state['semantic_consent_epoch'])


def _resolve_review_failure(state, binding, *, result_validated=False):
    failure = state.get('semantic_failure')
    if (isinstance(failure, SemanticFailure) and not failure.resolved
            and (failure.revision, failure.semantic_epoch) == binding == _review_binding(state)
            and (failure.stage == 'preflight' or result_validated)):
        # Keep the event so the final review can revoke checks even if the error
        # cleared before it was rendered.
        state['semantic_failure'] = replace(failure, resolved=True)


def options(state):
    epoch=state['semantic_epoch']
    claims=state.get('semantic_claims_'+epoch,[])
    selections={sid:state.get('semantic_candidates_'+epoch+'_'+sid,[]) for sid in claims}
    radius=state.get('semantic_radius_'+epoch,120)
    return selections,radius


def prepare_current(state,root):
    selections,radius=options(state)
    if not legacy_openai_enabled():
        return gemini.prepare_review(state['semantic_review'], state.get('draft',''), state.get('manual_sources',[]),
                                     state.get('draft_title',''), selections=selections, context_radius=radius, root=root)
    return prepare_review(state['semantic_review'],state.get('draft',''),state.get('manual_sources',[]),
                          state.get('draft_title',''),selections=selections,context_radius=radius,
                          provenance_root=root)


def external_mode():
    return 'OpenAI 실제 외부 전송' if legacy_openai_enabled() else gemini.REVIEW_MODE


def allowed(state):
    return state.get('semantic_mode_'+state['semantic_epoch']) == external_mode()


def _archive(state, root, token):
    state.pop('semantic_archive_error', None)
    try:
        confirmed_revision = state.get('semantic_ack_revision')
        if not confirmed_revision or not token or state.get('semantic_ack_record_id') != token:
            raise SemanticRecordError('현재 AI 결과를 먼저 사람이 확인해야 합니다.')
        current = prepare_current(state, root)
        selections, radius = options(state)
        provenance = {candidate['source_id']: candidate['provenance_status']
                      for claim in current['input']['claims'] for candidate in claim['candidates']}
        record = create_record(
            state['semantic_result'], state['semantic_review'], state.get('draft', ''),
            state.get('manual_sources', []), state.get('draft_title', ''),
            selections=selections, model=json.loads(current['body'])['model'], context_radius=radius,
            provenance=provenance, record_id=state['semantic_ack_record_id'],
            created_at=datetime.now(timezone.utc).isoformat(), origin_work_id=state['active_work_id'],
            confirmed_at=state['semantic_ack_at'], confirmed_revision=confirmed_revision, standard_tier=True)
        state[AI_REVIEW_RECORDS] = append_record(state.get(AI_REVIEW_RECORDS), record)
        state['semantic_archived_record_id'] = record['record_id']
    except SemanticRecordError as error:
        state['semantic_archive_error'] = str(error)
    except (ValueError, KeyError, OSError):
        state['semantic_archive_error'] = '현재 AI 결과 또는 입력·원본 상태를 다시 확인하세요.'


def action(state,root,name,token=None, *, widget_epoch=None, result_guard=None, dispatch_guard=None):
    """Callbacks run before Streamlit's script; repeat recovery/owner gates here."""
    import streamlit as st
    if transition_pending(state) or draft_pending(state):
        return
    owner = request_owner(state)
    if restore_incomplete(state):
        st.stop()
        return
    if not synchronize(state):
        return
    if widget_epoch is not None and widget_epoch != state['semantic_epoch']:
        return
    if name in ('consent', 'execute') and token is not None and token != state.get('semantic_consent_epoch'):
        return
    if name == 'archive':
        _archive(state, root, token)
        return
    if name=='changed':
        clear_request(state)
        return
    if name=='retry':
        if state.get('semantic_attempt',{}).get('phase')=='running':
            return
        state.pop('semantic_attempt',None)
        clear_request(state)
        return
    if name=='local':
        clear_request(state)
        try:
            state['semantic_review']=review_claims(state.get('draft',''),state.get('manual_sources',[]),state.get('draft_title',''))
        except Exception:
            state['semantic_error']='로컬 검토에 실패했습니다. 입력 형식과 처리량 제한을 확인하세요.'
        return
    binding = _review_binding(state)
    legacy = legacy_openai_enabled()
    stage = 'preflight'
    attempt = None
    try:
        current=prepare_current(state,root)  # mandatory fresh read-only provenance check
        if name=='preview':
            if not allowed(state): return
            clear_request(state)
            _resolve_review_failure(state, binding)
            state['semantic_preview']=current
            if current['input']['claims'] and legacy:
                try:
                    state['semantic_budget_preview'] = openai_work.prepare(
                        state, 'review', current['body'], state['semantic_consent_epoch'])
                except ValueError as failure:
                    state['semantic_budget_error'] = str(failure)
        elif name=='consent':
            if not allowed(state): return
            key='semantic_consent_'+state.get('semantic_consent_epoch','')
            preview=state.get('semantic_preview')
            state.pop('semantic_consent_revision', None)
            previous = state.pop('semantic_budget_permit', None)
            budget_preview = state.get('semantic_budget_preview')
            if state.get(key) is not True:
                if previous and budget_preview and not budget_preview.reuse:
                    try:
                        openai_work.cancel(state, previous.approval)
                    except openai_work.BudgetError as failure:
                        state['semantic_budget_error'] = str(failure)
                    else:
                        clear_request(state)
                return
            if preview and preview['request_revision']==current['request_revision'] and state.get(key) is True:
                if current['input']['claims']:
                    try:
                        if legacy:
                            if budget_preview is None:
                                return
                            state['semantic_budget_permit'] = openai_work.consent(state, budget_preview, current['body'])
                        else:
                            state['semantic_budget_permit'] = gemini.approve(
                                current['wire'], state['semantic_consent_epoch'], public_confirmed=state.get(key))
                    except ValueError as failure:
                        state['semantic_budget_error'] = str(failure)
                        return
                state['semantic_consent_revision']=current['request_revision']
        elif name=='execute':
            if not allowed(state) or state.get('semantic_attempt') is not None: return
            if (state.get('semantic_preview',{}).get('request_revision')!=current['request_revision'] or
                    state.get('semantic_consent_revision')!=current['request_revision']):
                clear_request(state)
                return
            permit = None
            if current['input']['claims'] and legacy:
                try:
                    permit = openai_work.permit(state, state.pop('semantic_budget_permit', None), current['body'])
                except ValueError as failure:
                    state.pop('semantic_consent_revision', None)
                    state['semantic_budget_error'] = str(failure)
                    return
            stage = 'result'
            attempt = {'phase':'running','revision':current['request_revision'], 'review_binding': binding}
            state['semantic_attempt'] = attempt
            state.pop('semantic_consent_revision',None)
            if legacy:
                selections,radius=options(state)
                result=run_review(state['semantic_review'],state.get('draft',''),state.get('manual_sources',[]),
                                  state.get('draft_title',''),selections=selections,context_radius=radius,
                                  allow_network=True,consent_revision=current['request_revision'],provenance_root=root,permit=permit,
                                  dispatch_guard=dispatch_guard)
            else:
                result = gemini.send_review(current, state.pop('semantic_budget_permit', None),
                                            dispatch_guard=dispatch_guard)
            with result_guard() if result_guard else nullcontext(True) as active:
                if not active:
                    if state.get('semantic_attempt') == attempt:
                        state['semantic_attempt'] = {'phase': 'discarded'}
                    return
                if (not owns_response(state, owner) or draft_pending(state)
                        or state.get('semantic_attempt') != attempt or binding != _review_binding(state)):
                    return
                if permit is not None and openai_work.refresh(state) != permit.approval:
                    raise OpenAIReviewError('검토 중 작업 또는 승인 범위가 변경되어 결과를 사용하지 않습니다.')
                latest=prepare_current(state,root)
                state['semantic_result']=validate_result(result,latest)
                _resolve_review_failure(state, binding, result_validated=True)
                state['semantic_attempt']={'phase':'succeeded','revision':current['request_revision']}
        elif name=='ack':
            stage = 'result'
            result=validate_result(state['semantic_result'],current)
            if token==result['request_revision'] and state.get('semantic_ack_revision') != token:
                state['semantic_ack_revision']=token
                state['semantic_ack_at']=datetime.now(timezone.utc).isoformat()
                state['semantic_ack_record_id']=str(uuid.uuid4())
    except Exception as failure:
        with result_guard() if result_guard else nullcontext(True) as active:
            if not active:
                if attempt is not None and state.get('semantic_attempt') == attempt:
                    state['semantic_attempt'] = {'phase': 'discarded'}
                return
            if not owns_response(state, owner) or (attempt is not None and state.get('semantic_attempt') != attempt):
                return
            if attempt is not None:
                state['semantic_attempt'] = {'phase': 'failed'}
            detail = (str(failure) if isinstance(failure, (OpenAIReviewError, gemini.GeminiError)) else
                      '검토를 중단했습니다. 모델 설정·원본 추적·입력 변경·응답 오류를 확인하세요. 자동 재시도하지 않습니다.')
            if isinstance(failure, gemini.GeminiDiagnosticError) and failure.details:
                detail += '\n' + json.dumps(failure.details, ensure_ascii=False, indent=2)
            _fail_review(state, binding, stage, detail)


def refresh_view(state, root):
    """Refresh ownership, interruption and request provenance even off-screen."""
    synchronize(state)
    attempt = state.get('semantic_attempt', {})
    if attempt.get('phase') == 'running':
        state['semantic_attempt'] = {'phase': 'uncertain'}
        binding = attempt.get('review_binding') or _review_binding(state)
        _fail_review(state, binding, 'result', 'AI 요청 처리 여부를 확인할 수 없습니다.')
    review = state.get('semantic_review')
    if review is None:
        return None, None, None, None
    try:
        validate_review(review, state.get('draft',''), state.get('manual_sources',[]), state.get('draft_title',''))
    except Exception:
        reset(state)
        state['semantic_error'] = '입력이 변경되었습니다. 로컬 검토를 다시 실행하세요.'
        return None, None, None, None
    current = None
    preview=state.get('semantic_preview')
    if preview:
        binding = _review_binding(state)
        try:
            current=prepare_current(state,root)
            if current['request_revision']!=preview['request_revision']: raise ValueError()
        except Exception:
            stage = 'result' if state.get('semantic_result') is not None else 'preflight'
            _fail_review(state, binding, stage, '전송 내용 또는 원본 상태가 변경되었습니다. 다시 확인하세요.')
            preview=None
    result=state.get('semantic_result')
    if result:
        binding = _review_binding(state)
        try:
            current=prepare_current(state,root)
            result=validate_result(result,current)
        except Exception:
            _fail_review(state, binding, 'result', '현재 입력에 유효하지 않은 AI 결과를 표시하지 않습니다.')
            result=None
    return review, preview, result, current


def render(state, root, *, prepared_view=None):
    import streamlit as st
    if restore_incomplete(state):
        return
    review, preview, result, current = prepared_view if prepared_view is not None else refresh_view(state, root)
    epoch=state['semantic_epoch']
    callback=lambda name,token=None: action(state,root,name,token,widget_epoch=epoch)
    st.subheader('Python 4A 근거·수치 검토')
    action_button(st.button, '4A 로컬 검토 실행',key='semantic_local_'+epoch,on_click=callback,args=('local',))
    if review is None:
        st.caption('로컬 검토부터 실행하세요. 외부 API를 호출하지 않습니다.')
        if state.get('semantic_error'):
            st.error(state['semantic_error'])
        return
    for number,sentence in enumerate(review['sentences'],1):
        with st.expander('4A 주장 '+str(number)):
            st.text(sentence['text'])
            st.text(sentence['label'])
            for reason in sentence['reasons']: st.text(reason)
            for record in sentence['candidates']:
                c=record['candidate']
                st.text('자료: '+c['title']+' / '+c['classification']['status'])
                st.text('구절: '+c['excerpt'])
                st.text('출처 연결: '+record['source_link']['status'])
                st.text(record['numeric_review']['label']+' — '+record['numeric_review']['reason'])
    with st.expander('4A 전체 상세 JSON'):
        st.json(review)
    legacy = legacy_openai_enabled()
    st.subheader('OpenAI 의미 대조' if legacy else 'Gemini 무료 의미 대조')
    st.warning('AI 판단은 사실 검증·게시 승인이 아닙니다. 제공 문맥이 주장을 뒷받침하는 것으로 보여도 사람의 확인이 필요합니다.')
    st.caption('검토 상태와 사람 확인은 세션에 표시됩니다. 보관하려면 확인한 결과를 과거 기록에 추가하세요.')
    mode=bind(st.radio, '의미 대조 실행 모드',['외부 전송 꺼짐 (기본)',external_mode()],
                  key='semantic_mode_'+epoch,on_change=callback,args=('changed',))
    sentences={s['sentence_id']:s for s in review['sentences']}
    selected=bind(st.multiselect, '전송할 주장 (최대 3개)',list(sentences),max_selections=3,
                 format_func=lambda sid:sentences[sid]['text'],key='semantic_claims_'+epoch,
                 on_change=callback,args=('changed',))
    for sid in selected:
        candidates={c['candidate']['candidate_id']:c['candidate'] for c in sentences[sid]['candidates']}
        st.text('후보 선택 대상 주장: '+sentences[sid]['text'])
        bind(st.multiselect, 'AI 전송 후보 (최대 3개)',list(candidates),max_selections=3,
                       format_func=lambda cid:candidates[cid]['title']+' · '+candidates[cid]['excerpt'],
                       key='semantic_candidates_'+epoch+'_'+sid,on_change=callback,args=('changed',))
        if not candidates: st.info('후보 없음: 근거 부족으로 로컬 처리하며 해당 주장은 AI에 보내지 않습니다.')
    bind(st.radio, '근거 문맥 반경',[120,400],key='semantic_radius_'+epoch,on_change=callback,args=('changed',))
    if mode == external_mode():
        st.warning('제목·주장·자료 구절과 문맥이 외부로 전송됩니다. 비용이 발생할 수 있습니다.' if legacy else
                   '제목·주장·자료 구절과 문맥이 Gemini로 전송됩니다. 공개 자료만 사용하세요.')
        action_button(st.button, '실제 전송 미리보기 생성',key='semantic_prepare_'+epoch,on_click=callback,args=('preview',))
    if preview:
        wire = preview.get('wire', preview['body'] if legacy else None)
        if wire is not None:
            st.caption('모델: ' + json.loads(preview['body'])['model'] + ' / 전송 크기: ' + str(len(wire)) + ' bytes')
        sent_ids = {claim['sentence_id'] for claim in preview['input']['claims']}
        if unsent := len(sentences) - len(sent_ids):
            st.warning(f'AI 요청에 포함되지 않은 주장 {unsent}건이 있습니다. '
                       '선택하지 않았거나 후보가 없는 주장은 원문과 별도로 대조하세요.')
        st.text('원고 제목: '+preview['input']['draft_title'])
        for s in preview['input']['claims']:
            st.text('선택 주장: '+s['text'])
            for c in s['candidates']:
                st.text('자료 제목: '+c['source_title'])
                st.text('근거 구절: '+c['excerpt']['text'])
                st.text('전송 문맥 전체: '+c['context']['text'])
                st.caption('원본 추적: '+c['provenance_status'])
                if c['provenance_status']=='modified_since_registration':
                    st.warning('등록 이후 수정됨 — 원본과 현재 등록 텍스트가 달라 추가 확인이 필요합니다.')
        if wire is not None:
            with st.expander('실제 전송 JSON 전체 (인증 헤더 제외)'):
                st.json(json.loads(wire))
        budget_preview = state.get('semantic_budget_preview')
        if budget_preview and not state.get('semantic_budget_error'):
            try:
                openai_work.render_cost(st, 'review', preview['body'], budget_preview)
            except openai_work.BudgetError as failure:
                state['semantic_budget_error'] = str(failure)
        budget_error = state.get('semantic_budget_error')
        if not legacy and wire is not None:
            try:
                st.caption(gemini.quota_status())
            except gemini.GeminiError as failure:
                budget_error = str(failure)
        if budget_error:
            st.error(budget_error)
        if not preview['input']['claims']:
            label = '근거 후보가 없어 외부 전송 없이 로컬로 처리합니다.'
        elif not legacy:
            label = gemini.PUBLIC_CONSENT
        elif budget_preview and budget_preview.reuse:
            label = '이 사실 검토 요청의 실제 전송 내용을 확인했습니다.'
        else:
            label = '전송 범위와 비용 한도를 확인했으며 이 작업의 OpenAI 호출을 승인합니다.'
        consent_epoch = state['semantic_consent_epoch']
        bind(st.checkbox, label, key='semantic_consent_'+consent_epoch,
             on_change=callback, args=('consent', consent_epoch), disabled=bool(budget_error))
        action_button(st.button, 'AI 의미 대조 실행', key='semantic_execute_'+epoch,
                      on_click=callback, args=('execute', consent_epoch),
                      disabled=bool(budget_error) or state.get('semantic_consent_revision')!=preview['request_revision']
                      or state.get('semantic_attempt') is not None)
    attempt = state.get('semantic_attempt')
    error = state.get('semantic_error')
    if attempt:
        phase = attempt['phase']
        if phase in ('failed', 'uncertain'):
            label = '실패' if phase == 'failed' else '처리 여부를 확인할 수 없음'
            st.error('AI 의미 검토 ' + label + '. 입력·원본 상태와 API 사용량을 먼저 확인하세요. '
                     '자동 재시도하지 않으며 새 요청에는 별도 동의가 필요합니다.')
            if error:
                with st.expander('오류 상세', expanded=False):
                    st.text(error)
        elif error:
            st.error(error)
        elif result:
            st.info('의미 대조 결과를 받았습니다. 아래 인용과 판단을 확인하세요.')
        action_button(st.button, '새 요청 준비 (새 동의 필요)',key='semantic_retry_'+epoch,on_click=callback,args=('retry',))
    elif error:
        st.error(error)
    if result:
        st.subheader('AI 보조 결과 — 사람의 추가 확인 필요')
        claims={s['sentence_id']:s for s in current['input']['claims']}
        for assessment in result['ai_result']['assessments']:
            st.text('검토 주장: '+claims[assessment['sentence_id']]['text'])
            st.text(OUTCOME_LABELS[assessment['outcome']])
            st.text('누락 항목: '+', '.join(assessment['missing_dimensions']))
            st.text('AI 설명: '+assessment['reason'])
            for citation in assessment['citations']:
                st.text('정확한 인용: '+citation['text'])
                st.caption(f'원문 위치: {citation["start"]}:{citation["end"]}')
        if result['ai_result']['source_relations']:
            st.info('자료 간 관계와 잠재 충돌은 아래 상세에서 확인하세요.')
        for local in result['local_results']:
            st.info('후보 없음 — 근거가 부족해 로컬에서만 확인했습니다.')
        with st.expander('AI 결과 상세 · 자료 관계, 식별자 및 JSON', expanded=False):
            st.json(result)
        action_button(st.button, '이 결과를 사람이 확인함 (승인 아님)',key='semantic_ack_'+epoch,on_click=callback,
                  args=('ack',result['request_revision']))
        if state.get('semantic_ack_revision') == result['request_revision']:
            st.info('현재 결과를 확인했습니다. 게시 승인과 무관합니다.')
            if result['execution'] == 'ai_assisted':
                archived = state.get('semantic_archived_record_id') == state['semantic_ack_record_id']
                action_button(st.button, '확인한 AI 검토 결과를 과거 기록으로 추가', key='semantic_archive_'+epoch,
                          on_click=callback, args=('archive', state['semantic_ack_record_id']), disabled=archived)
                if archived:
                    st.caption('현재 편집 작업에 과거 기록을 추가했습니다. 파일에 보관하려면 1단계에서 '
                               '작업을 저장하세요. 자동 저장은 복구용입니다.')
    if state.get('semantic_archive_error'):
        st.error(state['semantic_archive_error'])
    st.caption('승인 상태는 현재 작업에 연결됩니다. 재실행하기 전에 사용량과 이전 요청 상태를 확인하세요.')

    return review, result


def render_records(state):
    import streamlit as st
    if restore_incomplete(state) or AI_REVIEW_RECORDS not in state:
        return
    with st.expander('과거 AI 검토 기록 · 상세 정보', expanded=False):
        if not st.checkbox('과거 AI 검토 기록 보기', key='show_ai_review_records'):
            return
        st.caption('과거 AI 검토 기록은 참고용입니다. 현재 사실 검증·게시 승인과 무관하며 AI를 다시 실행하지 않습니다.')
        try:
            records = validate_records(state[AI_REVIEW_RECORDS])['records']
            for record in reversed(records):
                current = evaluate_currentness(record, state.get('draft', ''),
                                               state.get('manual_sources', []), state.get('draft_title', ''))
                claims = {claim['sentence_id']: claim for claim in record['claims']}
                with st.expander('과거 AI 검토 기록 · ' + record['created_at']):
                    st.text('모델: ' + record['model'])
                    st.text('알고리즘: ' + record['review_algorithm'] + ' / ' + record['semantic_algorithm'])
                    st.text('당시 사용자 확인 시각: ' + record['confirmed_at'])
                    if current['input_match']:
                        st.info('기록 당시와 현재 원고·등록 자료 버전이 일치합니다. 이번 열람에서 웹 원본 재확인과 사실 검증은 수행하지 않았습니다.')
                    else:
                        st.warning('현재 원고·자료와의 일치를 확인하지 못했습니다. 재검토가 필요합니다.')
                    for assessment in record['ai_result']['assessments']:
                        claim = claims[assessment['sentence_id']]
                        st.text('검토 문장: ' + claim['text'])
                        for candidate in claim['candidates']:
                            st.text('근거 후보: ' + candidate['source_title'])
                            st.text(candidate['context']['text'])
                            st.text('원본 관찰 상태: ' + candidate['provenance_status'])
                        st.text('AI 판단: ' + OUTCOME_LABELS[assessment['outcome']])
                        st.text('설명: ' + assessment['reason'])
                        for citation in assessment['citations']:
                            st.text('당시 AI 인용: ' + citation['text'])
                    if record['ai_result']['source_relations']:
                        st.json(record['ai_result']['source_relations'])
        except SemanticRecordError as error:
            st.error(str(error))
