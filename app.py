from semantic_session import render as render_semantic_review, render_records, reset as reset_semantic_review, restore_keys as semantic_restore_keys
from blogger_ui import render as render_blogger, reset_work as reset_blogger_work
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

from storage import AI_REVIEW_RECORDS, atomic_write, digest, read_work_json
from source_provenance import save_provenance
from fetch_policy import FetchPolicyError, validate_url
from web_import import collect_preview, confirmed_source, WebImportError
from writer import generate_draft, validate_generation_text
from openai_writer import generate_openai_draft, OpenAIWriterError
from research import search_for_app, get_search_provider, ProviderUnavailableError, SCENARIOS
from tavily_provider import TavilyError
from search_budget import BudgetError
from validator import evaluate_sources, validate, needs_revalidation
from manual_sources import make_source, revision as manual_revision
from evidence_candidates import (build_candidates, context_revision, select_candidate)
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
    'ai_generation_source_ids', 'ai_generation_consent', 'ai_generation_selection_revision',
    'ai_generation_consent_revision', 'ai_generation_review_needed',
)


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
                approval=st.session_state.get("approval", False) and st.session_state.get("approved_version") == draft_version(),
                draft_version=draft_version(), approved_version=st.session_state.get("approved_version", ""),
                draft_title=st.session_state.get("draft_title", ""),
                draft_body=st.session_state.get("draft", ""),
                improvements=[r for r in st.session_state.get("verification", []) if r['status'] != 'verified'],
                **({AI_REVIEW_RECORDS: st.session_state[AI_REVIEW_RECORDS]} if AI_REVIEW_RECORDS in st.session_state else {}))


def read_work(file_path):
    data = read_work_json(file_path)
    if "document_states" in data.get("v0.2", {}):
        validate_book(data["v0.2"]["document_states"],
                      search_results(data["v0.2"].get("sources", []), data["v0.2"].get("common_search_results", [])),
                      data.get("work_id", "legacy:" + file_path.name))
    return data


def replace_json(file_path, data):
    atomic_write(file_path, data)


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
def approve_version():
    st.session_state["approved_version"] = draft_version() if st.session_state["approval"] else ""


def bind_work(path, data):
    # Keep the session tuple layout; topic/references are editable snapshots, not identity.
    st.session_state["editing_work"] = (path.name, data.get("work_id", "legacy:" + path.name),
                                        data["블로그 주제"], data["참고자료"], digest(path))


@guard_restore_callback
def load_selected_file():
    filename = st.session_state.get("selected_file")
    if not filename:
        return

    try:
        data = read_work(data_dir / filename)
        bind_work(data_dir / filename, data)
    except (OSError, ValueError) as error:
        st.session_state["load_error"] = f"파일을 불러올 수 없습니다: {error}"
        return

    st.session_state["topic"] = data["블로그 주제"]
    st.session_state["references"] = data["참고자료"]
    st.session_state["draft"] = data.get("원고", "")
    meta = data.get("v0.2", {})
    st.session_state.pop(AI_REVIEW_RECORDS, None)
    if AI_REVIEW_RECORDS in meta:
        st.session_state[AI_REVIEW_RECORDS] = meta[AI_REVIEW_RECORDS]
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
    st.session_state["document_states"] = meta.get("document_states") or new_book(active_results(), st.session_state["active_work_id"])
    st.session_state["observed_version"] = draft_version()
    approved = meta.get("approved_version", "")
    valid = meta.get("draft_version") == draft_version() and approved == draft_version()
    st.session_state["approval"] = bool(meta.get("approval", False) and valid)
    st.session_state["approved_version"] = approved if valid else ""
    st.session_state['web_preview'] = None
    st.session_state['web_confirmed_fingerprint'] = None
    st.session_state['web_confirm'] = False
    st.session_state['web_notice'] = ''
    for key in AI_GENERATION_SESSION_KEYS:
        st.session_state.pop(key, None)
    reset_semantic_review(st.session_state)
    reset_blogger_work(st.session_state)
    st.session_state["recovery_loaded_manual"] = True
    st.session_state["load_success"] = f"불러왔습니다: {filename}"


def invalidate_manual_review():
    st.session_state["approval"] = False
    st.session_state["approved_version"] = ""
    st.session_state["checked"] = None
    st.session_state["manual_checked_revision"] = ""
    st.session_state["verification"] = []
    st.session_state['evidence_candidates'] = None
    st.session_state['candidate_widget_epoch'] = str(uuid.uuid4())


def invalidate_generation_selection():
    invalidate_manual_review()
    reset_semantic_review(st.session_state)
    reset_blogger_work(st.session_state)
    st.session_state['ai_generation_consent'] = False
    st.session_state.pop('ai_generation_consent_revision', None)
    if st.session_state.get('draft', '').strip():
        st.session_state['ai_generation_review_needed'] = True


@guard_restore_callback
def record_generation_consent(displayed_revision):
    if st.session_state.get('ai_generation_consent') and displayed_revision:
        st.session_state['ai_generation_consent_revision'] = displayed_revision
    else:
        st.session_state.pop('ai_generation_consent_revision', None)


def selected_generation_sources():
    registered = {row['source_id']: row for row in st.session_state.get('manual_sources', [])}
    return [registered[source_id] for source_id in st.session_state.get('ai_generation_source_ids', [])
            if source_id in registered]


@guard_restore_callback
def find_candidates():
    st.session_state['evidence_candidates'] = build_candidates(
        st.session_state.get('draft', ''), st.session_state.get('manual_sources', []),
        st.session_state.get('draft_title', ''), method='lexical_v5')
    st.session_state['candidate_widget_epoch'] = str(uuid.uuid4())
    st.session_state['approval'] = False
    st.session_state['approved_version'] = ''
    st.session_state['checked'] = None


@guard_restore_callback
def choose_candidate(widget_key, sentence_id, context):
    book = current_candidates()
    if book is None or book['context_revision'] != context:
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
    st.session_state['revision_success'] = '문장을 수정하고 이전 원고를 이력에 보존했습니다. 근거 후보 재탐색·재검증 후 작업을 저장하세요.'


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
        st.caption('선택한 근거 식별자: ' + selected_id)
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
    prefix = 'sentence_revision_' + st.session_state.get('candidate_widget_epoch', '') + '_' + sentence['sentence_id']
    with st.form(prefix + '_form'):
        st.text_area('직접 수정할 문장', value=sentence['text'], key=prefix)
        st.form_submit_button('문장 수정 반영', on_click=apply_sentence_edit,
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
    st.session_state['manual_success'] = "자료를 반영했습니다. 작업 저장 버튼으로 파일에 저장하세요."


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


@guard_restore_callback
def choose_web_import_url(url):
    reset_web_preview()
    st.session_state['web_url'] = url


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
    st.session_state.pop('web_notice', None)
    try:
        if st.session_state.get('web_confirmed_fingerprint') != web_fingerprint():
            raise WebImportError('자료가 변경되었습니다. 현재 내용을 다시 확인하세요.')
        row = confirmed_source(st.session_state.get('web_preview'), st.session_state.get('web_url'),
            st.session_state.get('web_title',''), st.session_state.get('web_publisher',''),
            st.session_state.get('web_text',''), st.session_state.get('web_confirm',False))
        rows = st.session_state.get('manual_sources', [])
        if any(old['source_id'] == row['source_id'] for old in rows):
            raise WebImportError('이미 등록한 수집 결과입니다. 기존 자료 수정 기능을 이용하세요.')
        updates = dict(manual_sources=rows+[row], approval=False, approved_version='', checked=None,
                       manual_checked_revision='', verification=[], evidence_candidates=None,
                       candidate_widget_epoch=str(uuid.uuid4()), web_confirm=False,
                       web_confirmed_fingerprint=None, web_notice='확인한 본문을 미검증 사용자 자료로 등록했습니다.')
        save_provenance(data_dir.parent, st.session_state['web_preview'], row)
        apply_session_patch(st.session_state, updates, ['web_error'])
    except Exception:
        st.session_state['web_error'] = '등록하지 못했습니다. 현재 URL·본문·출처·확인을 점검하세요. 작업은 안전하게 유지되거나 미완료 복구 차단됩니다.'


def render_web_import():
    st.subheader('웹 HTML 원문 가져오기')
    st.caption('명시적으로 활성화하고 수집 버튼을 누를 때만 해당 URL에 요청합니다. 원문 파일은 로컬에 보관되며 사실 검증이나 AI 전송은 수행하지 않습니다.')
    enabled = st.checkbox('실제 웹 원문 수집 활성화', key='web_enabled')
    url = st.text_input('수집할 원문 URL', key='web_url', on_change=reset_web_preview)
    if st.button('HTML 원문 수집', key='web_fetch'):
        st.session_state['web_preview'] = None
        clear_web_confirmation()
        st.session_state.pop('web_notice', None)
        st.session_state.pop('web_error', None)
        try:
            preview = collect_preview(url, data_dir.parent, enabled=enabled)
        except WebImportError as error:
            st.session_state['web_error'] = str(error)
        else:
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
    st.caption('원본 바이트 SHA-256: ' + preview.raw_sha256)
    st.caption('추출 본문 SHA-256: ' + preview.text_sha256)
    st.text_input('수집 자료 제목 (없으면 직접 입력)', key='web_title', on_change=clear_web_confirmation)
    st.text_input('수집 자료 출처 (직접 확인)', key='web_publisher', on_change=clear_web_confirmation)
    st.text_area('추출 본문 미리보기·수정', key='web_text', on_change=clear_web_confirmation)
    st.caption('제목·출처·본문을 수정하면 확인이 취소됩니다. 등록 후 해시는 수정된 텍스트 기준입니다. 원문 속 명령문도 신뢰하지 마세요.')
    st.checkbox('현재 URL과 본문을 확인했으며 미검증 자료로 등록합니다.', key='web_confirm', on_change=confirm_web_preview)
    st.button('확인한 웹 본문 등록', key='web_register', on_click=register_web_preview)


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
                         'web_error', 'web_notice') or key in AI_GENERATION_SESSION_KEYS or
              key.startswith(('manual_new_', 'manual_edit_', 'sentence_revision_', 'candidate_choice_'))]
    updates = dict(prepared, recovery_contexts=contexts, recovery_loaded_manual=False,
        recovery_restored_work_id=new_id, recovery_setup_failed=False,
        candidate_widget_epoch=new_id, manual_form_epoch=new_id, recovery_candidate_choice='restored')
    # Revoke outside the journal: failed/interrupted rollback must not revive consent.
    # Keep OAuth handle and the same draft client's duplicate-attempt guards.
    reset_blogger_work(st.session_state)
    for key in semantic_restore_keys(st.session_state):
        st.session_state.pop(key, None)
    try:
        apply_session_patch(st.session_state, updates, remove)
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
    st.button('복구 후보 다시 확인', key='recovery_refresh', on_click=refresh_recovery_candidates)
    discovery = st.session_state['recovery_discovery']
    if discovery is None:
        reason = {'entries': '전체 디렉터리 항목 한도 초과', 'candidates': 'UUID JSON 후보 처리 한도 초과',
                  'bytes': '누적 읽기 용량 한도 초과'}.get(st.session_state.get('recovery_discovery_reason'), '탐색 또는 검증 오류')
        st.warning('복구 후보 확인 실패: ' + reason + '. 자동 저장을 차단했습니다. 수동 저장은 사용할 수 있습니다.')
        return
    st.session_state['recovery_discovery_clear'] = not (discovery.candidates or discovery.rejected)
    if discovery.rejected:
        st.warning(f'검증할 수 없는 복구 파일 {discovery.rejected}개를 제외했습니다. 자동 저장은 차단됩니다.')
    if not discovery.candidates:
        return
    with st.expander('복구 후보 확인', expanded=True):
        summaries = {c.work_id: c for c in discovery.candidates}
        selected = st.selectbox('복구 후보 선택', list(summaries), key='recovery_candidate_selection',
            format_func=lambda key: summaries[key].title + ' | ' + summaries[key].saved_at + ' | ' + key)
        st.button('선택한 후보를 새 미저장 작업으로 복구', key='recovery_apply',
                  on_click=restore_selected_candidate)
        if 'recovery_apply_error' in st.session_state:
            st.warning(st.session_state['recovery_apply_error'])
        if st.button('새 작업으로 계속', key='recovery_continue_new'):
            st.session_state['recovery_candidate_choice'] = 'new'
        else:
            st.session_state.setdefault('recovery_candidate_choice', 'inspect')
        st.caption('후보 선택만으로는 적용되지 않습니다. 복구 버튼은 승인·검증을 초기화한 새 작업을 만듭니다. 원본은 유지됩니다.')
        if st.session_state['recovery_candidate_choice'] == 'restored':
            st.info('새 미저장 작업으로 복구했습니다. 기존 수동 파일과 원본 복구본은 변경하지 않았습니다.')
        elif st.session_state['recovery_candidate_choice'] == 'new':
            st.info('새 작업 편집과 수동 저장을 계속할 수 있습니다. 기존 후보가 있어 자동 저장은 차단됩니다.')
        else:
            st.info('현재 작업의 UUID·저장 해시가 일치하는 자기 복구본입니다. 자동 저장을 계속합니다.'
                    if owns_only_candidate(st.session_state.get('recovery_contexts', Contexts()),
                                           st.session_state.get('active_work_id', ''), discovery)
                    else '복구 후보를 확인 중입니다. 자동 저장은 차단됩니다.')


def autosave_new_work():
    """End-of-rerun autosave for session-created work only.

    Recovery identities/tokens never authorize or alter manual-save bindings.
    Manual loads stay excluded, even after editing; explicit restore creates a new work.
    """
    if not recovery_autosave_allowed():
        return
    if st.session_state.get('recovery_loaded_manual', False):
        return
    has_content = any(st.session_state.get(k, '').strip()
                      for k in ('topic', 'references', 'draft_title', 'draft'))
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
        work = build_recovery_work(
            topic=st.session_state.get('topic', ''), references=st.session_state.get('references', ''),
            draft_title=st.session_state.get('draft_title', ''), draft=st.session_state.get('draft', ''),
            recovery_work_id=context.recovery_work_id, created_at=context.created_at,
            metadata=metadata(work_id=context.recovery_work_id), max_bytes=store.max_bytes)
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


@guard_restore_callback
def confirm_cleanup_warning(work_id):
    st.session_state['recovery_contexts'] = acknowledge_cleanup_warning(
        st.session_state.get('recovery_contexts', Contexts()), work_id)


def render_autosave_status():
    if restore_incomplete(st.session_state):
        return
    contexts = st.session_state.get('recovery_contexts', Contexts())
    context = contexts.active
    if not recovery_autosave_allowed():
        pass  # Discovery UI explains the block; notifications remain independent.
    elif st.session_state.get('recovery_loaded_manual', False):
        st.caption('자동 저장 제외: 불러온 기존 작업은 수동으로 저장하세요.')
    elif context and context.phase == 'candidate':
        st.warning('기존 복구 스냅샷이 있어 자동 저장을 차단했습니다. 기존 복구본은 유지됩니다.')
    elif context and context.phase == 'paused':
        messages = {
            'conflict': '복구본 변경 또는 잠금 충돌', 'limit': '복구본 크기 제한 초과',
            'save_uncertain': '저장 결과 확인 불가 — 이전 해시로 재시도하지 않습니다.',
        }
        st.warning('자동 저장 중지: ' + messages.get(context.last_error, '복구본 확인 또는 저장 오류')
                   + ' 수동 저장은 계속 사용할 수 있습니다.')
    elif context and can_save(contexts):
        st.caption('신규 작업 복구용 자동 저장 완료 — 수동 저장과 별도로 관리됩니다.')
    if (context and context.cleanup_warning_pending and
            not st.session_state.get('recovery_loaded_manual', False) and
            context.source_key == 'new:' + st.session_state.get('active_work_id', '')):
        st.warning('성공으로 확인된 저장에서 발생한 잠금 정리 경고가 남아 있습니다. 확인할 때까지 유지됩니다.')
        st.button('잠금 정리 경고 확인', key='cleanup_ack_' + context.recovery_work_id,
                  on_click=confirm_cleanup_warning, args=(context.recovery_work_id,))


# Must precede widgets, version syncing, manual-save controls and readiness checks.
if not recover_interrupted_patch(st.session_state):
    st.error('미완료 복구의 원복을 확인할 수 없어 편집·저장·게시 판정을 차단했습니다. 원본 파일은 유지됩니다. 새 세션에서 다시 시작하세요.')
    st.stop()

st.title("AI 블로그 자동화")
st.caption("작업 입력 → 자료 검색·수집 → 원고 편집 → 검증·승인 순서로 진행하세요.")
st.warning("Mock 자료 안내: 연습용 자료 — 실제 원문 아님. Mock 규칙 검증과 사용자 승인만으로는 게시할 수 없습니다.")
sync_version()
render_recovery_candidates()

# Containers fix the visual order without changing save/load execution or widget state timing.
input_section = st.container()
search_section = st.container()
draft_section = st.container()
review_section = st.container()

with input_section:
    st.header("1. 작업 입력 및 저장·불러오기")
    topic = st.text_input("블로그 주제", key="topic")
    references = st.text_area("참고자료", key="references")

with search_section:
    st.header("2. 자료 검색 및 원문 수집")
    scenario = st.selectbox("Mock 검색 시나리오", SCENARIOS)
    mode = st.selectbox("검색 공급자", ["mock", "real", "tavily"], format_func=lambda value: {"mock":"Mock (기본)", "real":"실제 검색 (미연결)", "tavily":"Tavily (실제 호출 기본 차단)"}[value])
    if mode == "tavily":
        st.info("Tavily는 검색 요약을 제공합니다. 원문은 별도 HTML 수집이 필요하며 검색의 실제 호출은 기본 차단됩니다.")
    if st.button("Tavily 검색 실행" if mode == "tavily" else "Mock 검색 실행", on_click=reset_web_preview):
        st.session_state["common_search_results"] = []
        try:
            if mode == "tavily":
                st.session_state["sources"] = []
                st.session_state["common_search_results"] = [r.to_dict() for r in get_search_provider(mode).search(topic, scenario)]
            else:
                st.session_state["sources"] = search_for_app(topic, scenario, mode)
        except (ProviderUnavailableError, TavilyError, BudgetError) as error:
            st.session_state["sources"] = []
            st.error(str(error))
        st.session_state["evaluations"] = evaluate_sources(st.session_state["sources"])
        st.session_state["verification"] = validate("", st.session_state["sources"])
        st.session_state["checked"] = None
        ensure_document_states(new_search=True)
    sources = st.session_state.get("sources", [])
    if st.session_state.get("common_search_results"):
        st.warning("실제 검색 결과의 요약 — 원문 미확보 / 사실 검증 미완료. Mock 검증기로 전달하지 않습니다.")
    book = ensure_document_states()
    results = active_results()
    if not results:
        st.info("검색 자료가 없습니다. Mock 검색을 실행하거나 다른 시나리오를 선택하세요.")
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
                st.button('원문 수집 URL로 선택', key='web_choose_' + book['search_run_id'] + '_' + key,
                          on_click=choose_web_import_url, args=(import_url,))
            # Reserve the status position before the action while showing its latest outcome.
            status = st.empty()
            availability = st.empty()
            label = "Mock 원문 수집" if result.provider == "mock" else "실제 수집 비활성 사유 기록"
            if st.button(label, key="collect_" + book["search_run_id"] + "_" + key):
                book = attempt_mock(book, result)
                st.session_state["document_states"] = book
                st.session_state["checked"] = None
            entry = book["results"][key]
            status.write("원문 수집: " + state_label(entry))
            availability.caption("원문 근거 사실 검증: 미완료 / 문서 참조: " + {
                "unavailable": "확보되지 않음", "mock_fixture": "연습용 자료만 확보",
                "unconfirmed_reference": "저장된 원문 참조 확인 필요",
            }[document_availability(entry)])
            if entry["attempts"]:
                doc = entry["attempts"][-1]["document"]
                if doc.get("error_reason"):
                    st.info("수집 안내: " + doc["error_reason"])
                st.caption(f"현재 검색 실행의 수집 기록: {len(entry['attempts'])}건")
            with st.expander("개발자용 자료 상세 · JSON · SHA-256 · TLS 진단", expanded=False):
                st.json(result.to_dict())
                if entry["attempts"]:
                    st.json(entry["attempts"])
    if results:
        with st.expander("개발자용 검색 응답 및 출처 평가 JSON", expanded=False):
            st.json(st.session_state.get("common_search_results", []))
            st.json(sources)
            st.json(st.session_state.get("evaluations", []))

    render_web_import()

    st.subheader('실제 자료 직접 등록')
    st.caption('제목·출처·원문 텍스트는 필수입니다. 입력한 자료는 그대로 보관하며 URL을 조회하지 않습니다.')
    with st.form('manual_register', clear_on_submit=False):
        prefix = 'manual_new_' + (st.session_state['manual_form_epoch'] + '_'
                                  if st.session_state.get('manual_form_epoch') else '')
        manual_fields(prefix)
        st.form_submit_button('자료 등록', on_click=submit_manual, args=(prefix,))
    if 'manual_error' in st.session_state:
        st.error(st.session_state.pop('manual_error'))
    if 'manual_success' in st.session_state:
        st.success(st.session_state.pop('manual_success'))
    for row in st.session_state.get('manual_sources', []):
        with st.container(border=True):
            st.text(row['title'])
            st.text('출처: ' + row['publisher'])
            st.info('사용자 제공 원문 — 사실 검증 전')
            st.text(('URL 미확인: ' + row['url']) if row['url'] else '원문 URL: 미입력')
            st.text('발행일: ' + (row['published_at'] or '미입력'))
            st.caption('자료 등록 시각: ' + row['registered_at'])
            with st.expander('등록 원문 보기', expanded=False):
                st.text(row['text'])
            with st.expander('개발자용 사용자 자료 JSON · SHA-256', expanded=False):
                st.json(row)
            with st.expander('자료 수정', expanded=False):
                prefix = 'manual_edit_' + st.session_state.get('manual_form_epoch', '') + row['source_id'] + '_' + manual_revision([row]) + '_'
                with st.form(prefix + 'form'):
                    manual_fields(prefix, row)
                    st.form_submit_button('자료 수정 반영', on_click=submit_manual,
                                          args=(prefix, row['source_id']))
            st.button('자료 삭제', key='manual_delete_' + st.session_state.get('manual_form_epoch', '') + row['source_id'],
                      on_click=delete_manual, args=(row['source_id'],))

with input_section:
    st.caption("새 작업은 별도 파일로 저장하고, 기존 작업은 불러온 뒤 변경사항을 저장하세요.")
    if st.button("새 작업 저장", key="저장", help="현재 내용을 별도의 새 파일로 저장합니다."):
        saved_at = datetime.now(ZoneInfo("Asia/Seoul"))
        data = {
            "블로그 주제": topic,
            "참고자료": references,
            "저장한 날짜와 시간": saved_at.isoformat(timespec="microseconds"),
        }
        data["work_id"] = str(uuid.uuid4())
        data["원고"] = st.session_state.get("draft", "")
        data["v0.2"] = metadata(data["work_id"])

        filename = saved_at.strftime("blog_%Y%m%d_%H%M%S_%f.json")
        file_path = data_dir / filename

        try:
            data_dir.mkdir(exist_ok=True)
            atomic_write(file_path, data, new=True)
        except (OSError, ValueError) as error:
            st.error(f"저장하지 못했습니다: {error}")
        else:
            # Transfer permission only after successful manual creation. Tokens
            # remain in their old contexts; autosave allocates/checks a fresh UUID.
            if recovery_autosave_allowed() and not st.session_state.get('recovery_loaded_manual', False):
                authorized = tuple(st.session_state.get('recovery_authorized_work_ids', ()))
                st.session_state['recovery_authorized_work_ids'] = authorized + (st.session_state['active_work_id'], data['work_id'])
                st.session_state['recovery_rechecked'] = False
            st.session_state["active_work_id"] = data["work_id"]
            st.session_state["document_states"] = data["v0.2"]["document_states"]
            bind_work(file_path, data)
            st.session_state["selected_file"] = filename
            st.session_state["recovery_loaded_manual"] = False
            st.success(f"저장되었습니다: {filename}")

    try:
        filenames = sorted(
            (path.name for path in data_dir.glob("*.json") if path.is_file()),
            reverse=True,
        )
    except OSError:
        filenames = []
        st.error("저장된 파일 목록을 읽을 수 없습니다.")

    if filenames:
        st.selectbox("불러오거나 저장할 작업 선택", filenames, key="selected_file",
                     index=None if st.session_state.get("recovery_restored_work_id") == st.session_state.get("active_work_id")
                     and not st.session_state.get("editing_work") else 0)
        st.button("불러오기", on_click=load_selected_file)
    else:
        st.info("저장된 JSON 파일이 없습니다.")

    if "load_error" in st.session_state:
        st.error(st.session_state.pop("load_error"))
    if "load_success" in st.session_state:
        st.success(st.session_state.pop("load_success"))

with draft_section:
    st.header("3. 원고 작성 및 편집")
    if "draft" not in st.session_state:
        st.session_state["draft"] = ""

    generation_mode = st.selectbox('원고 생성 방식', ['Mock (기본)', 'OpenAI (실제 API)'], key='generation_mode')
    ai_consent = False
    registered = st.session_state.get('manual_sources', [])
    if generation_mode == 'OpenAI (실제 API)':
        registered_by_id = {row['source_id']: row for row in registered}
        selected_ids = st.session_state.get('ai_generation_source_ids', [])
        current_ids = [source_id for source_id in selected_ids if source_id in registered_by_id]
        if current_ids != selected_ids:
            st.session_state['ai_generation_source_ids'] = current_ids

        def generation_source_label(source_id):
            row = registered_by_id[source_id]
            return f"{row['title']} · 출처 {row['publisher']} · 발행일 {row['published_at'] or '미입력'} · ID {source_id}"

        st.multiselect('AI 원고 생성에 사용할 등록 자료', list(registered_by_id),
                       format_func=generation_source_label, key='ai_generation_source_ids')
        selection_revision = manual_revision(selected_generation_sources())
        if selection_revision != st.session_state.get('ai_generation_selection_revision', ''):
            invalidate_generation_selection()
        st.session_state['ai_generation_selection_revision'] = selection_revision
        st.caption('등록 자료에서 최대 8건을 선택하세요. 검색 요약과 Mock 검색 결과는 선택할 수 없습니다.')
        st.warning('실제 OpenAI API에 주제·참고 메모·자료 ID/해시/제목·자료별 구절 최대 600자와 앞뒤 문맥 각 100자를 전송합니다. 원문 전체를 별도로 첨부하지 않습니다. 짧은 자료는 구절에 전체가 포함될 수 있습니다. API 사용량에 따른 비용이 발생할 수 있습니다.')
        st.caption('요청 전체 UTF-8 JSON 64KiB, 응답 JSON 256KiB, 원고 64KiB 제한. 최대 출력 2,000토큰, 연결/읽기 타임아웃 30초, 자동 재시도 없음. 모델·키는 서버 환경변수로 설정합니다. AI 결과는 미검증 초안이며 게시할 수 없습니다.')
        ai_consent = st.checkbox('외부 전송 범위와 과금 가능성을 확인했으며 이번 실제 생성을 요청합니다.',
                                 key='ai_generation_consent', on_change=record_generation_consent,
                                 args=(selection_revision,))
    if st.button('실제 AI 원고 생성' if generation_mode == 'OpenAI (실제 API)' else "예시 원고 생성"):
        try:
            validate_generation_text(topic, references)
            if generation_mode == 'OpenAI (실제 API)':
                selected_sources = selected_generation_sources()
                if not selected_sources:
                    raise OpenAIWriterError('실제 AI 원고 생성에 사용할 등록 자료를 한 건 이상 선택하세요.')
                if (not ai_consent or
                        st.session_state.get('ai_generation_consent_revision') != manual_revision(selected_sources)):
                    raise OpenAIWriterError('현재 선택 자료의 외부 전송에 동의한 뒤 다시 생성하세요.')
                generated = generate_openai_draft(topic, references, selected_sources, allow_network=True)
            elif registered:
                generated = generate_draft(topic, references, sources, manual_sources=registered)
            else:
                st.info('등록된 사용자 원문이 없어 기존 Mock 예시를 생성합니다. 참고 메모·URL은 수집하거나 검증하지 않습니다.')
                generated = generate_draft(topic, references, sources)
        except OpenAIWriterError as error:
            st.error(str(error))
        except ValueError:
            st.error('생성 입력을 확인하세요. 주제는 필수이며 500자, 참고 메모는 10,000자, 등록 자료는 8개까지 지원합니다. 자료 형식과 원문도 확인하세요.')
        else:
            st.session_state["draft"] = generated
            st.session_state["draft_title"] = topic
            invalidate_manual_review()
            st.session_state.pop('ai_generation_review_needed', None)
            if generation_mode == 'OpenAI (실제 API)':
                st.info('AI가 작성한 미검증 초안입니다. 인용 ID를 원문과 대조하고 별도 검토하세요. 승인·검증은 초기화되며 게시 불가 상태를 유지합니다.')

    sync_version()

    if st.session_state.get('ai_generation_review_needed') and st.session_state['draft'].strip():
        st.warning('현재 원고는 이전 자료를 바탕으로 작성됐을 수 있습니다. 새로 생성하거나 문장별 근거를 다시 확인하세요.')

    st.text_input("원고 제목", key="draft_title")
    st.text_area("원고", key="draft", height=300)
    st.caption("전체 원고 입력창에서 직접 수정한 내용은 문장 수정 이력에 기록되지 않습니다. 수정 이력을 남기려면 4. 문장별 근거 후보 확인의 '문장 수정 반영' 기능을 이용하세요.")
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

with review_section:
    st.header("4. 검증·승인 및 게시 준비 상태")
    st.subheader('문장별 근거 후보 확인')
    if 'revision_error' in st.session_state:
        st.error(st.session_state.pop('revision_error'))
    if 'revision_success' in st.session_state:
        st.success(st.session_state.pop('revision_success'))
    st.caption('모든 원고 문장을 확인 대상으로 표시합니다. 사업·제도의 표면 명칭과 확인 항목·내용이 맞지 않으면 후보에서 제외할 수 있습니다. 문자열·키워드 기반이며 의미 일치나 사실 검증은 수행하지 않습니다. Mock 자료는 제외합니다.')
    st.button('근거 후보 탐색', on_click=find_candidates)
    candidates = current_candidates()
    if candidates and candidates['method'] != 'lexical_v5':
        st.info('이전 탐색 방식의 후보와 선택을 그대로 불러왔습니다. 새 동일성·근거 부재 기준은 근거 후보 탐색을 다시 실행하면 적용되며 기존 선택은 초기화됩니다.')
    if candidates is None:
        st.info('현재 원고의 근거 후보를 탐색하세요. 원고·자료가 변경되면 이전 후보와 선택은 무효화됩니다.')
    elif not candidates['sentences']:
        st.info('근거를 확인할 원고 문장이 없습니다.')
    else:
        for number, sentence in enumerate(candidates['sentences'], 1):
            with st.container(border=True):
                st.text(f"{number}. 근거 확인 대상: " + sentence['text'])
                render_sentence_revision(sentence, candidates)
                for field, label in [('review_candidates', '동일성 확인 필요'), ('excluded_candidates', '명확한 불일치로 제외')]:
                    entries = sentence.get(field, [])
                    if entries:
                        with st.expander(label + f' ({len(entries)}건)', expanded=False):
                            for item in entries:
                                st.text(label + ': ' + item['title'] + ' / 출처: ' + item['publisher'])
                                st.caption('후보 식별자: ' + item['candidate_id'])
                                st.text('원문 발췌: ' + item['excerpt'])
                                st.info('사유: ' + item['classification']['reason'])
                            st.caption('검토용 안내이며 선택·승인·검증 근거로 자동 반영되지 않습니다.')
                if not sentence['candidates']:
                    st.info('근거 후보 없음')
                    if sentence.get('review_candidates'):
                        st.caption('관련 근거 후보는 없습니다. 동일성 확인 필요 목록은 별도의 검토용 자료입니다.')
                    st.info('추가 확인 필요 — 비교할 근거 후보가 없습니다.')
                    continue
                for index, candidate in enumerate(sentence['candidates'], 1):
                    st.text(f"후보 {index}: " + candidate['title'])
                    st.caption('관련 근거 후보 — 사실 검증 전')
                    st.text('출처: ' + candidate['publisher'])
                    st.caption('자료 식별자: ' + candidate['source_id'])
                    st.text('원문 발췌: ' + candidate['excerpt'])
                    if candidates['method'] not in ('lexical_v3', 'lexical_v4', 'lexical_v5'):
                        check = candidate_gate(sentence['text'], candidate['excerpt'],
                                               st.session_state.get('draft_title', ''), candidate['title'])
                        if not check['allowed']:
                            st.warning('현재 기준 관련성 낮음 — ' + check['reason'] + ' 재탐색 시 제외됩니다.')
                    if candidate.get('policy_identity'):
                        entity = candidate['policy_identity']['identity']
                        st.caption('사업·제도: ' + ('표면 명칭 일치 (사실 검증 아님)' if entity['status'] == 'same_literal'
                                                    else '명칭 미확인 — 항목 후보이며 동일 사업으로 확정하지 않습니다.'))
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
                widget_key = 'candidate_choice_' + st.session_state.get('candidate_widget_epoch', '') + '_' + sentence['sentence_id']
                selected = candidates['selections'].get(sentence['sentence_id'], '')
                st.selectbox('근거 후보 선택 (사실 검증 아님)', options,
                             index=options.index(selected), format_func=labels.get, key=widget_key,
                             on_change=choose_candidate,
                             args=(widget_key, sentence['sentence_id'], candidates['context_revision']))
        st.caption('선택은 검토용 연결입니다. 작업 저장 버튼으로 파일에 저장하세요. 실제 사실 검증은 미완료이며 게시할 수 없습니다.')
    st.subheader("Mock 규칙 재검증 — 실제 원문 검증 아님")
    if st.button("원고 재검증"):
        st.session_state["verification"] = validate(st.session_state["draft"], sources)
        st.session_state["checked"] = snapshot()
        st.session_state["manual_checked_revision"] = manual_revision(st.session_state.get("manual_sources", []))
    st.caption("위 재검증은 기존 Mock 주장 규칙만 확인합니다. 실제 원문 근거 검증 완료로 전환하지 않습니다.")
    pending = revalidation_pending()
    if pending:
        st.warning("재검증 필요: 현재 입력 또는 자료가 마지막 검증 상태와 다릅니다. 아래 결과는 이전 검증 기록일 수 있습니다.")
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
    st.checkbox("사용자 승인 (사실 검증과 별도)", key="approval", on_change=approve_version)
    readiness = evidence_status(ensure_document_states(),
        st.session_state.get("approval", False) and st.session_state.get("approved_version") == draft_version())
    for name in ("evidence_revision", "evidence_review_required", "evidence_verification_status", "publication_ready"):
        st.session_state[name] = readiness[name]
    st.write("사용자 승인 (현재 원고 버전): " + ("승인됨" if readiness["user_approval_current"] else "미승인"))
    st.warning("근거 재검토: 필요 — 실제 원문 사실 검증은 미완료입니다.")
    st.info("게시 가능 여부: 불가 — 실제 근거 검증 완료 기능은 아직 구현하지 않았습니다.")

with review_section:
    render_semantic_review(st.session_state, data_dir.parent)
    render_records(st.session_state)

with input_section:
    selected_file = st.session_state.get("selected_file") if filenames else None
    if selected_file:
        st.caption(f"현재 선택한 저장 파일: {selected_file}")
        editing = st.session_state.get("editing_work")
        if not editing or editing[0] != selected_file:
            st.info("선택한 파일을 불러온 뒤 변경사항을 저장해 주세요.")
    else:
        st.caption("현재 선택한 저장 파일: 없음")

    st.caption("불러온 작업의 주제·참고자료·원고를 수정한 뒤 같은 파일에 저장할 수 있습니다.")

    if st.button("기존 작업 변경사항 저장", key="원고 저장", help="불러온 작업의 주제·참고자료·원고·검증·승인 상태를 같은 파일에 저장합니다."):
        if not selected_file:
            st.error("먼저 새 작업을 저장하거나 목록에서 저장할 작업을 선택해 주세요.")
        else:
            try:
                file_path = data_dir / selected_file
                data = read_work(file_path)
                expected = st.session_state.get("editing_work")
                identity = (file_path.name, data.get("work_id", "legacy:" + file_path.name))
                if not expected or expected[:2] != identity:
                    raise ValueError("저장 대상 불일치: 불러온 작업의 파일명 또는 작업 ID와 다릅니다. 저장할 파일을 먼저 불러와 주세요.")
                if expected[4] != digest(file_path):
                    raise ValueError("외부 파일 변경 감지: 불러온 뒤 저장 파일의 내용이 변경되었습니다. 현재 편집 내용을 새 작업으로 저장하거나 파일을 다시 불러와 주세요.")
                data["블로그 주제"] = topic
                data["참고자료"] = references
                data["원고"] = st.session_state["draft"]
                data["v0.2"] = metadata()
                replace_json(file_path, data)
                bind_work(file_path, data)
            except (OSError, ValueError) as error:
                st.error(f"원고를 저장하지 못했습니다: {error}")
            else:
                st.success(f"원고가 저장되었습니다: {selected_file}")

render_blogger(st.session_state, data_dir.parent)

# Run after all edit/review/manual-save mutations for a consistent work bundle.
# Unexpected setup failures also latch off retries without interrupting editing.
if not st.session_state.get('recovery_setup_failed', False):
    try:
        autosave_new_work()
    except Exception:
        st.session_state['recovery_setup_failed'] = True
if st.session_state.get('recovery_setup_failed', False):
    st.warning('자동 저장 초기화 오류로 자동 저장을 중지했습니다. 수동 저장은 계속 사용할 수 있습니다.')
else:
    render_autosave_status()
