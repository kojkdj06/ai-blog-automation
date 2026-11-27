"""Conditional workflow. Only an explicit UI event can claim a stage."""
from contextlib import closing, contextmanager
from functools import partial
from pathlib import Path
import sqlite3
from uuid import uuid4

from openai_budget import digest
from work_topic import owns_response, request_owner
from fetch_policy import validate_url

STEPS = ('search', 'collect', 'registered', 'generate', 'evidence', 'review', 'quality')
LABELS = dict(zip(STEPS, ('자료 검색', '공식 원문 수집', '등록 원문 확인', '원고 생성',
                         '근거 정리', '의미 검토', '품질 점검')))
FINAL = '사람의 3단계 최종 검수를 진행하세요.'
STOPPED = '계획을 중단했습니다. 새 호출은 시작되지 않습니다.'
STOPPED_AFTER_DISPATCH = ('계획을 중단했습니다. 이미 전송 시작이 확정된 호출은 취소되지 않으며 '
                          '공급자에서 처리되거나 과금될 수 있습니다. 사용량을 확인하세요.')


class Halt(ValueError):
    pass


@contextmanager
def database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=2, isolation_level=None)) as db:
        db.execute('PRAGMA synchronous=FULL')
        db.execute('BEGIN IMMEDIATE')
        db.execute('''CREATE TABLE IF NOT EXISTS workflow(
            work TEXT PRIMARY KEY, run TEXT UNIQUE, binding TEXT, stage INTEGER, status TEXT, message TEXT)''')
        yield db
        db.commit()


def start(path, state, url):
    owner = request_owner(state)
    if not owner[0] or not owner[2].strip() or not owns_response(state, owner):
        raise Halt('홈에서 현재 작업과 주제를 확정하세요.')
    validate_url(url)
    if not url.startswith('https://'):
        raise Halt('공식 기관에서 확인한 HTTPS 원문 주소를 입력하세요.')
    run = str(uuid4())
    binding = digest([owner, url])
    with database(path) as db:
        prior = db.execute('SELECT status FROM workflow WHERE work=?', (digest(owner[0]),)).fetchone()
        if prior and prior[0] in ('ready', 'running', 'sending'):
            raise Halt('이 작업에 진행 중인 계획이 있습니다. 상태를 먼저 확인하세요.')
        db.execute('INSERT OR REPLACE INTO workflow VALUES (?,?,?,0,?,?)',
                   (digest(owner[0]), run, binding, 'ready', ''))
    return run


def status(path, work):
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True, timeout=2)) as db:
        return db.execute('SELECT run,stage,status,message FROM workflow WHERE work=?',
                          (digest(work),)).fetchone()


def stop(path, work, run):
    with database(path) as db:
        row = db.execute('SELECT status FROM workflow WHERE work=? AND run=?',
                         (digest(work), run)).fetchone()
        if row is None or row[0] not in ('ready', 'running', 'sending'):
            return None
        message = STOPPED_AFTER_DISPATCH if row[0] == 'sending' else STOPPED
        db.execute("UPDATE workflow SET status='stopped',message=? WHERE run=?", (message, run))
    return message


def advance(path, state, url, run, stage, handlers):
    owner = request_owner(state)
    binding = digest([owner, url])
    while stage < len(STEPS) and owns_response(state, owner):
        with database(path) as db:
            claimed = db.execute("""UPDATE workflow SET status='running' WHERE run=? AND binding=?
                                  AND stage=? AND status='ready'""", (run, binding, stage)).rowcount
        if not claimed:
            return
        @contextmanager
        def result_guard(*, dispatch=False):
            # The dispatch body reserves cost. Transport runs after the commit.
            # Both commitments use the same SQLite writer lock as stop().
            with database(path) as db:
                row = db.execute("SELECT status FROM workflow WHERE run=? AND binding=? AND stage=?",
                                 (run, binding, stage)).fetchone()
                phases = ('running',) if dispatch else ('running', 'sending')
                active = row is not None and row[0] in phases and owns_response(state, owner)
                yield active
                if active and dispatch:
                    db.execute("UPDATE workflow SET status='sending' WHERE run=?", (run,))

        try:
            updates = handlers[STEPS[stage]](result_guard)
            waiting = updates is None
            message = '' if not waiting else '해당 단계의 확인 또는 기존 전송 동의가 필요합니다.'
            next_stage = stage if waiting else stage + 1
            phase = 'done' if next_stage == len(STEPS) else 'ready'
        except Exception as error:
            message = str(error) if type(error) is Halt else '실행 결과를 확인하지 못했습니다. 원문·원장·사용량을 확인하세요.'
            updates, next_stage, phase, waiting = {}, stage, 'stopped', True
        with database(path) as db:
            if not owns_response(state, owner):
                updates, next_stage, phase, waiting = {}, stage, 'stopped', True
                message = '작업 변경으로 결과 반영을 중단했습니다.'
            changed = db.execute("""UPDATE workflow SET stage=?,status=?,message=?
                WHERE run=? AND binding=? AND stage=? AND status IN ('running','sending')""",
                (next_stage, phase, message, run, binding, stage)).rowcount
            if not changed:
                return
            if updates:
                state.update(updates)
        if waiting:
            return
        stage = next_stage


def render(st, root, execute_generation, semantic_action, *, preserve_failure=None):
    from workspace_ui import action_button
    from recovery_restore import restore_incomplete
    from work_topic import draft_pending, transition_pending
    from semantic_session import synchronize as synchronize_semantic
    from tavily_provider import TavilyError
    from search_budget import BudgetError
    from research import get_search_provider
    from web_import import collect_preview
    from claim_review import review_claims, check_web_provenance
    from document_state import new_book
    from content_quality import apply_action, synchronize, refresh_view

    state = st.session_state
    owner = request_owner(state)
    path = Path(root) / 'data/private/workflow-v30.sqlite3'
    with st.expander('조건부 통합 실행'):
        url = st.text_input('기관에서 직접 확인한 공식 원문 주소', key='workflow_url_input')
        st.caption('현재 주제로 Tavily 1회 → 지정 주소 HTML 1건 → 등록 확인 → AI 생성·의미 검토 각 1회 → 품질 점검 → 사람 검수. 각 호출에 승인과 사용량 제한이 적용됩니다.')
        try:
            row = status(path, owner[0])
            if restore_incomplete(state) or draft_pending(state) or transition_pending(state):
                st.warning('작업 변경 또는 복구를 먼저 완료하세요.')
                return
            if not row or row[2] in ('done', 'stopped'):
                if action_button(st.button, '위 계획으로 통합 실행 시작', key='workflow_start'):
                    state['workflow_run'] = start(path, state, url)
                    state['workflow_url'] = url
                    state['workflow_owner'] = owner
                    state.pop('workflow_source', None)
                    row = status(path, owner[0])
            if not row:
                return
            run, stage, phase, message = row
            if phase == 'done':
                st.info(FINAL)
                return
            if phase == 'stopped':
                st.warning(message)
                return
            st.write(LABELS[STEPS[stage]])
            if message:
                st.info(message)
            if action_button(st.button, '계획 중단 · 자동 재시도 차단', key='workflow_stop_'+run):
                message = stop(path, owner[0], run)
                if message:
                    st.warning(message)
                return
            if phase in ('running', 'sending') or state.get('workflow_run') != run:
                st.warning('다른 세션 또는 중단된 실행입니다. 호출 결과와 저장된 작업을 확인한 후 계획을 중단하세요.')
                return
            url = state['workflow_url']
            st.caption('승인한 원문 주소 · ' + url)
            if state.get('workflow_owner') != owner:
                stop(path, owner[0], run)
                st.warning('작업 버전이 변경되어 중단했습니다. 새 계획을 확인하세요.')
                return
            hints = ('자료 수집 화면에서 현재 주제의 Tavily 검색을 승인한 뒤 돌아오세요.',
                     '지정한 공식 주소와 검색 결과를 비교합니다.',
                     '자료 수집 화면에서 원문과 출처를 직접 확인하고 등록하세요.',
                     '원고 작성에서 이번 등록 자료 한 건을 선택하고 요청 준비와 동의를 완료하세요.',
                     '현재 원고와 등록 원문의 근거를 계산합니다.',
                     '사실 검토에서 주장과 후보를 선택하고 실제 요청 미리보기 및 전송 확인을 완료하세요.',
                     '품질 평가의 로컬 진단을 시작합니다.')
            st.caption(hints[stage])
            if not action_button(st.button, '승인된 단계 진행', key=f'workflow_next_{run}_{stage}'):
                return

            def search(result_guard):
                approval = state.get('tavily_approval')
                if not approval:
                    return None
                try:
                    rows = get_search_provider('tavily').search(owner[2], work_id=owner[0],
                                      work_version=owner[1], approval_id=approval,
                                      dispatch_guard=partial(result_guard, dispatch=True))
                except (TavilyError, BudgetError) as error:
                    if isinstance(error, TavilyError) and error.code == 'stopped':
                        state.pop('tavily_approval', None)
                        state['tavily_status'] = ('warning', str(error))
                    raise Halt(str(error)) from None
                if not any(r.url == url for r in rows):
                    raise Halt('검색 결과에 지정한 공식 주소가 없습니다. 주소와 주제를 확인하세요.')
                return {'common_search_results': [r.to_dict() for r in rows], 'sources': [], 'document_states': new_book(rows, owner[0]), 'evaluations': [], 'verification': [], 'checked': None}

            def collect(result_guard):
                from web_import import WebImportError
                try:
                    preview = collect_preview(url, root, enabled=True)
                except WebImportError as error:
                    raise Halt(str(error)) from None
                if preview.final_url != url or owner[2] not in (preview.title or '') + preview.text or preview.quality_warning:
                    raise Halt('최종 주소·주제 관련성·추출 품질을 수동으로 확인하세요.')
                return dict(web_url=url, web_preview=preview, web_text=preview.text,
                            web_title=preview.title or '', web_publisher='', web_confirm=False,
                            web_confirmed_fingerprint=None, workflow_source=preview.source_id)

            def registered(result_guard):
                rows = state.get('manual_sources', [])
                if not any(r['source_id'] == state.get('workflow_source') for r in rows):
                    return None
                if (len(rows) != 1 or rows[0]['url'] != url or
                        check_web_provenance(rows[0], project_root=root)['status'] != 'unchanged'):
                    raise Halt('단일 공식 원문과 등록 자료가 일치해야 합니다. 추가 자료·출처 충돌을 수동 검토하세요.')
                return {'workflow_source_revision': digest(rows)}

            def generate(result_guard):
                if not state.get('ai_generation_consent_revision'):
                    return None
                if (digest(state.get('manual_sources', [])) != state.get('workflow_source_revision')
                        or state.get('ai_generation_source_ids') != [state['workflow_source']]):
                    raise Halt('승인한 자료가 변경되었습니다. 원문과 요청을 다시 확인하세요.')
                prepared = state.get('ai_generation_prepared')
                if not prepared or prepared != state.get('ai_generation_consent_revision'):
                    return None
                execute_generation(prepared, result_guard=result_guard,
                                   dispatch_guard=partial(result_guard, dispatch=True))
                if (state.get('ai_generation_attempt') != dict(id=prepared[0], phase='completed')
                        or state.get('ai_generation_error')):
                    raise Halt(state.get('ai_generation_error') or '생성 결과와 사용량 예약을 확인하세요.')
                return {'workflow_draft_revision': digest([state['draft_title'], state['draft']])}

            def current():
                if (digest([state.get('draft_title'), state.get('draft')]) != state.get('workflow_draft_revision')
                        or digest(state.get('manual_sources', [])) != state.get('workflow_source_revision')):
                    raise Halt('원고 또는 자료가 변경되었습니다. 새 계획에서 다시 확인하세요.')

            def evidence(result_guard):
                current()
                review = review_claims(state['draft'], state['manual_sources'], state['draft_title'])
                if not review['sentences'] or not all(s['candidates'] for s in review['sentences']):
                    raise Halt('근거 후보가 없습니다. 원문을 보완하세요.')
                for sentence in review['sentences']:
                    suspect = any(
                        c['candidate']['classification']['status'] != 'related'
                        or c['numeric_review']['status'] == 'suspected_mismatch'
                        or any(ctx['numeric_review']['status'] == 'suspected_mismatch' for ctx in c['contexts'])
                        for c in sentence['candidates'])
                    if suspect or sentence['source_conflicts']:
                        raise Halt('로컬 근거 검토에서 추가 확인이 필요합니다. 사실 검토 화면에서 원문과 수치·조건을 대조하세요.')
                with result_guard() as active:
                    if active:
                        synchronize_semantic(state)
                return {'semantic_review': review}

            def review(result_guard):
                current()
                if not state.get('semantic_consent_revision'):
                    return None
                revision = state['semantic_consent_revision']
                if state.get('semantic_attempt') is not None:
                    raise Halt('이전 의미 검토 시도가 있습니다. 사용량과 결과를 확인하세요.')
                semantic_action(state, root, 'execute', result_guard=result_guard,
                                dispatch_guard=partial(result_guard, dispatch=True))
                result = state.get('semantic_result') or {}
                data = result.get('ai_result') or {}
                covered = {a['sentence_id'] for a in data.get('assessments', [])}
                required = {s['sentence_id'] for s in state['semantic_review']['sentences']}
                if (result.get('request_revision') != revision or covered != required or state.get('semantic_attempt', {}).get('phase') != 'succeeded' or not data.get('assessments')
                        or result.get('local_results') or any(a['outcome'] != 'supports_in_context' for a in data['assessments'])
                        or any(r['content_relation'] != 'consistent' for r in data['source_relations'])):
                    raise Halt('의미 검토 실패·근거 부족·상충 가능성이 있습니다. 검토 결과와 사용량을 확인하세요.')
                return {}

            def quality(result_guard):
                current()
                with result_guard() as active:
                    if not active:
                        return None
                    session, issues = synchronize(state)
                    if issues:
                        raise Halt('확인된 검수 오류를 수정하세요.')
                    if session.reference_hash is None:
                        apply_action(state, root, session.epoch, 'start')
                    view = refresh_view(state, root)
                    if not view or not view[5] or view[5]['errors']:
                        raise Halt('품질 점검 결과와 사실 오류를 확인하세요.')
                return {}

            advance(path, state, url, run, stage, dict(search=search, collect=collect, registered=registered,
                    generate=generate, evidence=evidence, review=review, quality=quality))
            updated = status(path, owner[0])
            if (preserve_failure and updated and updated[0] == run and updated[2] == 'stopped'
                    and STEPS[updated[1]] in ('generate', 'review') and owns_response(state, owner)):
                if preserve_failure():
                    st.info('중단 직전 작업을 별도 복구 후보로 저장했습니다.')
                else:
                    st.warning('복구 사본을 저장하지 못했습니다. 화면의 작업을 수동 저장하세요.')
            st.info(FINAL if updated[2] == 'done' else updated[3] or LABELS[STEPS[updated[1]]])
        except (ValueError, OSError, sqlite3.Error):
            st.warning('실행 계획을 확인할 수 없습니다. 공식 주소, 작업 상태 및 로컬 기록 위치를 확인하세요.')
