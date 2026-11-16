"""Session-only review workflow; no persistence, approval writes or automatic POST."""
import hashlib
import json
import os
import re
import uuid

from claim_review import review_claims, validate_review
from manual_sources import revision
from openai_review import prepare_review, run_review
from semantic_review import validate_result
from recovery_restore import restore_incomplete


def reset(state):
    for key in list(state):
        if key.startswith('semantic_'):
            del state[key]
    state['semantic_epoch'] = str(uuid.uuid4())


def restore_keys(state):
    # Streamlit trigger/button values cannot be assigned during transaction rollback.
    # Remove the epoch instead; old buttons disappear when widgets are rebuilt.
    return tuple(k for k in state if k.startswith('semantic_') and not
                 re.fullmatch(r'semantic_(local|prepare|execute|retry|ack)_[0-9a-f-]{36}',k))


def identity(state):
    values=[state.get('active_work_id'),state.get('draft',''),state.get('draft_title',''),
            revision(state.get('manual_sources',[])),os.environ.get('OPENAI_REVIEW_MODEL','')]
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
    for key in ('semantic_preview','semantic_result','semantic_ack_revision','semantic_consent_revision','semantic_error'):
        state.pop(key,None)
    state['semantic_consent_epoch']=str(uuid.uuid4())
    # A running attempt is never made retryable by an ordinary widget change.


def options(state):
    epoch=state['semantic_epoch']
    claims=state.get('semantic_claims_'+epoch,[])
    selections={sid:state.get('semantic_candidates_'+epoch+'_'+sid,[]) for sid in claims}
    radius=state.get('semantic_radius_'+epoch,120)
    return selections,radius


def prepare_current(state,root):
    selections,radius=options(state)
    return prepare_review(state['semantic_review'],state.get('draft',''),state.get('manual_sources',[]),
                          state.get('draft_title',''),selections=selections,context_radius=radius,
                          provenance_root=root)


def allowed(state):
    return state.get('semantic_mode_'+state['semantic_epoch'])=='OpenAI 실제 외부 전송'


def action(state,root,name,token=None):
    """Callbacks run before Streamlit's script; repeat recovery/owner gates here."""
    import streamlit as st
    if restore_incomplete(state):
        st.stop()
        return
    if not synchronize(state):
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
    try:
        current=prepare_current(state,root)  # mandatory fresh read-only provenance check
        if name=='preview':
            if not allowed(state): return
            clear_request(state)
            state['semantic_preview']=current
        elif name=='consent':
            if not allowed(state): return
            key='semantic_consent_'+state.get('semantic_consent_epoch','')
            preview=state.get('semantic_preview')
            if preview and preview['request_revision']==current['request_revision'] and state.get(key) is True:
                state['semantic_consent_revision']=current['request_revision']
            else: state.pop('semantic_consent_revision',None)
        elif name=='execute':
            if not allowed(state) or state.get('semantic_attempt') is not None: return
            if (state.get('semantic_preview',{}).get('request_revision')!=current['request_revision'] or
                    state.get('semantic_consent_revision')!=current['request_revision']):
                clear_request(state)
                return
            state['semantic_attempt']={'phase':'running','revision':current['request_revision']}
            state.pop('semantic_consent_revision',None)  # consume BEFORE potentially paid call
            state.pop('semantic_result',None)
            selections,radius=options(state)
            result=run_review(state['semantic_review'],state.get('draft',''),state.get('manual_sources',[]),
                              state.get('draft_title',''),selections=selections,context_radius=radius,
                              allow_network=True,consent_revision=current['request_revision'],provenance_root=root)
            latest=prepare_current(state,root)
            state['semantic_result']=validate_result(result,latest)
            state['semantic_attempt']={'phase':'succeeded','revision':current['request_revision']}
        elif name=='ack':
            result=validate_result(state['semantic_result'],current)
            if token==result['request_revision']:
                state['semantic_ack_revision']=token
    except Exception:
        if name=='execute' and state.get('semantic_attempt',{}).get('phase')=='running':
            state['semantic_attempt']={'phase':'failed'}
        clear_request(state)
        state['semantic_error']='검토를 중단했습니다. 모델 설정·원본 추적·입력 변경·응답 오류를 확인하세요. 자동 재시도하지 않습니다.'


def render(state,root):
    import streamlit as st
    if restore_incomplete(state): return
    synchronize(state)
    if state.get('semantic_attempt',{}).get('phase')=='running':
        state['semantic_attempt']={'phase':'uncertain'}
        clear_request(state)
    epoch=state['semantic_epoch']
    callback=lambda name,token=None: action(state,root,name,token)
    st.subheader('Python 4A 근거·수치 검토')
    st.button('4A 로컬 검토 실행',key='semantic_local_'+epoch,on_click=callback,args=('local',))
    review=state.get('semantic_review')
    if review is None:
        st.caption('로컬 검토부터 실행하세요. 외부 API를 호출하지 않습니다.')
        if state.get('semantic_error'): st.error(state['semantic_error'])
        return
    try: validate_review(review,state.get('draft',''),state.get('manual_sources',[]),state.get('draft_title',''))
    except Exception:
        reset(state)
        st.warning('입력이 변경되었습니다. 로컬 검토를 다시 실행하세요.')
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
    st.subheader('OpenAI 의미 대조 — 실제 외부 전송')
    st.warning('AI 판단은 사실 검증·게시 승인이 아닙니다. supports_in_context도 사람의 확인이 필요합니다.')
    st.caption('AI 결과·사람 확인은 현재 세션에만 유지되며 수동 저장·자동 저장·복구본에 포함되지 않습니다.')
    mode=st.radio('의미 대조 실행 모드',['외부 전송 꺼짐 (기본)','OpenAI 실제 외부 전송'],
                  key='semantic_mode_'+epoch,on_change=callback,args=('changed',))
    sentences={s['sentence_id']:s for s in review['sentences']}
    selected=st.multiselect('전송할 주장 (최대 3개)',list(sentences),max_selections=3,
                 format_func=lambda sid:sentences[sid]['text'],key='semantic_claims_'+epoch,
                 on_change=callback,args=('changed',))
    for sid in selected:
        candidates={c['candidate']['candidate_id']:c['candidate'] for c in sentences[sid]['candidates']}
        st.text('후보 선택 대상 주장: '+sentences[sid]['text'])
        st.multiselect('AI 전송 후보 (최대 3개)',list(candidates),max_selections=3,
                       format_func=lambda cid:candidates[cid]['title']+' · '+candidates[cid]['excerpt'],
                       key='semantic_candidates_'+epoch+'_'+sid,on_change=callback,args=('changed',))
        if not candidates: st.info('후보 없음: 근거 부족으로 로컬 처리하며 해당 주장은 AI에 보내지 않습니다.')
    st.radio('근거 문맥 반경',[120,400],key='semantic_radius_'+epoch,on_change=callback,args=('changed',))
    if mode=='OpenAI 실제 외부 전송':
        st.warning('제목·주장·자료 제목·구절·주변 문맥이 OpenAI로 전송되며 비용이 발생할 수 있습니다. 개인정보가 있으면 전송 대상을 제외하세요. 짧은 자료는 문맥에 전체가 포함될 수 있습니다.')
        st.button('실제 전송 미리보기 생성',key='semantic_prepare_'+epoch,on_click=callback,args=('preview',))
    preview=state.get('semantic_preview')
    if preview:
        try:
            current=prepare_current(state,root)
            if current['request_revision']!=preview['request_revision']: raise ValueError()
        except Exception:
            clear_request(state)
            state['semantic_error']='전송 내용 또는 원본 상태가 변경되었습니다. 다시 확인하세요.'
            preview=None
    if preview:
        payload=json.loads(preview['body'])
        st.caption('모델: '+payload['model']+' / 전송 크기: '+str(len(preview['body']))+' bytes / 비용 발생 가능')
        st.text('원고 제목: '+preview['input']['draft_title'])
        for s in preview['input']['claims']:
            st.text('선택 주장: '+s['text'])
            for c in s['candidates']:
                st.text('자료 제목: '+c['source_title'])
                st.text('근거 구절: '+c['excerpt']['text'])
                st.text('전송 문맥 전체: '+c['context']['text'])
                st.caption('원본 추적: '+c['provenance_status']+' / '+c['source_id']+' / '+c['candidate_id'])
                if c['provenance_status']=='modified_since_registration':
                    st.warning('등록 이후 수정됨 — 원본과 현재 등록 텍스트가 달라 추가 확인이 필요합니다.')
        with st.expander('실제 전송 JSON 전체 (인증 헤더 제외)'):
            st.json(payload)
        consent_key='semantic_consent_'+state.get('semantic_consent_epoch','')
        st.checkbox('전송 내용 전체와 과금 가능성을 확인했으며 이번 전송에 동의합니다.',key=consent_key,
                    on_change=callback,args=('consent',))
        st.button('AI 의미 대조 실행',key='semantic_execute_'+epoch,on_click=callback,args=('execute',),
                  disabled=state.get('semantic_consent_revision')!=preview['request_revision'] or state.get('semantic_attempt') is not None)
    if state.get('semantic_attempt'):
        st.info('실행 상태: '+state['semantic_attempt']['phase']+' — 자동 재실행하지 않습니다.')
        st.warning('이전 요청은 실패·중단(결과 불확실)했더라도 이미 과금되었을 수 있습니다. 성공한 요청도 다시 보내면 추가 과금될 수 있습니다. 새 요청은 별도 전송입니다.')
        st.button('새 요청 준비 (새 동의 필요)',key='semantic_retry_'+epoch,on_click=callback,args=('retry',))
    result=state.get('semantic_result')
    if result:
        try:
            current=prepare_current(state,root)
            result=validate_result(result,current)
        except Exception:
            clear_request(state)
            state['semantic_error']='현재 입력에 유효하지 않은 AI 결과를 표시하지 않습니다.'
            result=None
    if result:
        st.subheader('AI 보조 결과 — 사람의 추가 확인 필요')
        claims={s['sentence_id']:s for s in current['input']['claims']}
        labels={'supports_in_context':'제공 문맥에서 뒷받침하는 것으로 보임 — 사실 확인 아님',
                'omits_qualifications':'조건·범위 누락 의심','contradicts_in_context':'제공 문맥과 모순 의심',
                'insufficient_evidence':'근거 부족','undetermined':'판단 불가'}
        for assessment in result['ai_result']['assessments']:
            st.text('검토 주장: '+claims[assessment['sentence_id']]['text'])
            st.text(labels[assessment['outcome']])
            st.text('누락 항목: '+', '.join(assessment['missing_dimensions']))
            st.text('AI 설명: '+assessment['reason'])
            for citation in assessment['citations']:
                st.text('정확한 인용: '+citation['text'])
                st.caption(citation['source_id']+' / '+str(citation['start'])+':'+str(citation['end']))
        if result['ai_result']['source_relations']:
            st.caption('자료 간 사업·적용 범위·잠재 충돌 (확정 판정 아님)')
            st.json(result['ai_result']['source_relations'])
        for local in result['local_results']: st.info('후보 없음 — 로컬 근거 부족: '+local['sentence_id'])
        with st.expander('AI 결과 전체 JSON'): st.json(result)
        st.button('이 결과를 사람이 확인함 (승인 아님)',key='semantic_ack_'+epoch,on_click=callback,
                  args=('ack',result['request_revision']))
        if state.get('semantic_ack_revision')==result['request_revision']: st.info('현재 결과를 확인했습니다. 게시 승인과 무관합니다.')
    if state.get('semantic_error'): st.error(state['semantic_error'])
    st.caption('세션 메모리만으로 브라우저 재시작·다중 탭의 중복 과금을 완전히 방지하지 못합니다. 시간 초과·중단 후 재요청도 과금될 수 있습니다.')
