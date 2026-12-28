from candidate_analysis import missing_schedule_dates
from workspace_ui import (PAGE, PAGES, VISIT, action_button, bind, go_to, guarded,
                          navigation, new_visit, next_step_button, widget_key)
import guide_ui
import step_bar
import ui_style
from review_comparison import render_pair, render_source, sentence_priority
from final_review import (render as render_final_review, reset as reset_final_review,
                          refresh_view as refresh_final, review_revision)
import final_review_record as review_record
from semantic_session import render as render_semantic_review, render_records, reset as reset_semantic_review, restore_keys as semantic_restore_keys, refresh_view as refresh_semantic
from blogger_ui import (render as render_blogger, reset_work as reset_blogger_work,
                        refresh as refresh_blogger, summary as summarize_blogger)
from collections import Counter
from dataclasses import replace
import json
import os
import hashlib
import uuid
from functools import wraps
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import streamlit as st

from storage import (AI_REVIEW_RECORDS, WorkFileChanged, atomic_write, digest, read_work_json, read_work_snapshot,
                     replace_work)
import work_autosave
import auto_daily
from source_provenance import ProvenanceError, save_provenance
from html_extraction import HTMLExtractionError
from fetch_policy import FetchPolicyError, validate_url
from web_import import collect_preview, confirmed_source, WebImportError
from writer import generate_draft, validate_generation_text
import gemini_operating as gemini
from ai_mode import gemini_free_enabled
import card_image
import publication
import tavily_free
import web_batch
from case_evidence import auto_link
from check_summary import build as build_check_summary
from research import search_for_app, get_search_provider, ProviderUnavailableError, SCENARIOS
from tavily_provider import TavilyError, approval_binding, search_payload
from search_budget import BudgetError
from work_topic import (REVIEW, MATERIALS, TOPIC_BLOCKED, TOPIC_CHOICES, DRAFT_BLOCKED, transition_pending,
                        draft_pending, request_owner, owns_response, carried_material, item_key,
                        relevance_hint, release_material)
from validator import evaluate_sources, validate, needs_revalidation
from manual_sources import make_source, revision as manual_revision
from evidence_candidates import (CLASSIFIED_METHODS, CURRENT_METHOD, build_candidates, context_revision, select_candidate, spans)
from review_scope import (STATE as SCOPE_STATE, commentary_candidates, confirm_commentary, render_scope_choice,
                          render_scope_panel, scope_binding, sentence_scope, synchronize_scope)
from review_scope_records import HISTORY as SCOPE_HISTORY
from candidate_analysis import assess_numbers, LABELS
from draft_revisions import edit_sentence, sentence_review
from policy_identity import candidate_gate
from document_state import (search_results, new_book, for_work, validate_book, source_key,
                            attempt_mock, state_label, document_availability, evidence_status)

from recovery import RecoveryStore, RecoveryError, RecoveryDiscoveryLimit
from recovery_adapter import build_recovery_work
from recovery_restore import (prepare_restored_state, apply_session_patch,
                              restore_incomplete, recover_interrupted_patch)
from recovery_context import (Contexts, activate, candidates_checked, can_save,
                              save_succeeded, save_failed, inspection_failed, acknowledge_cleanup_warning, owns_only_candidate)

data_dir = Path(__file__).resolve().parent / "data"
AI_GENERATION_SESSION_KEYS = (
    'ai_generation_source_ids', 'ai_generation_selection_revision', 'ai_generation_review_needed',
    'ai_generation_auto_offered', 'ai_generation_auto_prepared',
)
AI_GENERATION_MODE = gemini.GENERATION_MODE
NO_TOPIC = '블로그 주제가 비어 있습니다. 왼쪽 메뉴 "1. 주제 정하기"에서 주제를 입력한 뒤 다시 누르세요.'
NO_SOURCES_REGISTERED = ('등록된 자료가 없습니다. "2. 자료 모으기"에서 "자료 찾기" → "선택 자료 수집"(또는 URL을 넣고 '
                         '"웹 원문 일괄 수집·등록")을 먼저 하세요. 검색 결과만으로는 원고를 만들 수 없습니다.')
NO_SOURCE_SELECTED = '실제 AI 원고 생성에 사용할 등록 자료를 한 건 이상 선택하세요.'
GENERATION_CHANGED = '전송할 내용이 바뀌었습니다. 현재 요청을 다시 준비하고 외부 전송에 동의하세요.'
REVIEW_RECORD_IGNORED = ('이 파일에 저장된 검수 기록은 지금 원고·자료와 맞지 않거나 형식이 달라 쓰지 않았습니다. '
                         '"4. 검수·게시용 원고"에서 다시 검수하세요.')
REVIEW_WITHHELD = ('AI 의미 대조가 실패해 보류 중인 검수 판정과 AI 의심 표시는 작업 파일에 저장되지 않습니다. 고급 메뉴 "사실 검토"에서 '
                   'AI 의미 대조를 다시 마치거나, "최종 검수(고급)"에서 해당 항목을 원문으로 직접 검토해 기록하면 저장됩니다.')


def guard_restore_callback(callback):
    """Old widget callbacks run before the script's pre-render recovery guard."""
    @wraps(callback)
    def guarded(*args, **kwargs):
        if restore_incomplete(st.session_state):
            st.stop()
        return callback(*args, **kwargs)
    return guarded


def active_results():
    return search_results(st.session_state.get("sources", []), st.session_state.get("common_search_results", []))


def ensure_document_states(new_search=False):
    if "active_work_id" not in st.session_state:
        st.session_state["active_work_id"] = str(uuid.uuid4())
    results = active_results()
    book = st.session_state.get("document_states")
    if new_search or book is None:
        book = new_book(results, st.session_state["active_work_id"])
    else:
        validate_book(book, results, st.session_state["active_work_id"])
    st.session_state["document_states"] = book
    return book


def snapshot():
    return [st.session_state.get(k, "") for k in ("topic", "references", "draft", "draft_title")] + [st.session_state.get("sources", [])]


def revalidation_pending():
    return (needs_revalidation(snapshot(), st.session_state.get("checked")) or
            manual_revision(st.session_state.get("manual_sources", [])) !=
            st.session_state.get("manual_checked_revision", ""))


def current_candidates():
    book = st.session_state.get('evidence_candidates')
    context = context_revision(st.session_state.get('draft', ''),
                               st.session_state.get('manual_sources', []),
                               st.session_state.get('draft_title', ''))
    if book is not None and book['context_revision'] != context:
        st.session_state['evidence_candidates'] = None
        st.session_state['candidate_widget_epoch'] = str(uuid.uuid4())
        return None
    return book


def metadata(work_id=None):
    pending = revalidation_pending()
    book = ensure_document_states()
    if work_id is not None:
        book = for_work(book, work_id)
    evidence = evidence_status(book)
    return dict(schema_version="0.2.2", mock=not bool(st.session_state.get("common_search_results") or st.session_state.get("manual_sources")),
                manual_sources=st.session_state.get("manual_sources", []),
                manual_sources_revision=manual_revision(st.session_state.get("manual_sources", [])),
                manual_checked_revision=st.session_state.get("manual_checked_revision", ""),
                evidence_candidates=current_candidates(),
                draft_revision_history=st.session_state.get('draft_revision_history', []),
                document_states=book,
                evidence_revision=evidence["evidence_revision"],
                evidence_review_required=evidence["evidence_review_required"],
                evidence_verification_status=evidence["evidence_verification_status"],
                publication_ready=evidence["publication_ready"],
                common_search_results=st.session_state.get("common_search_results", []),
                sources=st.session_state.get("sources", []),
                source_evaluations=st.session_state.get("evaluations", []),
                verification=st.session_state.get("verification", []),
                checked=st.session_state.get("checked"), revalidation_needed=pending,
                approval=not scope_binding(st.session_state) and st.session_state.get("approval", False)
                         and st.session_state.get("approved_version") == draft_version(),
                draft_version=draft_version(), approved_version=('' if scope_binding(st.session_state)
                    else st.session_state.get("approved_version", "")),
                draft_title=st.session_state.get("draft_title", ""),
                draft_body=st.session_state.get("draft", ""),
                improvements=[r for r in st.session_state.get("verification", []) if r['status'] != 'verified'],
                **{key: st.session_state[key] for key in (AI_REVIEW_RECORDS, SCOPE_HISTORY, REVIEW) if key in st.session_state})


def validate_loaded_work(file_path, data):
    if "document_states" in data.get("v0.2", {}):
        validate_book(data["v0.2"]["document_states"],
                      search_results(data["v0.2"].get("sources", []), data["v0.2"].get("common_search_results", [])),
                      data.get("work_id", "legacy:" + file_path.name))
    return data


def read_work(file_path):
    return validate_loaded_work(file_path, read_work_json(file_path))


def draft_version():
    content = [st.session_state.get(k, "") for k in ("topic", "references", "draft_title", "draft")]
    manual = manual_revision(st.session_state.get("manual_sources", []))
    if manual:
        content.append(manual)
    candidates = current_candidates()
    if candidates and candidates['selections']:
        content.append(['evidence_selections', candidates['context_revision'], candidates['selections']])
    return hashlib.sha256(json.dumps(content, ensure_ascii=False).encode("utf-8")).hexdigest()


def sync_version():
    version = draft_version()
    if st.session_state.get("observed_version", version) != version:
        st.session_state["approval"] = False
        st.session_state["approved_version"] = ""
        st.session_state["checked"] = None
    st.session_state["observed_version"] = version


@guard_restore_callback
def approve_version(scope_token):
    if transition_pending(st.session_state) or draft_pending(st.session_state) or scope_token != scope_binding(st.session_state):
        st.session_state["approval"] = False
    st.session_state["approved_version"] = draft_version() if st.session_state["approval"] else ""


def bind_work(path, data, file_digest):
    # Keep the session tuple layout; topic/references are editable snapshots, not identity.
    st.session_state["editing_work"] = (path.name, data.get("work_id", "legacy:" + path.name),
                                        data["블로그 주제"], data["참고자료"], file_digest)


def confirm_saved_work(path, data):
    try:
        bind_work(path, data, digest(path, expected=data))
    except (OSError, ValueError):
        st.warning(f"저장 결과 확인 불가: {path.name}. 파일은 반영됐을 수 있습니다. "
                   "다시 저장하기 전에 디스크의 파일과 현재 편집본을 비교하세요. "
                   "내용이 다르면 편집본을 별도 파일로 보관한 뒤 불러오세요.")
        return False
    return True


@guard_restore_callback
def load_selected_file():
    filename = st.session_state.get("selected_file")
    if not filename:
        return
    autosave_work()  # what was typed right before this click is not in a file yet

    try:
        path = data_dir / filename
        data, file_digest = read_work_snapshot(path)
        validate_loaded_work(path, data)
        bind_work(path, data, file_digest)
    except (OSError, ValueError) as error:
        st.session_state["load_error"] = f"파일을 불러올 수 없습니다: {error}"
        return
    open_work(filename, data)
    st.session_state['workspace_saved_stamp'] = work_stamp()


def open_work(filename, data):
    """읽어서 검증한 작업을 화면에 연다. 파일과의 연결(bind_work)은 부르는 쪽에서 이미 했다."""
    st.session_state[work_autosave.SLOT] = work_autosave.Autosave(keep_copy=True)
    st.session_state["topic_epoch"] = str(uuid.uuid4())
    st.session_state["topic"] = data["블로그 주제"]
    st.session_state["references"] = data["참고자료"]
    st.session_state["draft"] = data.get("원고", "")
    meta = data.get("v0.2", {})
    for key in (AI_REVIEW_RECORDS, SCOPE_HISTORY, REVIEW):
        st.session_state.pop(key, None)
        if key in meta:
            st.session_state[key] = meta[key]
    st.session_state['draft_revision_history'] = meta.get('draft_revision_history', [])
    st.session_state["manual_sources"] = meta.get("manual_sources", [])
    st.session_state["manual_checked_revision"] = meta.get("manual_checked_revision", "")
    st.session_state['evidence_candidates'] = meta.get('evidence_candidates')
    st.session_state['candidate_widget_epoch'] = str(uuid.uuid4())
    st.session_state["common_search_results"] = meta.get("common_search_results", [])
    for key, default in [("sources", []), ("evaluations", []), ("verification", []),
                         ("checked", None), ("approval", False), ("draft_title", "")]:
        stored_key = {"evaluations": "source_evaluations"}.get(key, key)
        value = meta.get(stored_key, default)
        st.session_state[key] = value if (key == "checked" and isinstance(value, list)) or isinstance(value, type(default)) else default
    st.session_state["active_work_id"] = data.get("work_id", "legacy:" + filename)
    st.session_state["topic_committed"] = data["블로그 주제"]
    st.session_state.pop('topic_pending', None)
    st.session_state.pop('topic_notice', None)
    st.session_state["document_states"] = meta.get("document_states") or new_book(active_results(), st.session_state["active_work_id"])
    st.session_state["observed_version"] = draft_version()
    approved = meta.get("approved_version", "")
    valid = meta.get("draft_version") == draft_version() and approved == draft_version()
    st.session_state["approval"] = bool(meta.get("approval", False) and valid and not draft_pending(st.session_state))
    st.session_state["approved_version"] = approved if valid else ""
    st.session_state['web_preview'] = None
    st.session_state['web_confirmed_fingerprint'] = None
    st.session_state['web_confirm'] = False
    st.session_state['web_notice'] = ''
    clear_generation_request()
    st.session_state.pop('ai_generation_error', None)
    for key in AI_GENERATION_SESSION_KEYS:
        st.session_state.pop(key, None)
    reset_semantic_review(st.session_state)
    reset_final_review(st.session_state)
    reset_blogger_work(st.session_state)
    if VISIT in st.session_state:
        new_visit(st.session_state)
    st.session_state["recovery_loaded_manual"] = True
    st.session_state["load_success"] = f"불러왔습니다: {filename}"
    st.session_state.pop('load_warning', None)
    # Last step: every value the judgments are bound to is in place. A record that does not match is ignored.
    review = review_record.restore(st.session_state, data)
    if review == review_record.RESTORED:
        st.session_state["load_success"] += ' · 저장된 검수 기록도 함께 불러왔습니다.'
    elif review == review_record.IGNORED:
        st.session_state['load_warning'] = REVIEW_RECORD_IGNORED
    run_local_review()


@guard_restore_callback
def resume_work(filename):
    """마지막으로 작업한 파일을 연다("불러오기"와 같은 처리)."""
    st.session_state['selected_file'] = filename
    load_selected_file()


@guard_restore_callback
def revert_work(filename, copy_name):
    """자동 저장이 바꾸기 전에 남긴 사본의 내용을 화면에 연다. 파일에는 이어지는 자동 저장이 쓰고, 그때 지금 상태도 사본으로 남는다."""
    state = st.session_state
    path = data_dir / filename
    try:
        latest = work_autosave.latest_copy(data_dir, filename)
        if latest is None or latest[0].name != copy_name or not work_saved() or state['editing_work'][0] != filename:
            raise ValueError('그 사이 작업이나 사본이 바뀌었습니다. 다시 눌러 주세요.')
        data = validate_loaded_work(path, read_work_json(latest[0]))
        if data.get('work_id', 'legacy:' + filename) != state['active_work_id']:
            raise ValueError('사본이 이 작업의 것이 아닙니다.')
        current = digest(path)
        if current != state['editing_work'][4]:
            raise ValueError('작업 파일이 다른 곳에서 바뀌었습니다.')
    except (OSError, ValueError) as error:
        state['load_error'] = f'되돌리지 못했습니다: {error}'
        return
    bind_work(path, data, current)
    open_work(filename, data)
    state.pop('workspace_saved_stamp', None)
    state['load_success'] = f'자동 저장 전 상태로 되돌렸습니다: {filename} · 한 번 더 누르면 방금 상태로 돌아갑니다.'


def manual_review_reset():
    return dict(approval=False, approved_version='', checked=None, manual_checked_revision='',
                verification=[], evidence_candidates=None, candidate_widget_epoch=str(uuid.uuid4()))


def invalidate_manual_review():
    st.session_state.update(manual_review_reset())


class GenerationRequestError(ValueError):
    """The request must not be sent as it stands. Fixed messages, safe to show."""


def clear_generation_request():
    st.session_state.pop('ai_generation_prepared', None)


def invalidate_generation_selection():
    invalidate_manual_review()
    reset_semantic_review(st.session_state)
    reset_blogger_work(st.session_state, request_changed=True)
    clear_generation_request()
    if st.session_state.get('draft', '').strip():
        st.session_state['ai_generation_review_needed'] = True


def selected_generation_sources():
    registered = {row['source_id']: row for row in st.session_state.get('manual_sources', [])}
    return [registered[source_id] for source_id in st.session_state.get('ai_generation_source_ids', [])
            if source_id in registered]


def missing_sources_message():
    return NO_SOURCE_SELECTED if st.session_state.get('manual_sources') else NO_SOURCES_REGISTERED


def current_generation_request():
    state = st.session_state
    if transition_pending(state):
        raise GenerationRequestError(TOPIC_BLOCKED)
    owner = request_owner(state)
    topic, references = state.get('topic', ''), state.get('references', '')
    draft_revision = (state.get('draft_title', ''), state.get('draft', ''))
    sources = selected_generation_sources()
    if not sources:
        raise GenerationRequestError(missing_sources_message())
    selection_revision = manual_revision(sources)
    body = gemini.prepare_generation(topic, references, sources, root=data_dir.parent)
    if (not owns_response(state, owner) or references != state.get('references', '')
            or selection_revision != manual_revision(selected_generation_sources())):
        raise GenerationRequestError(GENERATION_CHANGED)
    return body, (gemini.request_hash(body), selection_revision, owner, draft_revision)


@guard_restore_callback
def prepare_generation_request():
    state = st.session_state
    if (transition_pending(state) or state.get('generation_mode') != AI_GENERATION_MODE
            or state.get('ai_generation_attempt', {}).get('phase') == 'running'):
        return
    clear_generation_request()
    state.pop('ai_generation_error', None)
    try:
        _, binding = current_generation_request()
    except ValueError as error:
        state['ai_generation_error'] = str(error)
    else:
        state['ai_generation_prepared'] = (str(uuid.uuid4()), binding)


def run_local_checks():
    """After a generation: evidence candidates -> 4A local review. Local only: the Gemini meaning
    review is never run here. A failure here never undoes the generated draft."""
    import semantic_session
    state = st.session_state
    state.pop('auto_check_error', None)
    state['auto_check_order'] = []
    try:
        find_candidates()
        state['auto_check_order'].append('evidence_candidates')
        # Link only sentences that cite a source whose passage matches closely with every number present.
        state['evidence_candidates'] = auto_link(state['evidence_candidates'])
        state['auto_check_order'].append('auto_link')
        semantic_session.synchronize(state)  # a new draft re-binds the review owner before the local review
        semantic_session.action(state, data_dir.parent, 'local')
        if state.get('semantic_review') is None:
            raise RuntimeError('local review missing')
        state['auto_check_order'].append('local_review')
    except Exception:
        state['auto_check_error'] = ('자동 점검 일부를 실행하지 못했습니다. 왼쪽 아래 "고급 메뉴 보기"를 켜고 '
                                     f'"{PAGES["facts"]}" 화면에서 직접 실행하세요.')


@guard_restore_callback
def approve_and_generate(prepared, resend_of=None, confirm_key=None):
    """One click = consent for the current request + exactly one generation call (no retry).

    resend_of: the failed attempt shown on the screen, once the person confirmed that another send counts again.
    confirm_key: that confirmation box, read again here because a click can arrive before the screen is redrawn."""
    state = st.session_state
    if (transition_pending(state) or state.get('generation_mode') != AI_GENERATION_MODE
            or state.get('ai_generation_attempt', {}).get('phase') == 'running'
            or (resend_of is not None and state.get(confirm_key) is not True)):
        return
    if prepared is None or prepared != state.get('ai_generation_prepared'):
        state['ai_generation_error'] = (missing_sources_message()
                                        if not selected_generation_sources() else GENERATION_CHANGED)
        return
    try:
        body, binding = current_generation_request()
        if prepared[1] != binding:
            raise GenerationRequestError(GENERATION_CHANGED)
    except ValueError as error:
        clear_generation_request()
        state['ai_generation_error'] = str(error)
        return
    try:
        permit = gemini.approve(body, prepared[0], public_confirmed=True, resend_of=resend_of)
    except ValueError as error:  # nothing was sent; the prepared request stays as it is
        state['ai_generation_error'] = str(error)
        return
    topic = state['topic']
    owner = binding[2]
    if not owns_response(state, owner):
        return
    clear_generation_request()
    state.pop('ai_generation_error', None)
    attempt = dict(id=prepared[0], phase='running')
    state['ai_generation_attempt'] = attempt
    try:
        generated = gemini.send_generation(body, permit)
        if not owns_response(state, owner) or state.get('ai_generation_attempt') != attempt:
            return
        if current_generation_request()[1] != binding:
            raise GenerationRequestError('요청 중 입력 또는 작업이 바뀌어 생성 결과를 반영하지 않았습니다.')
        updates = dict(draft=generated, draft_title=topic,
                       ai_generation_attempt=dict(attempt, phase='completed'), **manual_review_reset())
        if draft_pending(state):
            updates.update({REVIEW: {**state[REVIEW], 'draft_pending': False}})
        apply_session_patch(state, updates, ['ai_generation_review_needed'])
        run_local_checks()
    except Exception as error:
        if not owns_response(state, owner) or state.get('ai_generation_attempt') != attempt:
            return
        state['ai_generation_attempt'] = dict(attempt, phase='uncertain')
        if isinstance(error, (GenerationRequestError, gemini.GeminiError)):
            state['ai_generation_error'] = str(error)
            if isinstance(error, gemini.GeminiDiagnosticError) and error.details:
                # Fixed codes and counts only (no ids, text or keys), so the next failure can be diagnosed.
                state['ai_generation_error'] += ' · 진단: ' + json.dumps(error.details, ensure_ascii=False)
        else:
            state['ai_generation_error'] = 'AI 요청 또는 원고 반영 결과를 확인하지 못했습니다.'


def render_generation_request():
    state = st.session_state
    prepared = state.get('ai_generation_prepared')
    if prepared is not None:
        try:
            body, binding = current_generation_request()
            if binding != prepared[1]:
                raise GenerationRequestError(GENERATION_CHANGED)
        except ValueError:
            clear_generation_request()
            state['ai_generation_error'] = GENERATION_CHANGED
            prepared = None

    repeated, resend = gemini.already_sent(body) if prepared is not None else (False, None)
    attempt = state.get('ai_generation_attempt', {})
    if attempt.get('phase') == 'uncertain' and (resend is None or resend.attempt_id != attempt.get('id')):
        st.warning('이전 요청은 서버에서 처리됐을 수 있습니다. 사용량을 확인하세요. 자동 재시도하지 않습니다.')
    elif attempt.get('phase') == 'completed' and prepared is None and not state.get('ai_generation_error'):
        st.info('직전 AI 요청의 미검증 초안을 반영했습니다. 인용 ID를 원문과 대조하고 다시 검토하세요. '
                '추가 생성에는 새 요청과 동의가 필요합니다.')

    if not gemini_free_enabled():
        action_button(st.button, 'AI 원고 생성 요청 준비', key='ai_generation_prepare', on_click=prepare_generation_request)
    elif prepared is None:
        action_button(st.button, 'AI 원고 생성 요청 다시 준비', key='ai_generation_prepare', on_click=prepare_generation_request)
    if prepared is None:
        st.caption('요청을 준비한 뒤 실제 전송 내용을 확인하세요.' if not gemini_free_enabled() else
                   '자료를 선택하면 전송 내용이 자동으로 준비됩니다. 준비되지 않았다면 위 버튼을 누르세요.')
    else:
        with st.expander('실제 AI 원고 생성 요청 (인증 정보 제외)', expanded=False):
            st.caption('요청 SHA-256 ' + prepared[1][0])
            st.json(json.loads(body))
    attempt_key = prepared[0] if prepared else 'unprepared'
    if resend is not None:
        st.warning(gemini.resend_notice(resend))
    elif repeated:
        st.warning(gemini.SAME_REQUEST)
    sendable = prepared is not None and (not repeated or resend is not None)
    resend_of = confirm_key = None
    if sendable:
        try:
            quota = gemini.quota_status()
        except gemini.GeminiError as failure:  # an offline run, or the launcher's confirmation has expired
            st.warning(str(failure))
            sendable = False
    if sendable:
        summary = gemini.generation_summary(body)
        st.caption(f"전송 내용 요약: 등록 자료 {summary.get('sources', '?')}건 · 전달 본문 {summary.get('chars', '?')}자 · "
                   + quota)
        if summary.get('clipped'):
            st.caption(f"자료 {summary['clipped']}건은 길어서 {summary['clipped_to']:,}자까지만 보냅니다. "
                       '보내지 않은 부분은 원고에 나오지 않습니다.')
        st.caption('버튼을 누르면 위 전송 내용을 확인하고 "' + gemini.PUBLIC_CONSENT + '"에 동의한 것으로 처리하며, '
                   'Gemini 호출을 정확히 1회 합니다. 자동 재시도는 없습니다.')
        if resend is not None:  # a new failure or a newly prepared request asks again
            confirm_key = widget_key(state, f'ai_generation_resend_{attempt_key}_{resend.attempt_id}')
            sendable = st.checkbox(gemini.RESEND_CONFIRM, key=confirm_key)
            resend_of = resend.attempt_id if sendable else None
    action_button(st.button, '동의하고 원고 생성', key='ai_generation_execute_' + attempt_key,
                  on_click=approve_and_generate, args=(prepared, resend_of, confirm_key), disabled=not sendable)
    if state.get('ai_generation_error'):
        st.error(state['ai_generation_error'])


@guard_restore_callback
def find_candidates():
    st.session_state['evidence_candidates'] = build_candidates(
        st.session_state.get('draft', ''), st.session_state.get('manual_sources', []),
        st.session_state.get('draft_title', ''), method=CURRENT_METHOD)
    st.session_state['candidate_widget_epoch'] = str(uuid.uuid4())
    st.session_state['approval'] = False
    st.session_state['approved_version'] = ''
    st.session_state['checked'] = None


@guard_restore_callback
def choose_candidate(widget_key, sentence_id, context):
    book = current_candidates()
    if book is None or book['method'] != CURRENT_METHOD or book['context_revision'] != context:
        return
    st.session_state['evidence_candidates'] = select_candidate(
        book, sentence_id, st.session_state[widget_key])
    st.session_state['approval'] = False
    st.session_state['approved_version'] = ''
    st.session_state['checked'] = None


@guard_restore_callback
def apply_sentence_edit(widget_key, sentence_id, context):
    book = current_candidates()
    if book is None or book['context_revision'] != context:
        st.session_state['revision_error'] = '원고 또는 자료가 변경되었습니다. 근거 후보를 다시 탐색하세요.'
        return
    sentence = next((s for s in book['sentences'] if s['sentence_id'] == sentence_id), None)
    if sentence is None:
        st.session_state['revision_error'] = '현재 원고에서 수정할 문장을 찾지 못했습니다.'
        return
    try:
        after, entry = edit_sentence(st.session_state['draft'], sentence, st.session_state[widget_key],
                                     context, book['selections'].get(sentence_id, ''))
    except ValueError as error:
        st.session_state['revision_error'] = str(error)
        return
    st.session_state['draft_revision_history'] = st.session_state.get('draft_revision_history', []) + [entry]
    st.session_state['draft'] = after
    invalidate_manual_review()
    st.session_state['revision_success'] = '문장을 수정하고 이전 원고를 이력에 보존했습니다. 근거 후보 재탐색·재검증을 이어서 하세요.'


def run_local_review():
    """근거 묶음이 있으면 로컬 점검(4A)을 다시 한다(외부 호출 없음).

    점검 결과는 작업 ID에 묶여 저장·불러오기 때 사라진다. 그대로 두면 자료 간 수치 충돌 같은 경고 없이 검수를 이어 가게 된다."""
    import semantic_session
    state = st.session_state
    if state.get('draft', '').strip() and current_candidates() is not None:
        semantic_session.synchronize(state)
        semantic_session.action(state, data_dir.parent, 'local')


def relink_locally(previous_book=None, edited_ids=()):
    """근거 후보 재탐색 → 자동 연결 → 로컬 점검(4A). 모두 로컬, 외부 호출 없음. 원고 생성 직후 점검과 같은 순서.

    previous_book이 있으면(4단계 문장 고치기) 고치지 않은 문장의 근거 선택을 먼저 옮긴다."""
    import inline_edit
    state = st.session_state
    state.pop('simple_edit_warning', None)
    try:
        find_candidates()
        if previous_book is not None:
            state['evidence_candidates'] = inline_edit.carry_selections(
                previous_book, state['evidence_candidates'], set(edited_ids))
        state['evidence_candidates'] = auto_link(state['evidence_candidates'])
        run_local_review()
    except Exception:
        state['simple_edit_warning'] = ('근거 연결이나 로컬 점검 일부를 마치지 못했습니다. '
                                        '"근거 다시 연결"을 다시 누르거나 고급 메뉴 "사실 검토"에서 확인하세요.')


@guard_restore_callback
def relink_from_simple():
    relink_locally()


@guard_restore_callback
def apply_inline_edit(widget_key, sentence_id, context):
    """4단계 화면에서 문장 하나를 고친다: 수정 이력 기록 → 근거 다시 연결·로컬 점검(외부 호출 0).

    최종 검수 세션은 새로 시작하고, 바뀌지 않은 문장의 판정만 조건을 따져 이어받는다(simple_review.carry_over)."""
    import inline_edit
    import final_review
    import simple_review
    state = st.session_state
    state.pop('simple_edit_error', None)
    import review_scope
    session = final_review.synchronize(state)
    scope = review_scope.synchronize_scope(state)
    previous = state.get(simple_review.STATE)
    if session is None or not isinstance(previous, dict) or previous.get('epoch') != session.epoch:
        previous = None
    book = current_candidates()
    if book is None or book['context_revision'] != context:
        state['simple_edit_error'] = '원고나 자료가 바뀌었습니다. "근거 다시 연결"을 누른 뒤 다시 고치세요.'
        return
    sentence = next((s for s in book['sentences'] if s['sentence_id'] == sentence_id), None)
    if sentence is None:
        state['simple_edit_error'] = '현재 원고에서 고칠 문장을 찾지 못했습니다.'
        return
    try:
        replacement = inline_edit.rebuild(sentence['text'], state.get(widget_key))
        after, entry = edit_sentence(state['draft'], sentence, replacement, context,
                                     book['selections'].get(sentence_id, ''))
    except ValueError as error:
        state['simple_edit_error'] = str(error)
        return
    number = next(n for n, s in enumerate(book['sentences'], 1) if s['sentence_id'] == sentence_id)
    state['draft_revision_history'] = state.get('draft_revision_history', []) + [entry]
    state['draft'] = after
    invalidate_manual_review()
    relink_locally(book, {sentence_id})
    # 근거 연결·로컬 점검이 일부라도 실패했으면 이어받지 않는다(모두 다시 판정).
    carried = (simple_review.carry_over(state, book, previous, {sentence_id}, scope)
               if previous and not state.get('simple_edit_warning') else 0)
    state['simple_edit_last'] = sentence['start']
    state['simple_edit_notice'] = (f'{number}번 문장을 고치고 수정 이력에 남겼습니다. 근거 연결과 로컬 점검을 다시 했습니다'
                                   '(외부 호출 없음). ' + (
                                       f'바뀌지 않은 문장 {carried}개의 판정은 이어받았습니다. 고친 문장의 바로 앞 문장과 같은 소제목 끝까지의 문장, '
                                       '자료 간 상충, 개인정보·원고 전체 확인은 다시 하세요.' if carried else
                                       '문장 판정은 다시 해 주세요.'))


def render_sentence_revision(sentence, book):
    selected_id = book['selections'].get(sentence['sentence_id'], '')
    selected = next((c for c in sentence['candidates'] if c['candidate_id'] == selected_id), None)
    review = sentence_review(sentence, selected_id)
    st.caption('문장 수정 검토')
    if review['label'] == '수치 불일치 의심':
        st.warning('문장 상태: ' + review['label'] + ' — ' + review['reason'])
    else:
        st.info('문장 상태: ' + review['label'] + ' — ' + review['reason'])
    if selected:
        st.text('선택한 근거 후보: ' + selected['title'] + ' / 출처: ' + selected['publisher'])
        st.text('선택한 원문 발췌: ' + selected['excerpt'])
    else:
        st.text('선택한 근거 후보: 없음 — 아래 후보를 확인하고 선택하세요.')
        if sentence['candidates']:
            st.caption('현재 경고는 미선택 후보들을 기준으로 한 검토 안내입니다.')
    names = {'amount': '금액(원)', 'year': '연도', 'age': '연령(세)', 'date': '기간·날짜', 'duration': '기간 길이',
             'percent': '백분율(%)', 'people': '인원(명)', 'households': '가구 수'}
    for diff in review['differences']:
        st.warning('**수정 검토 값 — ' + names[diff['kind']] + ': 원고 ' + ', '.join(diff['claim']) +
                   ' / 근거 ' + ', '.join(diff['source']) + '**')
    st.caption('원문도 사실 검증 전입니다. 값을 자동으로 바꾸지 않으며 수정할 문장을 직접 입력해야 합니다.')
    name = 'sentence_revision_' + st.session_state.get('candidate_widget_epoch', '') + '_' + sentence['sentence_id']
    prefix = widget_key(st.session_state, name)
    with st.form(prefix + '_form'):
        st.text_area('직접 수정할 문장', value=sentence['text'], key=prefix)
        action_button(st.form_submit_button, '문장 수정 반영', on_click=apply_sentence_edit,
                              args=(prefix, sentence['sentence_id'], book['context_revision']))


@guard_restore_callback
def submit_manual(prefix, source_id=None):
    rows = st.session_state.get("manual_sources", [])
    previous = next((r for r in rows if r['source_id'] == source_id), None)
    try:
        if source_id and previous is None:
            raise ValueError("수정할 자료가 현재 작업에 없습니다.")
        row = make_source(**{k: st.session_state[prefix + k]
                             for k in ('title', 'publisher', 'url', 'published_at', 'text')},
                          previous=previous)
    except ValueError as error:
        st.session_state['manual_error'] = str(error)
        return
    if previous:
        rows = [row if r['source_id'] == source_id else r for r in rows]
    else:
        rows = rows + [row]
    st.session_state['manual_sources'] = rows
    invalidate_manual_review()
    st.session_state['manual_success'] = '자료를 반영했습니다.'


@guard_restore_callback
def delete_manual(source_id):
    st.session_state['manual_sources'] = [r for r in st.session_state.get('manual_sources', [])
                                          if r['source_id'] != source_id]
    invalidate_manual_review()


@guard_restore_callback
def clear_web_confirmation():
    st.session_state.pop('web_notice', None)
    st.session_state['web_confirmed_fingerprint'] = None
    st.session_state['web_confirm'] = False


@guard_restore_callback
def reset_web_preview():
    st.session_state['web_preview'] = None
    st.session_state.pop('web_error', None)
    clear_web_confirmation()


def tavily_import_url(result):
    if result.provider == 'tavily' and result.url:
        try:
            return validate_url(result.url)
        except FetchPolicyError:
            pass
    return None


CHOSEN_URL_NOTICE = ('아래 "웹 HTML 원문 가져오기"의 URL 칸에 넣었습니다. 아직 수집·등록 전입니다. '
                     '"실제 웹 원문 수집 활성화"를 켜고 "웹 원문 일괄 수집·등록"을 누르세요.')
CHOSEN_URL_FULL = ('URL 칸이 이미 {limit}개로 가득 차 넣지 못했습니다. 칸의 주소를 줄이거나 먼저 수집하세요.')


@guard_restore_callback
def choose_web_import_url(url):
    """Put the chosen search result into the visible batch URL box (and the folded single-URL box)."""
    state = st.session_state
    reset_web_preview()
    state['web_url'] = url
    lines = [line.strip() for line in state.get('web_batch_urls', '').splitlines() if line.strip()]
    if url in lines:
        state['web_chosen_notice'] = (url, CHOSEN_URL_NOTICE)
    elif len(lines) >= web_batch.MAX_URLS:
        state['web_chosen_notice'] = (url, CHOSEN_URL_FULL.format(limit=web_batch.MAX_URLS))
    else:
        state['web_batch_urls'] = chr(10).join(lines + [url])
        state['web_chosen_notice'] = (url, CHOSEN_URL_NOTICE)


def web_fingerprint():
    preview = st.session_state.get('web_preview')
    fields = [st.session_state.get(k, '') for k in ('web_url','web_title','web_publisher','web_text')]
    return hashlib.sha256(json.dumps([preview.source_id if preview else None, fields],
                                    ensure_ascii=False).encode('utf-8')).hexdigest()


@guard_restore_callback
def confirm_web_preview():
    st.session_state['web_confirmed_fingerprint'] = web_fingerprint() if st.session_state.get('web_confirm') else None


@guard_restore_callback
def register_web_preview():
    if transition_pending(st.session_state):
        return
    st.session_state.pop('web_notice', None)
    preview = st.session_state.get('web_preview')
    rows = st.session_state.get('manual_sources', [])
    if preview is not None and any(old['source_id'] == preview.source_id for old in rows):
        st.session_state['web_error'] = '이미 등록한 수집 결과입니다. 등록 자료에서 수정하세요.'
        return
    try:
        if st.session_state.get('web_confirmed_fingerprint') != web_fingerprint():
            raise WebImportError('자료가 변경되었습니다. 현재 내용을 다시 확인하세요.')
        row = confirmed_source(preview, st.session_state.get('web_url'),
            st.session_state.get('web_title',''), st.session_state.get('web_publisher',''),
            st.session_state.get('web_text',''), st.session_state.get('web_confirm',False))
    except WebImportError as error:
        st.session_state['web_error'] = str(error)
        return
    except ValueError:
        st.session_state['web_error'] = '자료를 등록하지 못했습니다. 제목·출처·본문의 입력 형식과 길이를 확인하세요.'
        return
    try:
        save_provenance(data_dir.parent, preview, row)
    except ProvenanceError as error:
        if error.code in ('file_changed', 'raw_hash_mismatch', 'extracted_hash_mismatch'):
            st.session_state['web_error'] = '원본 또는 추출 본문을 미리보기와 대조하지 못했습니다. 새로 수집한 뒤 확인하세요.'
        elif error.code == 'missing_file':
            st.session_state['web_error'] = '원본 파일 또는 출처 기록을 찾지 못했습니다. 파일을 확인하거나 새로 수집하세요.'
        else:
            st.session_state['web_error'] = '출처 기록을 검증하거나 저장하지 못했습니다. 원본과 저장 위치를 확인하세요.'
        return
    except HTMLExtractionError:
        st.session_state['web_error'] = '보관한 원본에서 본문을 다시 추출하지 못했습니다. 새로 수집한 뒤 확인하세요.'
        return
    except OSError:
        st.session_state['web_error'] = '출처 기록을 저장하지 못했습니다. 저장 위치와 쓰기 권한을 확인하세요.'
        return
    except Exception:
        st.session_state['web_error'] = '출처 확인 중 오류가 발생했습니다. 등록 자료 목록을 확인한 뒤 다시 시도하세요.'
        return

    try:
        updates = dict(manual_sources=rows+[row], approval=False, approved_version='', checked=None,
                       manual_checked_revision='', verification=[], evidence_candidates=None,
                       candidate_widget_epoch=str(uuid.uuid4()), web_confirm=False,
                       web_confirmed_fingerprint=None, web_notice='확인한 본문을 미검증 사용자 자료로 등록했습니다.')
        apply_session_patch(st.session_state, updates, ['web_error'])
    except Exception:
        st.session_state['web_error'] = '등록을 반영하지 못했습니다. 등록 자료 목록과 복구 상태를 확인하세요.'


@guard_restore_callback
def run_web_batch():
    """One click: collect each URL once, in order, and register the successes as unverified sources."""
    state = st.session_state
    if transition_pending(state):
        return
    for key in ('web_batch_results', 'web_error', 'web_notice', 'web_chosen_notice'):
        state.pop(key, None)
    if not state.get('web_enabled'):
        state['web_error'] = '실제 웹 원문 수집을 먼저 활성화하세요.'
        return
    try:
        urls = web_batch.parse_urls(state.get('web_batch_urls', ''))
    except web_batch.WebBatchError as error:
        state['web_error'] = str(error)
        return
    register_web_urls(urls)


def register_web_urls(urls):
    """Collect each URL once through web_batch and register the successes (shared by the URL box and 자료 찾기)."""
    state = st.session_state
    owner = request_owner(state)
    rows = state.get('manual_sources', [])
    items, added = web_batch.collect_batch(urls, data_dir.parent, existing=rows)
    if not owns_response(state, owner):
        return
    state['web_batch_results'] = items
    if not added:
        state['web_error'] = '등록된 자료가 없습니다. 아래 표의 사유를 확인하세요. 자동으로 다시 시도하지 않습니다.'
        return
    try:
        updates = dict(manual_sources=rows + added, approval=False, approved_version='', checked=None,
                       manual_checked_revision='', verification=[], evidence_candidates=None,
                       candidate_widget_epoch=str(uuid.uuid4()),
                       web_notice=f'{len(added)}건을 미검증 자료로 등록했습니다. 원문 대조는 최종 검수에서 합니다.')
        apply_session_patch(state, updates, ['web_error'])
    except Exception:
        state['web_error'] = '등록을 반영하지 못했습니다. 등록 자료 목록과 복구 상태를 확인하세요.'


def render_web_import():
    st.subheader('웹 HTML 원문 가져오기')
    st.caption('명시적으로 활성화하고 수집 버튼을 누를 때만 해당 URL에 요청합니다. 원문 파일은 로컬에 보관되며 사실 검증이나 AI 전송은 수행하지 않습니다.')
    enabled = bind(st.checkbox, '실제 웹 원문 수집 활성화', key='web_enabled')
    bind(st.text_area, '수집할 원문 URL (한 줄에 하나, 최대 8개)', key='web_batch_urls', height=120)
    action_button(st.button, '웹 원문 일괄 수집·등록', key='web_batch_run', on_click=run_web_batch)
    st.caption('순서대로 한 번씩만 수집합니다(자동 재시도 없음). 출처·발행일은 페이지 정보에서 자동으로 채우며 '
               '본문에서 찾은 날짜는 "추정"으로 표시합니다. 등록한 자료는 미검증이므로 최종 검수에서 원문을 대조하세요.')
    if st.session_state.get('web_error'):
        st.warning(st.session_state['web_error'])
    if st.session_state.get('web_notice'):
        st.info(st.session_state['web_notice'])
    if st.session_state.get('web_batch_results'):
        st.dataframe(web_batch.table(st.session_state['web_batch_results']), hide_index=True)
    with st.expander('단건 수집·미리보기 후 직접 확인 등록 (고급)', expanded=False):
        render_single_web_import(enabled)


def render_single_web_import(enabled):
    url = bind(st.text_input, '수집할 원문 URL', key='web_url', on_change=reset_web_preview)
    if action_button(st.button, 'HTML 원문 수집', key='web_fetch') and not transition_pending(st.session_state):
        owner = request_owner(st.session_state)
        st.session_state['web_preview'] = None
        clear_web_confirmation()
        st.session_state.pop('web_notice', None)
        st.session_state.pop('web_error', None)
        try:
            preview = collect_preview(url, data_dir.parent, enabled=enabled)
        except WebImportError as error:
            prefix = '수집 실패 — 이번에 등록할 본문이 없습니다. ' if enabled else ''
            if owns_response(st.session_state, owner):
                st.session_state['web_error'] = prefix + str(error)
        else:
            if not owns_response(st.session_state, owner) or url != st.session_state.get('web_url'):
                return
            st.session_state['web_preview'] = preview
            st.session_state['web_title'] = preview.title or ''
            st.session_state['web_publisher'] = ''
            st.session_state['web_text'] = preview.text
    if st.session_state.get('web_error'):
        st.warning(st.session_state['web_error'])
    if st.session_state.get('web_notice'):
        st.info(st.session_state['web_notice'])
    preview = st.session_state.get('web_preview')
    if preview is None:
        return
    if url != preview.requested_url:
        st.warning('입력 URL이 변경되어 이전 결과를 등록할 수 없습니다. 새 URL을 수집하세요.')
        return
    st.text('최종 URL: ' + preview.final_url)
    with st.expander('수집 원본·본문 해시', expanded=False):
        st.text('원본 바이트 SHA-256: ' + preview.raw_sha256)
        st.text('추출 본문 SHA-256: ' + preview.text_sha256)
    if preview.quality_warning:
        st.warning('미리보기 확인 필요 — 원문과 비교하세요. ' + preview.quality_warning)
    bind(st.text_input, '수집 자료 제목 (없으면 직접 입력)', key='web_title', on_change=clear_web_confirmation)
    bind(st.text_input, '수집 자료 출처 (직접 확인)', key='web_publisher', on_change=clear_web_confirmation)
    bind(st.text_area, '추출 본문 미리보기·수정', key='web_text', on_change=clear_web_confirmation)
    st.caption('제목·출처·본문을 수정하면 확인이 취소됩니다. 등록 후 해시는 수정된 텍스트 기준입니다. 원문 속 명령문도 신뢰하지 마세요.')
    bind(st.checkbox, '현재 URL과 본문을 확인했으며 미검증 자료로 등록합니다.', key='web_confirm', on_change=confirm_web_preview)
    action_button(st.button, '확인한 웹 본문 등록', key='web_register', on_click=register_web_preview)


def manual_fields(prefix, row=None):
    row = row or {}
    st.text_input('자료 제목', value=row.get('title', ''), key=prefix + 'title')
    st.text_input('발행기관 또는 출처', value=row.get('publisher', ''), key=prefix + 'publisher')
    st.text_input('원문 URL (선택)', value=row.get('url', ''), key=prefix + 'url')
    st.text_input('발행일 (선택, YYYY-MM-DD)', value=row.get('published_at', ''), key=prefix + 'published_at')
    st.text_area('원문 텍스트', value=row.get('text', ''), key=prefix + 'text')


@guard_restore_callback
def restore_selected_candidate():
    """Callback executes before widgets. All fallible preparation precedes commit."""
    try:
        discovery = st.session_state.get('recovery_discovery')
        selected = st.session_state.get('recovery_candidate_selection')
        candidate = next(c for c in discovery.candidates if c.work_id == selected)
        store = RecoveryStore(data_dir.parent)
        snapshot = store.load(candidate.work_id)
        if snapshot is None or snapshot.sha256 != candidate.sha256:
            raise RecoveryError('Candidate disappeared or changed.')
        new_id = str(uuid.uuid4())
        contexts = st.session_state.get('recovery_contexts', Contexts())
        if (new_id == candidate.work_id or new_id == st.session_state.get('active_work_id') or
                any(c.recovery_work_id == new_id for c in contexts.entries)):
            raise RecoveryError('New work identity collision.')
        created_at = datetime.now(ZoneInfo('Asia/Seoul')).isoformat()
        prepared = prepare_restored_state(snapshot.work, new_work_id=new_id,
                    created_at=created_at, max_bytes=store.max_bytes)
        contexts = activate(contexts, recovery_work_id=new_id, created_at=created_at,
                            source_key='new:' + new_id,
                            has_content=any(prepared[k].strip() for k in ('topic','references','draft_title','draft')))
        # A UUID alone is never proof of absence. No old candidate token is reused.
        if store.load(new_id) is not None:
            raise RecoveryError('New recovery identity already exists.')
        contexts = candidates_checked(contexts, snapshot_sha256=None)
    except Exception:
        st.session_state['recovery_apply_error'] = '복구를 중단했습니다. 후보 변경·삭제 또는 검증 실패를 확인하세요. 기존 편집 내용은 유지됩니다.'
        return
    remove = [key for key in st.session_state
              if key in ('editing_work', 'selected_file', 'load_error', 'load_success',
                         'revision_error', 'revision_success', 'manual_error', 'manual_success',
                         'recovery_apply_error', 'web_preview', 'web_url', 'web_title', 'web_publisher',
                         'web_text', 'web_enabled', 'web_confirm', 'web_confirmed_fingerprint',
                         'web_error', 'web_notice', 'find_results', 'find_epoch', 'find_error', 'find_notice') or key in AI_GENERATION_SESSION_KEYS or
              key.startswith(('manual_new_', 'manual_edit_', 'sentence_revision_', 'candidate_choice_', 'find_pick_',
                              'simple_edit_'))]
    remove.extend(key for key in (REVIEW, 'topic_pending', 'topic_notice') if key not in prepared)
    updates = dict(prepared, topic_committed=prepared['topic'], topic_epoch=new_id,
        **{work_autosave.SLOT: work_autosave.Autosave()},
        recovery_contexts=contexts, recovery_loaded_manual=False,
        recovery_restored_work_id=new_id, recovery_setup_failed=False,
        candidate_widget_epoch=new_id, manual_form_epoch=new_id, recovery_candidate_choice='restored')
    # Revoke outside the journal: failed/interrupted rollback must not revive consent.
    # Keep OAuth handle and the same draft client's duplicate-attempt guards.
    st.session_state['topic_epoch'] = str(uuid.uuid4())
    reset_blogger_work(st.session_state)
    reset_final_review(st.session_state)
    clear_generation_request()
    st.session_state.pop('ai_generation_error', None)
    for key in semantic_restore_keys(st.session_state):
        st.session_state.pop(key, None)
    try:
        apply_session_patch(st.session_state, updates, remove)
        if VISIT in st.session_state:
            new_visit(st.session_state)
    except Exception:
        st.session_state['recovery_apply_error'] = (
            '복구 원복 실패로 편집·저장·게시 판정을 차단했습니다.' if restore_incomplete(st.session_state)
            else '복구 적용 실패로 기존 편집 상태를 유지했습니다.')


def recovery_autosave_allowed():
    if restore_incomplete(st.session_state) or st.session_state.get('recovery_discovery_refresh_failed', False):
        return False
    if st.session_state.get('recovery_discovery_clear', False):
        return True
    discovery = st.session_state.get('recovery_discovery')
    if st.session_state.get('recovery_rechecked', False):
        return owns_only_candidate(st.session_state.get('recovery_contexts', Contexts()),
                                   st.session_state.get('active_work_id', ''), discovery)
    # Only the explicitly restored NEW work bypasses the old-candidate gate.
    restored = st.session_state.get('recovery_restored_work_id')
    contexts = st.session_state.get('recovery_contexts', Contexts())
    authorized = st.session_state.get('recovery_authorized_work_ids', ())
    return bool((restored and restored == st.session_state.get('active_work_id') and
                 contexts.active_id == restored) or
                st.session_state.get('active_work_id') in authorized)


@guard_restore_callback
def refresh_recovery_candidates():
    if 'recovery_discovery' in st.session_state:
        st.session_state['recovery_rechecked'] = True
    st.session_state['recovery_discovery_refresh_failed'] = True
    st.session_state['recovery_discovery_clear'] = False
    try:
        result = RecoveryStore(data_dir.parent).discover()
    except RecoveryDiscoveryLimit as error:
        st.session_state['recovery_discovery_reason'] = error.reason
        st.session_state['recovery_discovery'] = None
        return
    except Exception:
        st.session_state['recovery_discovery_reason'] = 'unavailable'
        st.session_state['recovery_discovery'] = None
        return
    st.session_state['recovery_discovery'] = result
    st.session_state['recovery_discovery_refresh_failed'] = bool(result.rejected)
    st.session_state.pop('recovery_discovery_reason', None)
    selected = st.session_state.get('recovery_candidate_selection')
    if selected not in {c.work_id for c in result.candidates}:
        st.session_state.pop('recovery_candidate_selection', None)


def render_recovery_candidates():
    """One startup inspection per session. Selection never applies a snapshot.

    Existing candidates block ordinary new-work autosave. An explicitly restored
    work has its own newly checked UUID/context. Our later autosaves are not startup
    candidates. The restore callback re-loads/checks the displayed candidate token.
    """
    if 'recovery_discovery' not in st.session_state:
        refresh_recovery_candidates()
    action_button(st.button, '복구 후보 다시 확인', key='recovery_refresh', on_click=refresh_recovery_candidates)
    discovery = st.session_state['recovery_discovery']
    if discovery is None:
        reason = {'entries': '전체 디렉터리 항목 한도 초과', 'candidates': 'UUID JSON 후보 처리 한도 초과',
                  'bytes': '누적 읽기 용량 한도 초과'}.get(st.session_state.get('recovery_discovery_reason'), '탐색 또는 검증 오류')
        st.warning('복구 후보 확인 실패: ' + reason + '. 복구본은 새로 만들지 않습니다. 작업 파일 저장은 사용할 수 있습니다.')
        return
    st.session_state['recovery_discovery_clear'] = not (discovery.candidates or discovery.rejected)
    if discovery.rejected:
        st.warning(f'검증할 수 없는 복구 파일 {discovery.rejected}개를 제외했습니다. 복구본은 새로 만들지 않습니다.')
    if not discovery.candidates:
        return
    with st.expander('복구 후보 확인', expanded=True):
        summaries = {c.work_id: c for c in discovery.candidates}
        selected = bind(st.selectbox, '복구 후보 선택', list(summaries), key='recovery_candidate_selection',
            format_func=lambda key: summaries[key].title + ' | ' + summaries[key].saved_at + ' | ' + key)
        action_button(st.button, '선택한 후보를 새 미저장 작업으로 복구', key='recovery_apply',
                  on_click=restore_selected_candidate)
        if 'recovery_apply_error' in st.session_state:
            st.warning(st.session_state['recovery_apply_error'])
        if action_button(st.button, '새 작업으로 계속', key='recovery_continue_new'):
            st.session_state['recovery_candidate_choice'] = 'new'
        else:
            st.session_state.setdefault('recovery_candidate_choice', 'inspect')
        st.caption('후보 선택만으로는 적용되지 않습니다. 복구 버튼은 승인·검증을 초기화한 새 작업을 만듭니다. 원본은 유지됩니다.')
        if st.session_state['recovery_candidate_choice'] == 'restored':
            st.info('새 미저장 작업으로 복구했습니다. 기존 수동 파일과 원본 복구본은 변경하지 않았습니다.')
        elif st.session_state['recovery_candidate_choice'] == 'new':
            st.info('새 작업을 계속할 수 있습니다. 기존 후보가 있어 복구본은 새로 만들지 않습니다.')
        else:
            st.info('현재 작업의 UUID·저장 해시가 일치하는 자기 복구본입니다. 복구본 저장을 계속합니다.'
                    if owns_only_candidate(st.session_state.get('recovery_contexts', Contexts()),
                                           st.session_state.get('active_work_id', ''), discovery)
                    else '복구 후보를 확인 중입니다. 복구본은 새로 만들지 않습니다.')


def recovery_snapshot(store, work_id, created_at):
    state = st.session_state
    return build_recovery_work(
        topic=state.get('topic', ''), references=state.get('references', ''),
        draft_title=state.get('draft_title', ''), draft=state.get('draft', ''),
        recovery_work_id=work_id, created_at=created_at,
        metadata=metadata(work_id=work_id), max_bytes=store.max_bytes)


def work_has_content():
    state = st.session_state
    return (any(state.get(key, '').strip() for key in ('topic', 'references', 'draft_title', 'draft'))
            or REVIEW in state or any(state.get(key) for key in MATERIALS))


def autosave_new_work():
    """End-of-rerun recovery snapshot of session-created work, for when its file cannot be written.

    Recovery identities/tokens never authorize or alter manual-save bindings.
    Manual loads stay excluded, even after editing; explicit restore creates a new work.
    """
    if not autosave_slot().problem:
        return  # The work's own file holds every change; no second copy to recover from.
    if transition_pending(st.session_state) or not recovery_autosave_allowed():
        return
    if st.session_state.get('recovery_loaded_manual', False):
        return
    baseline = st.session_state.get('recovery_manual_baseline')
    if baseline and baseline == (st.session_state.get('active_work_id'), manual_fingerprint()):
        return  # Identical to the manual file just written: no duplicate snapshot.
    has_content = work_has_content()
    contexts = st.session_state.get('recovery_contexts', Contexts())
    # No filesystem access or UUID allocation on an initial empty screen.
    if not has_content and contexts.active is None:
        return
    ensure_document_states()
    source = 'new:' + st.session_state['active_work_id']
    context = next((c for c in contexts.entries if c.source_key == source), None)
    contexts = activate(contexts,
                        recovery_work_id=context.recovery_work_id if context else str(uuid.uuid4()),
                        created_at=context.created_at if context else datetime.now(ZoneInfo('Asia/Seoul')).isoformat(),
                        source_key=source, has_content=has_content)
    st.session_state['recovery_contexts'] = contexts
    if not has_content or contexts.active.phase not in ('pending', 'ready'):
        return
    store = RecoveryStore(data_dir.parent)
    if contexts.active.phase == 'pending':
        try:
            candidate = store.load(contexts.active.recovery_work_id)
            contexts = candidates_checked(contexts, snapshot_sha256=candidate.sha256 if candidate else None)
        except Exception as error:
            # Inspection failure cannot be treated as confirmed absence.
            contexts = inspection_failed(contexts, error)
        st.session_state['recovery_contexts'] = contexts
    if not can_save(contexts):
        return
    try:
        context = contexts.active
        work = recovery_snapshot(store, context.recovery_work_id, context.created_at)
        result = store.save(work, expected_sha256=context.expected_sha256)
        contexts = save_succeeded(contexts, result)
        if st.session_state.get('recovery_rechecked', False):
            discovery = st.session_state.get('recovery_discovery')
            if discovery and len(discovery.candidates) == 1 and discovery.candidates[0].work_id == result.work['work_id']:
                st.session_state['recovery_discovery'] = replace(discovery, candidates=(
                    replace(discovery.candidates[0], sha256=result.sha256, saved_at=result.saved_at,
                            title=result.work['v0.2'].get('draft_title', '')[:200]),))
    except Exception as error:
        # Autosave must never interrupt editing/manual saves or expose raw data.
        contexts = save_failed(contexts, error if isinstance(error, RecoveryError)
                               else RecoveryError('Autosave failed.'))
    st.session_state['recovery_contexts'] = contexts


def manual_fingerprint():
    """Digest of what a new manual save writes for the active work."""
    state = st.session_state
    work_id = state.get('active_work_id', '')
    payload = [state.get('topic', ''), state.get('references', ''), state.get('draft_title', ''),
               state.get('draft', ''), metadata(work_id)]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
                          .encode('utf-8')).hexdigest()


ARCHIVE_FAILED = '저장은 완료됐지만 이 세션의 자동 저장본을 정리하지 못했습니다. 자동으로 다시 시도하지 않습니다.'
ARCHIVE_LOCK_LEFT = '저장은 완료됐고 자동 저장본도 정리했지만 잠금 파일 1개는 옮기지 못했습니다. 복구 후보로는 표시되지 않습니다.'


def archive_saved_autosave(source_key, data, *, same_text=True):
    """After a successful save, move only this session's matching snapshot.

    Owned means: this session's context for source_key holds a confirmed token and
    the file still has exactly that checksum. Topic, references and draft must match
    the manual file (same_text=False: the file is a later state of the same work than the snapshot).
    Returns a warning text, or None. Never deletes, never retries.
    """
    contexts = st.session_state.get('recovery_contexts', Contexts())
    context = next((c for c in contexts.entries if c.source_key == source_key), None)
    if context is None or context.phase != 'ready' or type(context.expected_sha256) is not str:
        return None
    try:
        store = RecoveryStore(data_dir.parent)
        current = store.load(context.recovery_work_id)
        if (current is None or current.sha256 != context.expected_sha256 or
                same_text and any(current.work.get(key) != data.get(key) for key in ('블로그 주제', '참고자료', '원고'))):
            return None
        day = datetime.now(ZoneInfo('Asia/Seoul')).strftime('%Y%m%d')
        target = data_dir / 'private' / 'recovery-archive' / f'{day}-saved-{context.recovery_work_id}'
        lock_moved = store.archive(context.recovery_work_id, expected_sha256=current.sha256, destination=target)
    except Exception:
        return ARCHIVE_FAILED
    st.session_state['recovery_contexts'] = Contexts(
        tuple(c for c in contexts.entries if c.recovery_work_id != context.recovery_work_id),
        None if contexts.active_id == context.recovery_work_id else contexts.active_id)
    return None if lock_moved else ARCHIVE_LOCK_LEFT


@guard_restore_callback
def confirm_cleanup_warning(work_id):
    st.session_state['recovery_contexts'] = acknowledge_cleanup_warning(
        st.session_state.get('recovery_contexts', Contexts()), work_id)


def render_autosave_status():
    if restore_incomplete(st.session_state):
        return
    contexts = st.session_state.get('recovery_contexts', Contexts())
    context = contexts.active
    if not recovery_autosave_allowed() or not autosave_slot().problem:
        pass  # Discovery UI explains the block; notifications remain independent.
    elif st.session_state.get('recovery_loaded_manual', False):
        st.caption('복구본 제외: 불러온 기존 작업은 저장 버튼으로 저장하세요.')
    elif context and context.phase == 'candidate':
        st.warning('기존 복구 스냅샷이 있어 새로 만들지 않습니다. 기존 복구본은 유지됩니다.')
    elif context and context.phase == 'paused':
        messages = {
            'conflict': '복구본 변경 또는 잠금 충돌', 'limit': '복구본 크기 제한 초과',
            'save_uncertain': '저장 결과 확인 불가 — 이전 해시로 재시도하지 않습니다.',
        }
        st.warning('복구본 저장 중지: ' + messages.get(context.last_error, '복구본 확인 또는 저장 오류')
                   + ' 저장 버튼은 계속 사용할 수 있습니다.')
    elif context and can_save(contexts):
        st.caption('신규 작업 복구본 저장 완료 — 작업 파일과 별도로 관리됩니다.')
    if (context and context.cleanup_warning_pending and
            not st.session_state.get('recovery_loaded_manual', False) and
            context.source_key == 'new:' + st.session_state.get('active_work_id', '')):
        st.warning('성공으로 확인된 저장에서 발생한 잠금 정리 경고가 남아 있습니다. 확인할 때까지 유지됩니다.')
        action_button(st.button, '잠금 정리 경고 확인', key='cleanup_ack_' + context.recovery_work_id,
                  on_click=confirm_cleanup_warning, args=(context.recovery_work_id,))



def new_work_file(work_id, now):
    """지금 화면의 작업을 담을 새 파일의 (경로, 내용). 쓰지는 않는다."""
    state = st.session_state
    data = {
        "블로그 주제": state.get("topic", ""),
        "참고자료": state.get("references", ""),
        "저장한 날짜와 시간": now.isoformat(timespec="microseconds"),
    }
    data["work_id"] = work_id
    data["원고"] = st.session_state.get("draft", "")
    data["v0.2"] = metadata(data["work_id"])
    review_record.attach(state, data)
    return data_dir / now.strftime("blog_%Y%m%d_%H%M%S_%f.json"), data


def save_manual_copy():
    file_path, data = new_work_file(str(uuid.uuid4()), seoul_now())
    data_dir.mkdir(exist_ok=True)
    atomic_write(file_path, data, new=True)
    return file_path, data


def seoul_now():
    return datetime.now(ZoneInfo("Asia/Seoul"))


def autosave_slot():
    return st.session_state.setdefault(work_autosave.SLOT, work_autosave.Autosave())


def update_work(data):
    """파일에서 읽은 작업에 지금 화면의 내용을 넣는다."""
    state = st.session_state
    data["블로그 주제"] = state.get("topic", "")
    data["참고자료"] = state.get("references", "")
    data["원고"] = state["draft"]
    data["v0.2"] = metadata()
    review_record.attach(state, data)


def settle_autosave():
    """자동 저장이 바꾼 파일을 이 화면의 저장 기준으로 삼는다. 파일이 우리가 쓴 그대로일 때만.

    저장 직후 실행이 끊겨 여기까지 오지 못했으면 다음 실행의 autosave_work가 다시 부른다."""
    state = st.session_state
    slot = autosave_slot()
    written = slot.written
    if written is None:
        return
    path, owner = data_dir / written.name, written.owner
    try:
        intact = state.get('active_work_id') == owner and digest(path) == written.digest
    except (OSError, ValueError):
        intact = False
    if intact:
        stamp, work_id = written.stamp, written.data.get('work_id', owner)
        if work_id != owner:  # kept in a separate file: move this screen to the new work ID
            unchanged = work_stamp() == stamp
            follow_saved_copy(work_id, for_work(ensure_document_states(), work_id))
            stamp = work_stamp() if unchanged else ''
        bind_work(path, written.data, written.digest)
        state['workspace_saved_stamp'] = stamp
        slot.saved_at, slot.problem, slot.keep_copy = written.at, '', False
        archive_saved_autosave('new:' + owner, written.data, same_text=False)
    slot.written = None


def autosave_work():
    """바뀐 작업을 그 작업의 파일에 저장한다. 파일이 없으면 만든다. 외부 호출 없음.

    세션 값을 바꾼 채 끊기지 않도록 파일을 바꾼 뒤의 처리는 settle_autosave 한 곳에서만 한다."""
    state = st.session_state
    if restore_incomplete(state):
        return
    slot = autosave_slot()
    for _ in range(2):  # the second pass only when a run that was cut off wrote in between
        turn = slot.turn
        settle_autosave()
        if work_saved():
            slot.problem = ''
        if transition_pending(state) or work_saved() or not work_has_content():
            return
        ensure_document_states()
        try:
            wrote = write_work(slot, turn)
        except (OSError, ValueError) as error:
            state.get('active_work_id')  # a run that was cut off ends here instead of reporting
            slot.problem = str(error)
            return
        if wrote:
            settle_autosave()
            return


def write_work(slot, turn):
    """지금 작업을 파일에 쓴다. 쓰던 파일을 덮어쓰면 안 되는 경우에는 그 파일을 그대로 두고 새 파일에 쓴다."""
    state = st.session_state
    owner, editing, stamp, now = state['active_work_id'], state.get('editing_work'), work_stamp(), seoul_now()
    work_id, notice = owner, ''
    if editing is not None:
        path = data_dir / editing[0]
        try:
            data = read_work(path)
        except FileNotFoundError:
            reason = '파일이 없어져서'
        except ValueError:
            reason = '파일을 읽을 수 없어서'
        else:
            if editing[1] != owner or data.get('work_id', 'legacy:' + path.name) != owner:
                reason = '파일에 다른 작업이 들어 있어서'
            elif data.get('원고', '').strip() and not state['draft'].strip():
                reason = '화면의 원고가 비어 있어서'
            else:
                reviewed = review_record.KEY in data.get('v0.2', {})
                update_work(data)
                keep = slot.keep_copy or reviewed and review_record.KEY not in data['v0.2']
                try:
                    return work_autosave.store(
                        slot, turn, path, data, stamp, owner, now, expected=editing[4],
                        copy_path=work_autosave.copy_path(data_dir, path.name, now) if keep else None)
                except WorkFileChanged:
                    reason = '다른 창이나 프로그램에서 파일이 바뀌어서'
        work_id = str(uuid.uuid4())
        notice = f'{reason} {path.name} 파일은 그대로 두고, 지금 작업은 새 파일에 저장합니다.'
    path, data = new_work_file(work_id, now)
    wrote = work_autosave.store(slot, turn, path, data, stamp, owner, now)
    if wrote:
        slot.own_file = slot.select_file = path.name
        slot.notice = notice or slot.notice
    return wrote


def render_autosave(place):
    """모든 화면 맨 위의 저장 상태 한 줄."""
    state, slot = st.session_state, autosave_slot()
    if restore_incomplete(state):
        return
    with place:
        if slot.notice:
            st.warning(slot.notice)
        if slot.problem:
            st.error('자동 저장을 못 하고 있습니다: ' + slot.problem + ' · 화면을 누를 때마다 다시 시도합니다. '
                     '앱을 닫기 전에 원고를 메모장 등에 복사해 두세요.')
        elif transition_pending(state):
            st.caption('자동 저장 잠시 멈춤 · 1단계에서 주제 변경을 정하면 다시 저장합니다.')
        elif work_saved():
            st.caption('자동 저장됨 · ' + (slot.saved_at.strftime('%m/%d %H:%M:%S') + ' · ' if slot.saved_at else '')
                       + state['editing_work'][0])
        elif work_has_content():
            st.caption('저장할 변경이 있습니다 · 화면을 누르면 자동으로 저장합니다.')


def revoke_topic_permissions(state):
    state['topic_epoch'] = str(uuid.uuid4())
    state.pop(SCOPE_STATE, None)
    invalidate_manual_review()
    clear_generation_request()
    for key in (*AI_GENERATION_SESSION_KEYS, 'ai_generation_attempt', 'ai_generation_error',
                'tavily_binding', 'tavily_approval', 'tavily_slot', 'tavily_status',
                'web_url', 'web_title', 'web_publisher', 'web_text', 'web_enabled', 'web_notice'):
        state.pop(key, None)
    reset_web_preview()
    reset_semantic_review(state)
    reset_final_review(state)
    reset_blogger_work(state)


@guard_restore_callback
def propose_topic():
    state = st.session_state
    proposed, committed = state['topic'], state['topic_committed']
    if proposed == committed and 'topic_pending' not in state:
        return
    held = state.get(REVIEW, {})
    has_material = (any(state.get(key) for key in MATERIALS)
                    or any(held.get(key) for key in (*MATERIALS, 'references'))
                    or any(state.get(key, '').strip() for key in ('draft', 'draft_title', 'references')))
    if 'topic_pending' in state or has_material:
        state['topic_pending'] = proposed
        state['topic'] = committed
    else:
        state['topic_committed'] = proposed
        state.pop(REVIEW, None)
    state.pop('topic_notice', None)
    revoke_topic_permissions(state)


def file_with_current_text():
    """지금 작업의 글·자료가 그대로 들어 있는 작업 파일 이름. 없으면 None.

    주제를 바꾸려 하면 화면의 근거 연결과 검수가 먼저 풀린다. 자동 저장된 파일에는 풀리기 전 상태가 있으므로 그 파일을 쓴다."""
    state = st.session_state
    editing = state.get('editing_work')
    if not editing or editing[1] != state.get('active_work_id'):
        return None
    try:
        data, file_digest = read_work_snapshot(data_dir / editing[0])
    except (OSError, ValueError):
        return None
    meta = data.get('v0.2', {})
    same = (file_digest == editing[4]
            and (data['블로그 주제'], data['참고자료'], data.get('원고', ''), meta.get('draft_title', ''))
            == tuple(state.get(key, '') for key in ('topic', 'references', 'draft', 'draft_title'))
            and all(meta.get(key, []) == state.get(key, []) for key in (*MATERIALS, 'draft_revision_history'))
            and all(meta.get(key) == state.get(key) for key in (REVIEW, AI_REVIEW_RECORDS, SCOPE_HISTORY)))
    return editing[0] if same else None


@guard_restore_callback
def resolve_topic(owner, proposed, choice):
    state = st.session_state
    if request_owner(state) != owner or state.get('topic_pending') != proposed:
        return
    if choice == 'cancel' or proposed == state['topic']:
        state.pop('topic_pending', None)
        state['topic_notice'] = ('info', '주제 변경을 취소했습니다. 실행에 필요한 승인은 다시 받아야 합니다.')
        return
    saved = file_with_current_text() if choice == 'new' else None
    if choice == 'new' and saved is None:
        try:
            path, data = save_manual_copy()
            if read_work(path) != data:
                raise ValueError('saved data mismatch')
            saved = path.name
        except (OSError, ValueError):
            state['topic_notice'] = ('error', '기존 작업 저장을 확인하지 못해 전환을 중단했습니다. 기존 편집 내용과 변경 대기가 유지됩니다.')
            return
        if request_owner(state) != owner or state.get('topic_pending') != proposed:
            return
    updates = dict(topic=proposed, topic_committed=proposed, references='', sources=[],
                   common_search_results=[], manual_sources=[], evaluations=[])
    remove = ['topic_pending', 'workspace_saved_stamp']
    remove.extend(key for key in state if key.startswith(('manual_new_', 'manual_edit_', 'sentence_revision_')))
    if choice == 'new':
        updates.update(active_work_id=str(uuid.uuid4()), draft='', draft_title='', draft_revision_history=[],
                       recovery_loaded_manual=False, manual_form_epoch=str(uuid.uuid4()))
        updates[work_autosave.SLOT] = work_autosave.Autosave()
        remove += [REVIEW, AI_REVIEW_RECORDS, SCOPE_HISTORY, 'editing_work', 'selected_file',
                   'recovery_restored_work_id', 'recovery_setup_failed', 'recovery_rechecked',
                   'recovery_discovery', 'recovery_candidate_choice', 'recovery_candidate_selection']
    else:
        updates[REVIEW] = carried_material(state)
    updates['document_states'] = new_book([], updates.get('active_work_id', state['active_work_id']))
    revoke_topic_permissions(state)
    apply_session_patch(state, updates, remove)
    if VISIT in state:
        new_visit(state)
    state['topic_notice'] = ('success', f'이전 작업을 {saved}에 저장하고 새 작업을 시작했습니다.' if saved
                             else '같은 작업의 주제를 수정했습니다. 이전 자료는 재검토 목록에 보존됩니다.')


def render_topic_transition():
    state = st.session_state
    if state.get('topic_notice'):
        status, message = state['topic_notice']
        {'error': st.error, 'success': st.success, 'info': st.info}[status](message)
    if 'topic_pending' not in state:
        return
    proposed = state['topic_pending']
    st.warning(TOPIC_BLOCKED)
    st.text('변경하려는 주제 · ' + proposed)
    owner = request_owner(state)
    for choice, label in zip(('new', 'same', 'cancel'), TOPIC_CHOICES):
        action_button(st.button, label, key='topic_' + choice + '_' + owner[1],
                      on_click=resolve_topic, args=(owner, proposed, choice))


@guard_restore_callback
def review_topic_material(owner, group, keys, action):
    state = st.session_state
    if not owns_response(state, owner) or REVIEW not in state:
        return
    held = state[REVIEW]
    if group == 'draft':
        if draft_pending(state) and keys == (draft_version(),):
            revoke_topic_permissions(state)
            state[REVIEW] = {**held, 'draft_pending': False}
        return
    rows = [row for row in held[group] if item_key(group, row) in keys]
    if not rows or len(rows) != len(keys):
        return
    excluded = set(held['excluded'])
    if action == 'exclude':
        state[REVIEW] = {**held, 'excluded': sorted(excluded.union(keys))}
        return
    if action == 'batch' and any(item_key(group, row) in excluded
                                  or relevance_hint(state['topic'], group, row)[0] != '관련성 높음'
                                  for row in rows):
        return
    try:
        updates = release_material(state, group, rows)
        if group in ('sources', 'common_search_results'):
            results = search_results(updates.get('sources', state.get('sources', [])),
                                     updates.get('common_search_results', state.get('common_search_results', [])))
            updates['document_states'] = new_book(results, state['active_work_id'])
            updates['evaluations'] = evaluate_sources(updates.get('sources', state.get('sources', [])))
    except ValueError as error:
        state['topic_notice'] = ('error', str(error))
        return
    invalidate_generation_selection()
    reset_final_review(state)
    apply_session_patch(state, updates, ['topic_notice'])


def render_topic_review():
    state = st.session_state
    if REVIEW not in state or transition_pending(state):
        return
    held = state[REVIEW]
    owner = request_owner(state)
    if held['draft_pending']:
        st.warning(DRAFT_BLOCKED)
        with st.expander('이전 원고 보기'):
            st.text(state.get('draft_title', ''))
            st.text(state.get('draft', ''))
        action_button(st.button, '현재 주제에 맞게 이전 원고를 확인했음',
                      key='topic_review_draft_' + owner[1], on_click=review_topic_material,
                      args=(owner, 'draft', (draft_version(),), 'release'))
    if not any(held[key] for key in (*MATERIALS, 'references')):
        return
    with st.expander('이전 주제 자료 재검토'):
        st.caption('확인 전 자료와 제외한 자료는 생성에 사용되지 않습니다. 검색 요약은 확인 후에도 AI 원문으로 사용되지 않습니다.')
        high = tuple(item_key('manual_sources', row) for row in held['manual_sources']
                     if item_key('manual_sources', row) not in held['excluded']
                     and relevance_hint(state['topic'], 'manual_sources', row)[0] == '관련성 높음')
        if high:
            action_button(st.button, '관련성 높은 자료 일괄 확인', key='topic_review_batch_' + owner[1],
                          on_click=review_topic_material, args=(owner, 'manual_sources', high, 'batch'))
        for group in (*MATERIALS, 'references'):
            for row in held[group]:
                key = item_key(group, row)
                if group == 'references':
                    st.text(row)
                else:
                    label, reason = relevance_hint(state['topic'], group, row)
                    st.text(row['title'])
                    if key in held['excluded']:
                        label, reason = '관련성 낮음', '사용자가 제외했습니다. 보존된 자료는 확인 후 다시 포함할 수 있습니다.'
                    st.caption(label + ' · ' + reason)
                    if group == 'manual_sources':
                        st.text(row['text'])
                    elif group == 'common_search_results':
                        summary = row['metadata'].get('summary')
                        st.text(summary if isinstance(summary, str) else row.get('url') or '')
                    else:
                        st.text(row['topic'] + ' · ' + row['policy'])
                action_button(st.button, '이전 참고자료 개별 확인' if group == 'references' else '자료 개별 확인',
                              key='topic_release_' + key, on_click=review_topic_material,
                              args=(owner, group, (key,), 'release'))
                if group != 'references' and key not in held['excluded']:
                    action_button(st.button, '관련성 낮음으로 제외', key='topic_exclude_' + key,
                                  on_click=review_topic_material, args=(owner, group, (key,), 'exclude'))


def show_stored_approval():
    """The file never stores this approval while sentence scopes were changed by hand; show the same here."""
    if scope_binding(st.session_state):
        st.session_state.update(approval=False, approved_version='', checked=None, publication_ready=False)


def follow_saved_copy(work_id, documents):
    """새 파일의 작업 ID로 옮긴다. 내용은 그대로이므로 검수와, 그 검수로 만든 게시용 원고·대표 이미지를 유지한다."""
    state = st.session_state
    had_local_review = state.get('semantic_review') is not None
    before = review_revision(state)
    review_record.rebind(state, work_id, documents)
    after = review_revision(state)
    for key in ('publication_copy', 'card_image'):
        made = state.get(key)
        if made and made['final'] == before:
            state[key] = dict(made, final=after)
    show_stored_approval()
    synchronize_scope(state)
    if had_local_review:
        run_local_review()


def save_new_work():
    """현재 내용을 새 파일로 저장하고 이 화면의 작업을 그 파일에 묶는다."""
    slot = autosave_slot()
    editing = st.session_state.get('editing_work')
    if editing and editing[0] == slot.own_file:
        # 자동 저장이 이 새 작업의 파일을 이미 만들었다. 같은 작업의 파일을 하나 더 만들지 않는다.
        show_stored_approval()
        if save_loaded_work(slot.own_file, done='저장되었습니다'):
            slot.own_file = ''
        return
    try:
        file_path, data = save_manual_copy()
    except (OSError, ValueError) as error:
        st.error(f"저장하지 못했습니다: {error}")
        return
    filename = file_path.name
    if not confirm_saved_work(file_path, data):
        return
    withheld = review_record.withheld(st.session_state)
    previous_source = 'new:' + st.session_state.get('active_work_id', '')
    # Transfer permission only after successful manual creation. Tokens
    # remain in their old contexts; autosave allocates/checks a fresh UUID.
    if recovery_autosave_allowed() and not st.session_state.get('recovery_loaded_manual', False):
        authorized = tuple(st.session_state.get('recovery_authorized_work_ids', ()))
        st.session_state['recovery_authorized_work_ids'] = authorized + (st.session_state['active_work_id'], data['work_id'])
        st.session_state['recovery_rechecked'] = False
    follow_saved_copy(data['work_id'], data['v0.2']['document_states'])
    st.session_state["selected_file"] = filename
    st.session_state["recovery_loaded_manual"] = False
    st.session_state['workspace_saved_stamp'] = work_stamp()
    saved_by_hand()
    st.success(f"저장되었습니다: {filename}")
    if withheld:
        st.warning(REVIEW_WITHHELD)
    # The saved file now holds this content; drop our own matching autosave
    # and skip re-creating it under the new work ID until the content changes.
    archive_warning = archive_saved_autosave(previous_source, data)
    st.session_state['recovery_manual_baseline'] = (data['work_id'], manual_fingerprint())
    if archive_warning:
        st.warning(archive_warning)


def saved_by_hand():
    """저장 버튼으로 저장한 상태에서 자동 저장을 새로 시작한다. 자동 저장이 덮어쓰기 전에 이 상태의 사본을 남긴다."""
    st.session_state[work_autosave.SLOT] = slot = work_autosave.Autosave(keep_copy=True)
    slot.saved_at = seoul_now()


def save_loaded_work(filename, done='원고가 저장되었습니다'):
    """불러온(또는 방금 새로 저장한) 작업의 변경사항을 같은 파일에 저장한다."""
    state = st.session_state
    try:
        file_path = data_dir / filename
        data = read_work(file_path)
        expected = state.get("editing_work")
        identity = (file_path.name, data.get("work_id", "legacy:" + file_path.name))
        if not expected or expected[:2] != identity:
            raise ValueError("저장 대상 불일치: 불러온 작업의 파일명 또는 작업 ID와 다릅니다. 저장할 파일을 먼저 불러와 주세요.")
        update_work(data)
        replace_work(file_path, data, expected[4])
    except (OSError, ValueError) as error:
        st.error(f"원고를 저장하지 못했습니다: {error}")
        return False
    if not confirm_saved_work(file_path, data):
        return False
    state['workspace_saved_stamp'] = work_stamp()
    saved_by_hand()
    st.success(f"{done}: {filename}")
    if review_record.withheld(state):
        st.warning(REVIEW_WITHHELD)
    # Same rule as a new save: the file now holds this content.
    archive_warning = archive_saved_autosave('new:' + state.get('active_work_id', ''), data)
    state['recovery_manual_baseline'] = (state.get('active_work_id'), manual_fingerprint())
    if archive_warning:
        st.warning(archive_warning)
    return True


def render_resume():
    """빈 화면으로 시작했을 때 마지막 작업을 한 번에 연다."""
    state = st.session_state
    if state.get('editing_work') or transition_pending(state) or work_has_content():
        return
    latest = work_autosave.latest_work(data_dir)
    if latest is None:
        return
    offer_resume(latest, 'autosave_resume')
    if latest[0].endswith(auto_daily.WORK_SUFFIX):  # an automatic draft must not hide what the person was writing
        own = work_autosave.latest_work(data_dir, skip_suffix=auto_daily.WORK_SUFFIX)
        if own is not None:
            offer_resume(own, 'autosave_resume_own')


def offer_resume(latest, slot):
    state = st.session_state
    name, changed = latest
    if state.get(slot, (None,))[0] != latest:
        try:
            data = read_work(data_dir / name)
            title = data.get('v0.2', {}).get('draft_title') or data['블로그 주제'] or '제목 없음'
        except (OSError, ValueError):
            title = None
        state[slot] = (latest, title)
    title = state[slot][1]
    if title is None:
        return
    when = datetime.fromtimestamp(changed / 10**9, ZoneInfo('Asia/Seoul')).strftime('%m/%d %H:%M')
    with ui_style.card(st, 'resume' if slot == 'autosave_resume' else 'resume-own'):
        kind = '자동 초안' if name.endswith(auto_daily.WORK_SUFFIX) else '마지막 작업'
        st.text(f'{kind} · {title} · {when} 저장')
        action_button(st.button, '이어서 하기', key=slot + '_open', type='primary',
                      on_click=resume_work, args=(name,))


def render_revert():
    state = st.session_state
    if not work_saved():
        return
    name = state['editing_work'][0]
    latest = work_autosave.latest_copy(data_dir, name)
    if latest is None:
        return
    with st.expander('자동 저장 전 상태로 되돌리기'):
        st.caption(f'{latest[1]:%m/%d %H:%M}에 자동 저장이 이 파일을 바꾸기 전 상태를 남겨 두었습니다. '
                   '되돌리면 지금 상태도 남겨 두므로, 한 번 더 눌러 지금 상태로 돌아올 수 있습니다.')
        action_button(st.button, '이전 상태로 되돌리기', key='autosave_revert', on_click=revert_work,
                      args=(name, latest[0].name))


@guard_restore_callback
def save_auto_topics(folder, shown, key):
    try:
        auto_daily.Store(folder).replace_queue(st.session_state[key].splitlines(), shown)
        st.session_state['auto_daily_notice'] = '주제 목록을 저장했습니다.'
    except (OSError, auto_daily.AutoDailyError) as error:
        st.session_state['auto_daily_notice'] = f'저장하지 못했습니다: {error}'


@guard_restore_callback
def clear_stuck_run(folder):
    try:
        store = auto_daily.Store(folder)
        if store.stuck():
            store.release()
            auto_daily.resolve_running(store)
        st.session_state['auto_daily_notice'] = '멈춘 실행을 정리했습니다. 다음 예약부터 다시 실행합니다.'
    except (OSError, auto_daily.AutoDailyError) as error:
        st.session_state['auto_daily_notice'] = f'정리하지 못했습니다: {error}'


def render_auto_daily():
    """하루 1편 자동 초안의 마지막 결과와 주제 목록. 허용 실행 파일을 한 번이라도 쓴 PC에서만 보인다. 외부 호출 없음."""
    try:
        store = auto_daily.Store(auto_daily.default_folder())
        if not store.folder.is_dir():
            return
        topics, stuck = store.queue(), store.stuck()
    except (OSError, auto_daily.AutoDailyError):
        return
    summary = store.last_summary()
    with st.expander(f'하루 1편 자동 초안 · 남은 주제 {len(topics)}개'):
        st.text(summary or '아직 실행한 기록이 없습니다.')
        if stuck:
            st.warning('이전 실행이 끝나지 않은 채 멈춰 있어 자동 초안이 쉬고 있습니다(실행 중 PC가 꺼진 경우 등).')
            action_button(st.button, '멈춘 실행 정리', key='auto_daily_clear', on_click=clear_stuck_run, args=(store.folder,))
        # The key follows the file, so a list changed by a run or another window replaces the one on screen.
        key = 'auto_daily_topics_' + hashlib.sha256('\n'.join(topics).encode()).hexdigest()[:12]
        st.text_area('쓸 주제(한 줄에 하나, 위에서부터 하루 1개)', value='\n'.join(topics), key=key)
        action_button(st.button, '주제 목록 저장', key='auto_daily_save', on_click=save_auto_topics,
                      args=(store.folder, topics, key))
        if 'auto_daily_notice' in st.session_state:
            st.info(st.session_state.pop('auto_daily_notice'))


def render_home_controls():
    st.header(PAGES['home'])
    bind(st.text_input, "블로그 주제", key="topic", on_change=propose_topic)
    render_topic_transition()
    render_topic_review()
    bind(st.text_area, "참고자료", key="references")

    state = st.session_state
    st.caption("저장은 자동입니다. 주제를 적으면 작업 파일이 생기고, 바뀔 때마다 그 파일에 저장합니다.")
    if action_button(st.button, "새 작업 저장", key="저장", help="현재 내용을 별도의 새 파일로 저장합니다. 이미 저장한 작업이면 사본이 하나 더 생깁니다."):
        save_new_work()

    try:
        filenames = sorted(
            (path.name for path in data_dir.glob("*.json") if path.is_file()),
            reverse=True,
        )
    except OSError:
        filenames = []
        st.error("저장된 파일 목록을 읽을 수 없습니다.")

    if filenames:
        restored = state.get('recovery_restored_work_id') == state.get('active_work_id') and not state.get('editing_work')
        if state.get('selected_file') not in filenames:
            state.pop('selected_file', None)
        bind(st.selectbox, "불러오거나 저장할 작업 선택", filenames, key="selected_file",
             index=None if restored else 0)
        action_button(st.button, "불러오기", on_click=load_selected_file)
    else:
        st.info("저장된 JSON 파일이 없습니다.")

    if "load_error" in st.session_state:
        st.error(st.session_state.pop("load_error"))
    if "load_success" in st.session_state:
        st.success(st.session_state.pop("load_success"))
    if "load_warning" in st.session_state:
        st.warning(st.session_state.pop("load_warning"))

    selected_file = st.session_state.get("selected_file") if filenames else None
    if selected_file:
        st.caption(f"현재 선택한 저장 파일: {selected_file}")
        editing = st.session_state.get("editing_work")
        if not editing or editing[0] != selected_file:
            st.info("선택한 파일로 작업하려면 \"불러오기\"를 누르세요.")
    else:
        st.caption("현재 선택한 저장 파일: 없음")

    if action_button(st.button, "기존 작업 변경사항 저장", key="원고 저장", help="불러온 작업의 주제·참고자료·원고·검증·승인 상태를 같은 파일에 저장합니다."):
        if not selected_file:
            st.error("먼저 새 작업을 저장하거나 목록에서 저장할 작업을 선택해 주세요.")
        else:
            save_loaded_work(selected_file)
    render_revert()
    render_auto_daily()


def tavily_binding(state, topic):
    return approval_binding(search_payload(topic), state.get('active_work_id'),
                            os.environ.get('TAVILY_API_KEY', '').strip(), state.get('topic_epoch'))


def clear_stale_tavily_approval(state):
    binding = state.get('tavily_binding')
    if binding is not None and binding != tavily_binding(state, state.get('topic', '')):
        state.pop('tavily_approval', None)
        state.pop('tavily_slot', None)
        state.pop('tavily_binding', None)
        state['tavily_status'] = ('warning', '검색어·요청 조건·작업이 변경되어 새 승인이 필요합니다.')


def render_tavily_approval(topic):
    state = st.session_state
    clear_stale_tavily_approval(state)
    binding = tavily_binding(state, topic)
    state['tavily_binding'] = binding
    slot = state.setdefault('tavily_slot', str(uuid.uuid4()))
    work_id = state.get('active_work_id')
    approval = state.get('tavily_approval')
    pending = approval and state.get('tavily_status', (None,))[0] == 'pending'
    st.text('승인할 검색어 · ' + topic)
    conditions = {key: value for key, value in search_payload(topic).items() if key != 'query'}
    st.code(json.dumps(conditions, ensure_ascii=False), language='json')
    st.caption('예상 1크레딧 · 승인 1회당 POST 최대 1회')
    if action_button(st.button, 'Tavily 검색 1회 승인', key='tavily_approve_' + slot) and not pending:
        try:
            if transition_pending(state):
                raise BudgetError(TOPIC_BLOCKED)
            get_search_provider('tavily').approve(topic, work_id=work_id, approval_id=slot,
                                                   work_version=state.get('topic_epoch'))
        except (TavilyError, BudgetError) as error:
            state['tavily_status'] = ('error', str(error))
        else:
            state['tavily_approval'] = slot
            state['tavily_slot'] = str(uuid.uuid4())
            state['tavily_status'] = ('pending', '현재 검색 1회 승인됨 · 실행 버튼을 누르세요.')

    approval = state.get('tavily_approval')
    execute = action_button(st.button, 'Tavily 검색 실행', key='tavily_execute_' + (approval or 'none'))
    return execute, approval


def show_tavily_status():
    kind, message = st.session_state.get('tavily_status', (
        'warning', '아직 승인한 Tavily 검색이 없습니다. 맨 위 "자료 찾기"를 썼다면 여기서 따로 검색하지 않아도 됩니다.'))
    {'success': st.success, 'error': st.error, 'warning': st.warning, 'pending': st.info}[kind](message)


@guard_restore_callback
def find_sources():
    """자료 찾기: 현재 주제로 Tavily 검색 정확히 1회(승인 발급 → 예약 → 호출 → 정산). 자동 재시도 없음."""
    state = st.session_state
    if transition_pending(state):
        return
    for key in ('find_results', 'find_error', 'find_notice'):
        state.pop(key, None)
    ok, reason = tavily_free.availability()
    if not ok:
        state['find_error'] = reason
        return
    owner = request_owner(state)
    topic = state.get('topic', '')
    try:
        tavily_free.ensure_ledger(data_dir.parent)
        provider = get_search_provider('tavily')
        approval_id = str(uuid.uuid4())
        provider.approve(topic, work_id=owner[0], approval_id=approval_id, work_version=owner[1])
        rows = provider.search(topic, approval_id=approval_id, work_id=owner[0], work_version=owner[1])
    except (ProviderUnavailableError, TavilyError, BudgetError) as error:
        if owns_response(state, owner):
            state['find_error'] = str(error)
        return
    if not owns_response(state, owner):
        return
    found = tavily_free.candidates(rows)
    state['find_epoch'] = str(uuid.uuid4())
    state['find_results'] = found
    if not found:
        state['find_notice'] = '수집할 수 있는 HTTPS 검색 결과가 없습니다. 주제를 바꾸거나 URL을 직접 입력하세요. 자동으로 다시 검색하지 않습니다.'


def picked_find_urls(state):
    epoch = state.get('find_epoch', '')
    return [row['url'] for index, row in enumerate(state.get('find_results', []))
            if state.get(f'find_pick_{epoch}_{index}', row['official'])]


@guard_restore_callback
def collect_found_sources():
    """선택한 후보 URL만 기존 일괄 수집(web_batch)으로 수집한다. 검색 요약은 근거로 쓰지 않는다."""
    state = st.session_state
    if transition_pending(state):
        return
    for key in ('web_batch_results', 'web_error', 'web_notice', 'find_notice', 'web_chosen_notice'):
        state.pop(key, None)
    urls = picked_find_urls(state)
    if not urls:
        state['find_notice'] = '수집할 자료를 하나 이상 선택하세요.'
        return
    state['web_batch_urls'] = chr(10).join(urls)
    register_web_urls(urls)
    state['find_notice'] = '선택한 자료의 수집을 마쳤습니다. 결과는 아래 "웹 HTML 원문 가져오기" 표에서 확인하세요.'


def render_find_sources():
    state = st.session_state
    st.subheader('자료 찾기')
    topic = state.get('topic', '')
    used, limit = tavily_free.usage(data_dir.parent)
    ok, reason = tavily_free.availability()
    st.caption(f'이번 달 Tavily 검색 {used}/{limit}회 · 버튼 1회 = 검색 1회(basic 1크레딧) · 자동 재시도 없음')
    action_button(st.button, '자료 찾기', key='find_sources_run', on_click=find_sources,
                  disabled=not ok or not topic.strip())
    if not ok:
        st.info(reason)
    elif not topic.strip():
        st.caption('주제를 먼저 입력하세요.')
    if state.get('find_error'):
        st.warning(state['find_error'])
    results = state.get('find_results', [])
    if results:
        epoch = state.get('find_epoch', '')
        st.caption('공식 기관 도메인 결과를 먼저 보이고 기본으로 체크했습니다. 체크를 바꾼 뒤 수집하세요. '
                   '검색 요약은 참고용이며 원고 근거가 아닙니다. 수집한 원문만 근거가 됩니다.')
        for index, row in enumerate(results):
            bind(st.checkbox, ('[공식] ' if row['official'] else '') + row['title'] + ' · ' + row['site'],
                 key=f'find_pick_{epoch}_{index}', value=row['official'])
            if row['summary']:
                st.caption('검색 요약(근거 아님): ' + row['summary'])
        action_button(st.button, '선택 자료 수집', key='find_collect_' + epoch, on_click=collect_found_sources)
    if state.get('find_notice'):
        st.info(state['find_notice'])


# 첫 항목이 화면 기본값이다. Mock은 시험용(고급) 접힘 칸에서만 고른다. 실제 Tavily 호출은 승인 버튼을 거친다.
SEARCH_MODE_LABELS = {"tavily": "Tavily (기본 · 1회 승인 후 실행)", "mock": "Mock (시험용 · 외부 호출 없음)",
                      "real": "실제 검색 (미연결)"}


def render_sources():
    st.header(PAGES['sources'])
    if transition_pending(st.session_state):
        st.warning(TOPIC_BLOCKED)
        return
    render_find_sources()
    owner = request_owner(st.session_state)
    topic = st.session_state.get("topic", "")
    with st.expander("시험용(고급) · Mock 검색으로 바꾸기"):
        st.caption("평소에는 바꾸지 않습니다. Mock은 외부 호출 없는 연습용 가짜 자료입니다.")
        mode = bind(st.selectbox, "검색 공급자", list(SEARCH_MODE_LABELS), format_func=SEARCH_MODE_LABELS.get,
                    key="search_mode")
        scenario = bind(st.selectbox, "Mock 검색 시나리오", SCENARIOS, key="search_scenario")
    st.caption("검색 공급자: " + SEARCH_MODE_LABELS[mode])
    if mode == "tavily":
        st.info("화면을 열거나 Tavily를 고르는 것만으로는 검색하지 않습니다. "
                "\"Tavily 검색 1회 승인\" → \"Tavily 검색 실행\"을 눌러야 1회(예상 1크레딧) 검색합니다. "
                "결과는 검색 요약이며, 원문은 별도로 수집·등록해야 근거가 됩니다.")
    if mode == 'tavily':
        execute, approval = render_tavily_approval(topic)
    else:
        execute = action_button(st.button, 'Mock 검색 실행', on_click=reset_web_preview)
    if execute and owns_response(st.session_state, owner):
        refresh_results = mode != 'tavily'
        try:
            if mode == 'tavily':
                if not approval:
                    raise BudgetError('실제 검색을 먼저 승인하세요.')
                rows = get_search_provider(mode).search(topic, scenario, approval_id=approval,
                                                       work_id=owner[0], work_version=owner[1])
                if not owns_response(st.session_state, owner):
                    return
                reset_web_preview()
                st.session_state['sources'] = []
                st.session_state['common_search_results'] = [row.to_dict() for row in rows]
                st.session_state['tavily_status'] = ('success', '검색 완료 · 다시 검색하려면 새 승인이 필요합니다.')
            else:
                rows = search_for_app(topic, scenario, mode)
                if not owns_response(st.session_state, owner):
                    return
                st.session_state['common_search_results'] = []
                st.session_state['sources'] = rows
        except (ProviderUnavailableError, TavilyError, BudgetError) as error:
            if not owns_response(st.session_state, owner):
                return
            if mode == 'tavily':
                st.session_state['tavily_status'] = ('error', str(error))
            else:
                st.session_state['common_search_results'] = []
                st.session_state['sources'] = []
                st.error(str(error))
        else:
            refresh_results = True
        if refresh_results:
            st.session_state['evaluations'] = evaluate_sources(st.session_state['sources'])
            st.session_state['verification'] = validate('', st.session_state['sources'])
            st.session_state['checked'] = None
            ensure_document_states(new_search=True)
    if mode == 'tavily':
        show_tavily_status()
    sources = st.session_state.get("sources", [])
    if mode == "mock" or sources:
        st.warning("Mock 자료 안내: 연습용 자료 — 실제 원문 아님. Mock 검색 결과는 실제 글의 근거로 쓸 수 없습니다.")
    if st.session_state.get("common_search_results"):
        st.warning("실제 검색 결과의 요약 — 원문 미확보 / 사실 검증 미완료. Mock 검증기로 전달하지 않습니다.")
    book = ensure_document_states()
    results = active_results()
    if not results and mode == "tavily" and st.session_state.get("find_results"):
        st.info("자료 찾기 결과는 이 화면 맨 위 목록에 있습니다. 체크를 확인하고 \"선택 자료 수집\"을 누르세요. "
                "여기에는 \"Tavily 검색 실행\"의 결과만 나옵니다.")
    elif not results:
        st.info("검색 자료가 없습니다. 맨 위 \"자료 찾기\"를 누르거나 Tavily 검색을 승인·실행하세요."
                if mode == "tavily" else "검색 자료가 없습니다. Mock 검색을 실행하거나 다른 시나리오를 선택하세요.")
    else:
        st.caption("검색 요약은 원문이나 사실 검증 결과가 아닙니다. 실제 HTML 원문은 아래 수집 화면에서 확인하세요.")
    for result in results:
        key = source_key(result)
        with st.container(border=True):
            st.write(result.title)
            legacy = result.metadata.get("legacy_record", {})
            source = legacy.get("source") or result.url or result.provider
            st.caption("출처: " + source)
            if result.provider == "mock":
                st.warning("연습용 자료 — 실제 원문 아님")
            summary = result.metadata.get("summary")
            st.write("검색 요약: " + (summary if isinstance(summary, str) and summary else "제공되지 않음"))
            import_url = tavily_import_url(result)
            if import_url:
                action_button(st.button, '원문 수집 URL로 선택', key='web_choose_' + book['search_run_id'] + '_' + key,
                          on_click=choose_web_import_url, args=(import_url,))
                chosen = st.session_state.get('web_chosen_notice')
                if chosen and chosen[0] == import_url:
                    st.success(chosen[1])
            # Reserve the status position before the action while showing its latest outcome.
            status = st.empty()
            availability = st.empty()
            label = "Mock 원문 수집" if result.provider == "mock" else "원문 수집 방법 보기"
            if action_button(st.button, label, key="collect_" + book["search_run_id"] + "_" + key):
                book = attempt_mock(book, result)
                st.session_state["document_states"] = book
                st.session_state["checked"] = None
            entry = book["results"][key]
            if result.provider == "mock":
                status.write("원문 수집: " + state_label(entry))
                availability.caption("원문 근거 사실 검증: 미완료 / 문서 참조: " + {
                    "unavailable": "확보되지 않음", "mock_fixture": "연습용 자료만 확보",
                    "unconfirmed_reference": "저장된 원문 참조 확인 필요",
                }[document_availability(entry)])
            else:
                # A real page is fetched and registered below, never from this card, so the card cannot show that state.
                status.write("원문 수집: 이 칸에서는 하지 않습니다. 아래 \"웹 원문 일괄 수집·등록\"을 쓰세요.")
                availability.caption("원문 근거 사실 검증: 미완료 / 수집한 원문은 이 화면 아래쪽 등록 자료 목록에 나옵니다.")
            if entry["attempts"]:
                doc = entry["attempts"][-1]["document"]
                if doc.get("error_reason"):
                    st.info("수집 안내: " + doc["error_reason"])
                st.caption(f"현재 검색 실행의 수집 기록: {len(entry['attempts'])}건")
            with st.expander("검색 결과 상세 · JSON 및 수집 기록", expanded=False):
                st.json(result.to_dict())
                if entry["attempts"]:
                    st.json(entry["attempts"])
    if results:
        with st.expander("전체 검색·출처 평가 상세", expanded=False):
            st.json(st.session_state.get("common_search_results", []))
            st.json(sources)
            st.json(st.session_state.get("evaluations", []))

    render_web_import()

    st.subheader('실제 자료 직접 등록')
    st.caption('제목·출처·원문 텍스트는 필수입니다. 입력한 자료는 그대로 보관하며 URL을 조회하지 않습니다.')
    with st.form(widget_key(st.session_state, 'manual_register'), clear_on_submit=False):
        epoch = st.session_state.get('manual_form_epoch', '')
        prefix = widget_key(st.session_state, 'manual_new_' + (epoch + '_' if epoch else ''))
        manual_fields(prefix)
        action_button(st.form_submit_button, '자료 등록', on_click=submit_manual, args=(prefix,))
    if 'manual_error' in st.session_state:
        st.error(st.session_state.pop('manual_error'))
    if 'manual_success' in st.session_state:
        st.success(st.session_state.pop('manual_success'))
    for row in st.session_state.get('manual_sources', []):
        with st.container(border=True):
            st.text(row['title'])
            st.text('출처: ' + row['publisher'])
            st.info('등록 원문 — 사실 검증 전')
            st.text('원문 URL: ' + (row['url'] or '미입력'))
            st.text('발행일: ' + (row['published_at'] or '미입력'))
            st.caption('자료 등록 시각: ' + row['registered_at'])
            with st.expander('등록 원문 보기', expanded=False):
                st.text(row['text'])
            with st.expander('등록 자료 상세 · 식별자 및 해시', expanded=False):
                st.json(row)
            with st.expander('자료 수정', expanded=False):
                name = ('manual_edit_' + st.session_state.get('manual_form_epoch', '') + row['source_id']
                        + '_' + manual_revision([row]) + '_')
                prefix = widget_key(st.session_state, name)
                with st.form(prefix + 'form'):
                    manual_fields(prefix, row)
                    action_button(st.form_submit_button, '자료 수정 반영', on_click=submit_manual,
                                          args=(prefix, row['source_id']))
            action_button(st.button, '자료 삭제', key='manual_delete_' + st.session_state.get('manual_form_epoch', '') + row['source_id'],
                      on_click=delete_manual, args=(row['source_id'],))


@guard_restore_callback
def confirm_commentary_sentences(starts):
    state = st.session_state
    if confirm_commentary(state, starts):
        state['approval'] = False
        state['approved_version'] = ''
        state['checked'] = None


def render_check_summary(review):
    state = st.session_state
    if state.get('auto_check_error'):
        st.warning(state['auto_check_error'])
    book = state.get('evidence_candidates')
    if book and book.get('method') != CURRENT_METHOD:
        book = None
    sentence_list = list(spans(state.get('draft', '')))
    commentary = {start for start, _, text in sentence_list
                  if sentence_scope(state, start, text)[0] == 'commentary'}
    summary = build_check_summary(review, title=state.get('draft_title', ''), draft=state.get('draft', ''),
                                  topic=state.get('topic', ''), sources=state.get('manual_sources', []),
                                  book=book, commentary=commentary)
    if summary is None:
        return
    with st.container(border=True):
        st.subheader('자동 점검 요약 (로컬 점검 · 사실 검증 아님)')
        columns = st.columns(4)
        columns[0].metric('문장 수', summary['sentences'])
        columns[1].metric('근거 연결됨' if book else '근거 후보 있음', summary['with_evidence'])
        columns[2].metric('근거 연결 안 됨' if book else '근거 후보 없음', summary['without_evidence'])
        columns[3].metric('수치·날짜 불일치 의심', summary['mismatches'])
        if book and summary['auto_linked']:
            st.caption(f"자동 연결 {summary['auto_linked']}문장 · 인용한 자료의 구절과 표현이 크게 겹치고 수치가 모두 있는 문장입니다. "
                       f'"{PAGES["final_simple"]}" 화면에서 원문과 나란히 볼 수 있습니다.')
        if summary['commentary']:
            st.caption(f"사람이 해설·의견 문장으로 확인한 문장 {summary['commentary']}개")
        for warning in summary['quality_warnings']:
            st.warning('품질 경고 · ' + warning)
        if not summary['quality_warnings']:
            st.caption('품질 경고 없음')
        if summary['attention']:
            st.markdown('**확인이 필요한 문장**')
            for row in summary['attention']:
                st.text(f"{row['number']}. {row['text']}  → " + ' / '.join(row['reasons']))
        else:
            st.caption('자동 점검에서 따로 표시한 문장이 없습니다. 최종 검수는 그대로 필요합니다.')
        eligible = commentary_candidates(state, sentence_list) if book else []
        if eligible:
            st.markdown('**인용·수치 없는 해설 문장**')
            for start, text in eligible:
                st.text(text if len(text) <= 120 else text[:120] + '…')
            action_button(st.button, f'위 {len(eligible)}문장을 사실 주장 없는 해설·의견으로 확인',
                          key='confirm_commentary_' + book['context_revision'],
                          on_click=confirm_commentary_sentences, args=([start for start, _ in eligible],))
            st.caption('직접 읽고 사실 주장이 없는 경우에만 누르세요. 확인한 문장은 최종 검수의 근거 연결 대상에서 빠집니다.')
        st.caption('근거 후보는 원문과 글자가 겹치는 구절일 뿐입니다. 원문 대조와 최종 검수는 사람이 합니다.')


# 'Mock (기본)'은 세션에 쓰이는 값이라 그대로 두고 화면 이름만 바꾼다. 무료 모드에서는 Gemini가 처음 값이다.
GENERATION_MODE_LABELS = {'Mock (기본)': 'Mock (연습용 예시 원고 · 외부 호출 없음)', AI_GENERATION_MODE: AI_GENERATION_MODE}


def render_draft(semantic=None):
    st.header(PAGES['draft'])
    render_check_summary(semantic[0] if semantic else None)
    pending = transition_pending(st.session_state)
    owner = request_owner(st.session_state)
    topic = st.session_state.get("topic", "")
    references = st.session_state.get("references", "")
    sources = st.session_state.get("sources", [])

    generation_mode = bind(st.selectbox, '원고 생성 방식', list(GENERATION_MODE_LABELS),
                           format_func=GENERATION_MODE_LABELS.get, key='generation_mode')
    registered = st.session_state.get('manual_sources', [])
    if pending:
        st.warning(TOPIC_BLOCKED)
    elif generation_mode == AI_GENERATION_MODE:
        registered_by_id = {row['source_id']: row for row in registered}
        names = {sid: f"{row['title']} · 출처 {row['publisher']} · 발행일 {row['published_at'] or '미입력'}"
                 for sid, row in registered_by_id.items()}
        name_counts = Counter(names.values())
        for index, (sid, label) in enumerate(names.items(), 1):
            if name_counts[label] > 1:
                names[sid] = f'{label} · 등록 자료 {index}'

        if not registered:
            st.warning(NO_SOURCES_REGISTERED)
        bind(st.multiselect, 'AI 원고 생성에 사용할 등록 자료', list(registered_by_id),
                       format_func=names.get, key='ai_generation_source_ids')
        st.caption('등록 자료에서 최대 8건을 선택하세요. 검색 요약과 Mock 검색 결과는 선택할 수 없습니다.')
        st.warning('Gemini에 주제·자료 제목·구절과 문맥을 전송합니다. HTTPS 공개 원문만 선택하세요. 1단계 "참고자료" 칸에 내용이 있으면 전송이 차단됩니다.')
        st.caption('생성 결과는 미검증 초안입니다. 민감한 정보는 전송 전에 제외하세요. 자동 재시도하지 않습니다.')
        with st.expander('생성 한도·설정 상세', expanded=False):
            st.text(chr(10).join(gemini.limit_details()))
            st.caption('무료 모드는 모델과 전송 주소가 고정됩니다.')
        render_generation_request()
    else:
        if action_button(st.button, "예시 원고 생성") and owns_response(st.session_state, owner):
            try:
                validate_generation_text(topic, references)
                if registered:
                    generated = generate_draft(topic, references, sources, manual_sources=registered)
                else:
                    st.info('등록된 사용자 원문이 없어 기존 Mock 예시를 생성합니다. 참고자료 칸의 글과 URL은 수집하거나 검증하지 않습니다.')
                    generated = generate_draft(topic, references, sources)
            except ValueError:
                st.error(NO_TOPIC if not topic.strip() else '생성 입력을 확인하세요. 주제는 필수이며 500자, 참고자료는 10,000자, 등록 자료는 8개까지 지원합니다. 자료 형식과 원문도 확인하세요.')
            else:
                if not owns_response(st.session_state, owner):
                    return
                updates = dict(draft=generated, draft_title=topic, **manual_review_reset())
                if draft_pending(st.session_state):
                    updates[REVIEW] = {**st.session_state[REVIEW], 'draft_pending': False}
                apply_session_patch(st.session_state, updates, ['ai_generation_review_needed'])

    sync_version()

    missing_dates = missing_schedule_dates(st.session_state.get('topic', ''), st.session_state.get('draft', ''),
                                           st.session_state.get('manual_sources', []))
    if missing_dates:
        displayed = ', '.join(day.isoformat() for day in missing_dates[:10])
        remaining = f' 외 {len(missing_dates) - 10}개' if len(missing_dates) > 10 else ''
        st.warning('요청 내용 확인 필요. 일정 관련 원문에 있는 날짜가 원고에 나타나지 않습니다. '
                   '원문과 대조해 필요한 날짜를 반영하고 최종 검수에서 확인하세요. ' + displayed + remaining)
    if st.session_state.get('ai_generation_review_needed') and st.session_state['draft'].strip():
        st.warning('현재 원고는 이전 자료를 바탕으로 작성됐을 수 있습니다. 새로 생성하거나 문장별 근거를 다시 확인하세요.')

    bind(st.text_input, "원고 제목", key="draft_title", disabled=pending)
    bind(st.text_area, "원고", key="draft", height=300, disabled=pending)
    st.caption("전체 원고 입력창에서 직접 수정한 내용은 문장 수정 이력에 기록되지 않습니다. 수정 이력을 남기려면 4. 검수·게시용 원고 화면의 문장별 '이 문장 고치기'를 이용하세요.")
    st.subheader('문장 수정 이력')
    history = st.session_state.get('draft_revision_history', [])
    if not history:
        st.caption('문장 수정 도구로 반영한 수정 이력이 없습니다.')
    for number, entry in enumerate(history, 1):
        with st.expander(f"수정 {number} · " + entry['changed_at'], expanded=False):
            st.text('수정 전 문장: ' + entry['before_sentence'])
            st.text('수정 후 문장: ' + entry['after_sentence'])
            st.text('당시 선택한 근거 후보: ' + (entry['selected_candidate_id'] or '없음'))
            for ref in entry['candidate_refs']:
                st.text('관련 근거 후보: ' + ref['candidate_id'] + ' / 자료: ' + ref['source_id'])
            st.caption('수정 전 전체 원고')
            st.text(entry['before_draft'])
            st.caption('수정 후 전체 원고')
            st.text(entry['after_draft'])


def render_facts(semantic):
    st.header(PAGES['facts'])
    sources = st.session_state.get("sources", [])
    st.subheader('문장별 근거 후보 확인')
    if 'revision_error' in st.session_state:
        st.error(st.session_state.pop('revision_error'))
    if 'revision_success' in st.session_state:
        st.success(st.session_state.pop('revision_success'))
    st.caption('문장마다 등록 원문의 후보를 비교하고 선택합니다. 문자열·키워드 기반이며 Mock 자료는 제외합니다.')
    action_button(st.button, '근거 후보 탐색', on_click=find_candidates)
    sentence_spans = list(spans(st.session_state.get('draft', '')))
    render_scope_panel(st.session_state, sentence_spans)
    candidates = current_candidates()
    if candidates and candidates['method'] != CURRENT_METHOD:
        st.info('이전 탐색 방식의 후보와 선택을 열람할 수 있습니다. 새 기준으로 선택하려면 근거 후보 탐색을 다시 실행하세요. 기존 선택은 초기화됩니다.')
    if candidates is None:
        st.info('현재 원고의 근거 후보를 탐색하세요. 원고·자료가 변경되면 이전 후보와 선택은 무효화됩니다.')
    elif not candidates['sentences']:
        st.info('근거를 확인할 원고 문장이 없습니다.')
    else:
        st.caption(f'근거 선택 {len(candidates["selections"])} / {len(candidates["sentences"])}개 문장')
        registered_sources = {row['source_id']: row for row in st.session_state.get('manual_sources', [])}
        source_ids = dict.fromkeys(candidate['source_id']
                                   for sentence in candidates['sentences']
                                   for field in ('candidates', 'review_candidates', 'excluded_candidates')
                                   for candidate in sentence.get(field, ())
                                   if candidate['source_id'] in registered_sources)
        source_numbers = {sid: number for number, sid in enumerate(source_ids, 1)}
        if source_numbers:
            with st.expander('비교에 사용한 등록 자료'):
                for sid, number in source_numbers.items():
                    render_source(registered_sources[sid], number)
        def priority(row):
            if sentence_scope(st.session_state, row['start'], row['text'])[0] in ('transition', 'commentary'):
                return 4
            return sentence_priority(row, candidates['selections'])[0]
        for number, sentence in sorted(enumerate(candidates['sentences'], 1), key=lambda entry: priority(entry[1])):
            with st.container(border=True):
                st.markdown(f'**{number}. {sentence_priority(sentence, candidates["selections"])[1]}**')
                st.text(sentence['text'])
                kind, reason = sentence_scope(st.session_state, sentence['start'], sentence['text'])
                if kind == 'uncertain':
                    st.caption('판단 불확실 · 위의 문장 목록에서 직접 확인하세요.')
                else:
                    render_scope_choice(st.session_state, sentence['start'], sentence['text'])

                for field, label in [('review_candidates', '동일성 확인 필요'), ('excluded_candidates', '명확한 불일치로 제외')]:
                    entries = sentence.get(field, [])
                    if entries:
                        with st.expander(label + f' ({len(entries)}건)',
                                         expanded=field == 'review_candidates' and not sentence['candidates']):
                            for item in entries:
                                st.caption(f'자료 {source_numbers[item["source_id"]]} · {label}')
                                render_pair(sentence['text'], item['excerpt'])
                                with st.expander('상세 · 후보 식별자 및 발췌 위치'):
                                    st.text('후보 식별자: ' + item['candidate_id'])
                                    st.text(f'발췌 위치 {item["start"]}:{item["end"]}')
                                st.info('사업 동일성·문맥 확인 필요: ' + item['classification']['reason']
                                        if field == 'review_candidates' else '사유: ' + item['classification']['reason'])
                            st.caption('검토용 안내이며 선택·승인·검증 근거로 자동 반영되지 않습니다.')
                if not sentence['candidates']:
                    if kind in ('transition', 'commentary'):
                        st.caption('안내·전환 또는 사람이 확인한 해설 문장이라 근거 연결은 선택 사항입니다.')
                        render_sentence_revision(sentence, candidates)
                        continue
                    st.info('근거 후보 없음')
                    if sentence.get('review_candidates'):
                        st.caption('관련 근거 후보는 없습니다. 동일성 확인 필요 목록은 별도의 검토용 자료입니다.')
                    st.info('추가 확인 필요 — 비교할 근거 후보가 없습니다.')
                    render_sentence_revision(sentence, candidates)
                    continue
                for index, candidate in enumerate(sentence['candidates'], 1):
                    st.caption(f'후보 {index} · 자료 {source_numbers[candidate["source_id"]]} · 사실 검증 전')
                    if (candidates.get('auto_links', {}).get(sentence['sentence_id']) == candidate['candidate_id']
                            and candidates['selections'].get(sentence['sentence_id']) == candidate['candidate_id']):
                        st.caption('자동 연결 · 인용한 자료의 구절과 표현이 크게 겹치고 수치가 모두 있습니다. 사실 검증은 아닙니다.')
                    render_pair(sentence['text'], candidate['excerpt'])
                    if candidates['method'] not in ('lexical_v3', *CLASSIFIED_METHODS):
                        check = candidate_gate(sentence['text'], candidate['excerpt'],
                                               st.session_state.get('draft_title', ''), candidate['title'])
                        if not check['allowed']:
                            st.warning('현재 기준 관련성 낮음 — ' + check['reason'] + ' 재탐색 시 제외됩니다.')
                    if candidate.get('policy_identity'):
                        entity = candidate['policy_identity']['identity']
                        st.caption('사업·제도: ' + ('표면 명칭 일치 (사실 검증 아님)' if entity['status'] == 'same_literal'
                                                    else '명칭 미확인 — 항목 후보이며 동일 사업으로 확정하지 않습니다.'))
                    with st.expander(f'후보 {index} 상세 · 식별자 및 일치 근거', expanded=False):
                        st.text('자료 식별자: ' + candidate['source_id'])
                        st.text('후보 식별자: ' + candidate['candidate_id'])
                        st.text(f'발췌 위치 {candidate["start"]}:{candidate["end"]}')
                        st.caption('문자열 일치' if candidate['match_kind'] == 'substring' else
                                   '일치 키워드: ' + ', '.join(candidate['matched_terms']) if candidate['matched_terms'] else
                                   '항목·표면 키워드 기반 후보')
                        if candidate.get('relevance'):
                            rank = candidate['relevance']
                            st.caption('원고 항목: ' + ', '.join(LABELS[k] for k in rank['claim_items']) +
                                       ' / 근거 항목: ' + ', '.join(LABELS[k] for k in rank['source_items']))
                    review = assess_numbers(sentence['text'], candidate['excerpt'])
                    if review['status'] == 'suspected_mismatch':
                        st.warning(review['label'] + ' — ' + review['reason'])
                    else:
                        st.info(review['label'] + ' — ' + review['reason'])
                    names = {'amount': '금액(원)', 'year': '연도', 'age': '연령(세)',
                             'date': '기간·날짜', 'duration': '기간 길이',
                             'percent': '백분율(%)', 'people': '인원(명)', 'households': '가구 수'}
                    for difference in review['differences']:
                        st.text(names[difference['kind']] + ': 원고 ' + ', '.join(difference['claim']) +
                                ' / 근거 ' + ', '.join(difference['source']))
                options = [''] + [c['candidate_id'] for c in sentence['candidates']]
                labels = {'': '선택 안 함'}
                labels.update({c['candidate_id']: f"후보 {i}: " + c['title']
                               for i, c in enumerate(sentence['candidates'], 1)})
                choice_name = 'candidate_choice_' + st.session_state.get('candidate_widget_epoch', '') + '_' + sentence['sentence_id']
                choice_key = widget_key(st.session_state, choice_name)
                selected = candidates['selections'].get(sentence['sentence_id'], '')
                st.selectbox('근거 후보 선택 (사실 검증 아님)', options,
                             index=options.index(selected), format_func=labels.get, key=choice_key,
                             disabled=candidates['method'] != CURRENT_METHOD,
                             on_change=guarded(st.session_state, st.session_state.get(VISIT), choose_candidate,
                                               (choice_key, sentence['sentence_id'], candidates['context_revision'])))
                render_sentence_revision(sentence, candidates)
        st.caption('선택은 검토용 연결이며 사실 검증이 아닙니다.')
    st.subheader("Mock 규칙 재검증 — 실제 원문 검증 아님")
    if action_button(st.button, "원고 재검증"):
        st.session_state["verification"] = validate(st.session_state["draft"], sources)
        st.session_state["checked"] = snapshot()
        st.session_state["manual_checked_revision"] = manual_revision(st.session_state.get("manual_sources", []))
    st.caption("위 재검증은 기존 Mock 주장 규칙만 확인합니다. 실제 원문 근거 검증 완료로 전환하지 않습니다.")
    pending = revalidation_pending()
    if pending:
        st.warning("재검증 필요: 현재 입력 또는 자료가 마지막 검증 상태와 다릅니다. "
                   "현재 원고와 근거를 다시 확인한 뒤 재검증하세요. 아래 결과는 이전 검증 기록일 수 있습니다.")
    else:
        st.info("현재 내용의 규칙 검증 실행 완료. 개별 검증 상태를 확인하세요.")
    for result in st.session_state.get("verification", []):
        label = "(보완필요) " if pending or result['status'] != 'verified' else ""
        if result['claim'].lstrip().startswith('(보완필요)'):
            label = ""
        st.write(label + result['claim'])
        st.caption("연습 규칙 결과: " + {"verified": "규칙 일치", "review_needed": "보완 필요", "insufficient": "근거 부족"}.get(result["status"], "확인 필요"))
        st.write(result["reason"])
        with st.expander("개발자용 검증 상세 JSON", expanded=False):
            st.json(result)
    bind(st.checkbox, "사용자 승인 (사실 검증과 별도)", key="approval",
         on_change=approve_version, args=(scope_binding(st.session_state),))
    refresh_work_readiness()
    readiness = evidence_status(ensure_document_states(),
        st.session_state.get("approval", False) and st.session_state.get("approved_version") == draft_version())
    st.write("사용자 승인 (현재 원고 버전): " + ("승인됨" if readiness["user_approval_current"] else "미승인"))
    st.info('이 화면의 재검증과 사용자 승인은 게시 조건이 아닙니다. '
            f'게시용 원고와 Blogger 비공개 초안은 "{PAGES["final_simple"]}"에서 최종 검수를 마쳐야 만들 수 있습니다.')

    render_semantic_review(st.session_state, data_dir.parent, prepared_view=semantic)
    render_records(st.session_state)


def work_stamp():
    """작업 파일에 저장되는 내용이 바뀌었는지 비교하는 해시."""
    state = st.session_state
    book = current_candidates() or {}
    values = [draft_version(), state.get('active_work_id'), state.get('document_states'),
              state.get('approval', False), state.get('checked'), state.get('verification'),
              state.get('draft_revision_history') or [], state.get(REVIEW), state.get(AI_REVIEW_RECORDS) or [], state.get(SCOPE_HISTORY) or [],
              [state.get(key) or [] for key in ('sources', 'common_search_results', 'evaluations')],
              state.get('manual_checked_revision', ''),
              [book.get(key) for key in ('context_revision', 'method', 'selections', 'auto_links')],
              review_record.capture(state)]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def auto_select_generation_sources():
    """Gemini free run only: preselect newly registered rows that already satisfy the send conditions.

    Each row is offered once, so a row the user deselects stays deselected. Nothing is sent."""
    state = st.session_state
    if (not gemini_free_enabled() or state.get('generation_mode') != AI_GENERATION_MODE
            or transition_pending(state)):
        return
    offered = list(state.get('ai_generation_auto_offered', []))
    fresh = [row for row in state.get('manual_sources', []) if row['source_id'] not in offered]
    if not fresh:
        return
    state['ai_generation_auto_offered'] = offered + [row['source_id'] for row in fresh]
    if selected_generation_sources():
        return
    state['ai_generation_source_ids'] = gemini.default_generation_sources(fresh, root=data_dir.parent)


def auto_prepare_generation_request(selection_revision):
    """Gemini free run only: prepare (locally) the preview once per selection. Consent and the single
    send click stay manual; there is no automatic retry or send."""
    state = st.session_state
    if (not gemini_free_enabled() or transition_pending(state) or not selected_generation_sources()
            or state.get('ai_generation_prepared') is not None
            or state.get('ai_generation_attempt', {}).get('phase') in ('running', 'uncertain')
            or state.get('ai_generation_auto_prepared') == selection_revision):
        return
    state['ai_generation_auto_prepared'] = selection_revision
    prepare_generation_request()


def refresh_generation():
    state = st.session_state
    attempt = state.get('ai_generation_attempt', {})
    if attempt.get('phase') == 'running':
        state['ai_generation_attempt'] = dict(attempt, phase='uncertain')
    auto_select_generation_sources()
    current_ids = [row['source_id'] for row in selected_generation_sources()]
    if current_ids != state.get('ai_generation_source_ids', []):
        state['ai_generation_source_ids'] = current_ids
    if state.get('generation_mode') != AI_GENERATION_MODE:
        clear_generation_request()
        return
    selection_revision = manual_revision(selected_generation_sources())
    # Right after a load, a restore or a topic change nothing was selected before: the app's own default
    # selection is the baseline, not a change, so it must not discard the evidence links and the review.
    if selection_revision != state.get('ai_generation_selection_revision', selection_revision):
        invalidate_generation_selection()
    state['ai_generation_selection_revision'] = selection_revision
    prepared = state.get('ai_generation_prepared')
    if prepared is not None:
        try:
            _, binding = current_generation_request()
            if binding != prepared[1]:
                raise GenerationRequestError(GENERATION_CHANGED)
        except ValueError:
            clear_generation_request()
            state['ai_generation_error'] = GENERATION_CHANGED
    auto_prepare_generation_request(selection_revision)


def refresh_work_readiness():
    state = st.session_state
    sync_version()
    document = ensure_document_states()
    readiness = evidence_status(document, state.get('approval', False)
                                and state.get('approved_version') == draft_version())
    for key in ('evidence_revision', 'evidence_review_required', 'evidence_verification_status', 'publication_ready'):
        state[key] = readiness[key]


def refresh_workspace():
    refresh_generation()
    state = st.session_state
    synchronize_scope(state)
    refresh_work_readiness()
    root = data_dir.parent
    semantic = refresh_semantic(state, root)
    final = refresh_final(state, semantic[0], semantic[2])
    refresh_blogger(state, final)
    return semantic, final


def work_saved():
    """현재 화면의 작업이 묶인 파일에 그대로 저장되어 있는지."""
    state = st.session_state
    return bool(state.get('editing_work') and state.get('workspace_saved_stamp') == work_stamp())


def render_review_save():
    """검수 기록은 작업 파일에 남는다. 자동 저장이 못 했을 때 1단계로 돌아가지 않고 여기서 같은 저장 함수를 쓴다."""
    state = st.session_state
    if review_record.withheld(state):
        st.warning(REVIEW_WITHHELD)
        return
    if review_record.capture(state) is None:
        return
    editing = state.get('editing_work')
    if work_saved():
        st.caption('이 검수는 작업 파일에 저장되어 있습니다 · ' + editing[0])
        return
    notice = st.empty()
    notice.info('지금까지의 검수가 아직 파일에 저장되지 않았습니다. 저장해 두면 앱을 껐다 켜도 같은 내용으로 불러와 이어서 볼 수 있습니다.')
    if action_button(st.button, '검수까지 저장', key='review_save',
                     help='불러온 작업이면 같은 파일에, 새 작업이면 새 파일에 저장합니다.'):
        notice.empty()
        if editing:
            save_loaded_work(editing[0])
        else:
            save_new_work()


def make_card_image(final):
    state = st.session_state
    try:
        day = publication.today()
        state['card_image'] = dict(version=draft_version(), final=final[0].revision, day=day.isoformat(),
                                   png=card_image.build(state.get('draft_title', ''), day))
        state.pop('card_image_error', None)
    except card_image.CardImageError as error:
        state.pop('card_image', None)
        state['card_image_error'] = str(error)


def render_card_image(final):
    """제목 카드 PNG 미리보기·내려받기. 이 PC에서만 만들고 data 폴더·외부로 보내지 않는다."""
    state = st.session_state
    st.subheader('대표 이미지 만들기')
    approved = bool(final) and final[4] == 'approved'
    st.caption('원고 제목·블로그 이름·작성 기준일만 넣은 카드 이미지입니다. 외부로 보내지 않습니다.' if approved
               else '최종 검수가 완료된 원고에서만 만들 수 있습니다.')
    action_button(st.button, '대표 이미지 만들기', key='card_image_make', disabled=not approved,
                  on_click=make_card_image, args=(final,))
    if not approved:
        return
    if state.get('card_image_error'):
        st.error(state['card_image_error'])
    saved = state.get('card_image')
    if not saved:
        return
    if saved['version'] != draft_version() or saved['final'] != final[0].revision:
        st.caption('원고가 바뀌어 이전 대표 이미지를 숨겼습니다. 다시 만드세요.')
        return
    st.image(saved['png'])
    action_button(st.download_button, '이미지 내려받기', key='card_image_download', data=saved['png'],
                  file_name=f"title-card-{saved['day']}.png", mime='image/png')
    st.caption('Blogger 글쓰기 화면에서 이미지 삽입 → 컴퓨터에서 업로드로 본문 맨 위에 넣으세요.')


def make_publication_copy(final):
    state = st.session_state
    try:
        state['publication_copy'] = dict(
            version=draft_version(), final=final[0].revision,
            result=publication.build(state.get('draft_title', ''), state.get('draft', ''),
                                     state.get('manual_sources', []), publication.today()))
        state.pop('publication_error', None)
    except ValueError as error:
        state.pop('publication_copy', None)
        state['publication_error'] = str(error)


def render_publication_copy(final):
    """게시용 사본(번호 인용 + 출처 목록). 원본 원고·근거 기록은 바꾸지 않고 외부 전송도 없다."""
    state = st.session_state
    st.subheader('게시용 원고 만들기')
    approved = bool(final) and final[4] == 'approved'
    if not approved:
        st.caption('최종 검수가 완료된 원고에서만 만들 수 있습니다.')
    action_button(st.button, '게시용 원고 만들기', key='publication_make', disabled=not approved,
                  on_click=make_publication_copy, args=(final,))
    if state.get('publication_error'):
        st.error(state['publication_error'])
    saved = state.get('publication_copy')
    if not approved or not saved or saved['version'] != draft_version() or saved['final'] != final[0].revision:
        if saved:
            st.caption('원고가 바뀌어 이전 게시용 사본을 숨겼습니다. 다시 만드세요.')
        return
    result = saved['result']
    if not result.sources:
        st.warning('원고에 [자료 ID: …] 인용이 없어 출처 목록이 비어 있습니다.')
    st.caption('작성 기준일 ' + result.base_date + ' · 원본 원고와 근거 기록은 바뀌지 않았습니다. 코드 상자 오른쪽 위 복사 버튼을 누르세요.')
    st.text('제목 · ' + result.title)
    st.caption('일반 텍스트')
    st.code(result.text, language=None)
    st.caption('Blogger 붙여넣기용 HTML (작성 화면의 HTML 보기에서 붙여넣기)')
    st.code(result.html, language='html')


def render_dashboard(overview, semantic, final, blogger, blogger_next):
    state = st.session_state
    source_count = len(state.get('manual_sources', []))
    has_draft = bool(state.get('draft', '').strip())
    checked = (state.get('evidence_candidates') or {}).get('selections', {})
    facts = 'AI 비교 결과 있음 · 사람 확인 필요' if semantic[2] else (
        '4A 로컬 검토 있음' if semantic[0] else f'선택 근거 {len(checked)}건' if checked else '미검토')
    final_status = {'approved': '검수 완료', 'hold': '보류', 'rejected': '반려'}.get(final[4]) if final else '확인 불가'
    editing = state.get('editing_work')
    saved = work_saved()
    with overview.container(key='card_overview'):
        st.subheader('현재 작업 현황')
        st.text('작업명: ' + (state.get('draft_title') or state.get('topic') or '새 작업'))
        st.caption('저장 상태 · ' + ('저장됨' if saved else '저장할 변경 있음' if editing else '저장 전'))
        st.write(f'**등록 자료** {source_count}건 · **원고** ' + ('작성됨' if has_draft else '미작성'))
        st.write(f'**사실 검토** {facts}')
        st.write(f'**최종 사람 검수** {final_status} · **Blogger 비공개 초안** {blogger}')
        if blogger == '결과 불확정':
            page, message = 'blogger', blogger_next
        elif not has_draft and not state.get('topic', '').strip():
            page, message = 'home', '1단계에서 블로그 주제를 입력하세요.'
        elif not has_draft:
            page, message = ('draft', '원고를 작성하세요.') if source_count else (
                'sources', '2단계에서 참고할 원문을 등록하세요.')
        elif not source_count:
            page, message = 'sources', '원고와 대조할 원문을 등록하세요.'
        elif final_status == '반려':
            page, message = 'final', '확인된 오류와 수정할 문장을 검토하세요.'
        elif not checked:
            page, message = 'facts', '사실 검토에서 원고와 등록 원문을 대조하세요.'
        elif final_status == '보류':
            page, message = 'final_simple', '4단계 검수 화면에서 남은 확인을 마치세요.'
        else:
            page, message = 'blogger', blogger_next
        st.caption('다음 권장 행동 · ' + message)
        if page != 'home' and PAGE in state:
            action_button(st.button, PAGES[page] + ' 화면 열기', key='workspace_next', on_click=go_to, args=(state, page))


def render_settings():
    st.header(PAGES['settings'])
    st.caption('연결과 실행은 각 작업 화면에서 직접 선택합니다.')
    st.text('Tavily 실제 검색 · ' + ('활성 환경' if os.environ.get('TAVILY_ENABLE_NETWORK') == '1' else '비활성 환경'))
    st.caption('무료 운영 · 유료 AI 연결 없음 · Gemini 결제 상태와 무료 한도는 운영자가 직접 확인합니다.')
    try:
        st.caption(gemini.quota_status())
    except gemini.GeminiError as failure:
        st.caption(str(failure))
    st.caption('Google OAuth 연결과 전송은 Blogger 화면에서 관리합니다.')


# Appearance only (wide screen, tab title). Colors live in .streamlit/config.toml.
st.set_page_config(page_title='AI 블로그 자동화', page_icon='📝', layout='wide')
ui_style.block_translation(st)

# Must precede widgets, version syncing, manual-save controls and readiness checks.
if not recover_interrupted_patch(st.session_state):
    st.error('미완료 복구의 원복을 확인할 수 없어 편집·저장·게시 판정을 차단했습니다. '
             '원본 파일과 복구본을 그대로 두고 새 세션에서 마지막으로 확인한 저장본을 여세요. '
             '마지막 저장 이후 입력의 복구 여부는 확인할 수 없습니다.')
    st.stop()


state = st.session_state
state.setdefault('draft', '')
if gemini_free_enabled():
    state.setdefault('generation_mode', AI_GENERATION_MODE)
state.setdefault('topic_committed', state.get('topic', ''))
state.setdefault('topic_epoch', str(uuid.uuid4()))
semantic, final = refresh_workspace()
# First thing in every run: whatever the last click changed is in the file before the screen is drawn.
autosave_owner = state.get('active_work_id')
autosave_work()
if state.get('active_work_id') != autosave_owner:
    semantic, final = refresh_workspace()
if autosave_slot().select_file:  # before the file list is drawn
    state['selected_file'], autosave_slot().select_file = autosave_slot().select_file, ''
ui_style.apply(st)
visible = navigation()
ui_style.banner(st)
# Filled at the end of the run so the bar shows what this run just saved or registered.
progress_bar = st.container()
for help_page, _, _ in guide_ui.STEPS:
    if visible(help_page):
        guide_ui.step_help(st, help_page)
if visible('guide'):
    guide_ui.render(st, lambda page: action_button(
        st.button, PAGES[page] + ' 화면으로', key='guide_open_' + page, on_click=go_to, args=(state, page)))
    next_step_button(state, 'guide')
if visible('home'):
    render_resume()
overview = st.container() if visible('home') else None
if visible('home'):
    render_recovery_candidates()
    home_stamp = work_stamp()
    with ui_style.card(st, 'home'):
        render_home_controls()
    clear_stale_tavily_approval(state)
    if home_stamp != work_stamp():
        semantic, final = refresh_workspace()
    next_step_button(state, 'home')
if visible('sources'):
    source_stamp = work_stamp()
    with ui_style.card(st, 'sources'):
        render_sources()
    if source_stamp != work_stamp():
        semantic, final = refresh_workspace()
    next_step_button(state, 'sources')
if visible('draft'):
    draft_stamp = work_stamp()
    with ui_style.card(st, 'draft'):
        render_draft(semantic)
    if draft_stamp != work_stamp():
        semantic, final = refresh_workspace()
    next_step_button(state, 'draft')
review_block = TOPIC_BLOCKED if transition_pending(state) else DRAFT_BLOCKED if draft_pending(state) else ''
if review_block and any(visible(page) for page in ('facts', 'final_simple', 'final', 'blogger')):
    st.warning(review_block)
if visible('facts') and not review_block:
    render_facts(semantic)
if visible('final_simple') and not review_block:
    from simple_review import render as render_simple_review
    with ui_style.card(st, 'final_simple'):
        render_simple_review(state, final, semantic[0], semantic[2], root=data_dir.parent,
                             edit=apply_inline_edit, relink=relink_from_simple)
if visible('final') and not review_block:
    render_final_review(state, semantic[0], semantic[2], prepared_view=final, root=data_dir.parent)
if (visible('final_simple') or visible('final')) and not review_block:
    review_stamp = work_stamp()
    render_review_save()
    if review_stamp != work_stamp():
        semantic, final = refresh_workspace()
    render_publication_copy(final)
    render_card_image(final)
if visible('blogger') and not review_block:
    blogger_status, blogger_next = render_blogger(state, data_dir.parent)
elif overview is not None:
    blogger_status, blogger_next = summarize_blogger(state)
if visible('settings'):
    render_settings()
# Buttons handled while drawing (sample draft, re-validation) change the work after the first save.
autosave_owner = state.get('active_work_id')
autosave_work()
if state.get('active_work_id') != autosave_owner:
    semantic, final = refresh_workspace()
if overview is not None:
    render_dashboard(overview, semantic, final, blogger_status, blogger_next)

# Run after all edit/review/manual-save mutations for a consistent work bundle.
# Unexpected setup failures also latch off retries without interrupting editing.
if not st.session_state.get('recovery_setup_failed', False):
    try:
        autosave_new_work()
    except Exception:
        st.session_state['recovery_setup_failed'] = True
with progress_bar:
    step_bar.render(st, state, state.get(PAGE), final[4] if final else None)
render_autosave(progress_bar)
if visible('home'):
    if st.session_state.get('recovery_setup_failed', False):
        st.warning('복구본 초기화 오류로 복구본 저장을 중지했습니다. 저장 버튼은 계속 사용할 수 있습니다.')
    else:
        render_autosave_status()
