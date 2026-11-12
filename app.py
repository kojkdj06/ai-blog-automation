import json
import os
import hashlib
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import streamlit as st

from storage import validate_work, atomic_write, digest
from writer import generate_draft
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

data_dir = Path(__file__).resolve().parent / "data"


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
                improvements=[r for r in st.session_state.get("verification", []) if r['status'] != 'verified'])


def read_work(file_path):
    with file_path.open(encoding="utf-8") as file:
        data = validate_work(json.load(file))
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


def approve_version():
    st.session_state["approved_version"] = draft_version() if st.session_state["approval"] else ""


def bind_work(path, data):
    # Keep the session tuple layout; topic/references are editable snapshots, not identity.
    st.session_state["editing_work"] = (path.name, data.get("work_id", "legacy:" + path.name),
                                        data["블로그 주제"], data["참고자료"], digest(path))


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
    st.session_state["load_success"] = f"불러왔습니다: {filename}"


def invalidate_manual_review():
    st.session_state["approval"] = False
    st.session_state["approved_version"] = ""
    st.session_state["checked"] = None
    st.session_state["manual_checked_revision"] = ""
    st.session_state["verification"] = []
    st.session_state['evidence_candidates'] = None
    st.session_state['candidate_widget_epoch'] = str(uuid.uuid4())


def find_candidates():
    st.session_state['evidence_candidates'] = build_candidates(
        st.session_state.get('draft', ''), st.session_state.get('manual_sources', []),
        st.session_state.get('draft_title', ''), method='lexical_v5')
    st.session_state['candidate_widget_epoch'] = str(uuid.uuid4())
    st.session_state['approval'] = False
    st.session_state['approved_version'] = ''
    st.session_state['checked'] = None


def choose_candidate(widget_key, sentence_id, context):
    book = current_candidates()
    if book is None or book['context_revision'] != context:
        return
    st.session_state['evidence_candidates'] = select_candidate(
        book, sentence_id, st.session_state[widget_key])
    st.session_state['approval'] = False
    st.session_state['approved_version'] = ''
    st.session_state['checked'] = None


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


def delete_manual(source_id):
    st.session_state['manual_sources'] = [r for r in st.session_state.get('manual_sources', [])
                                          if r['source_id'] != source_id]
    invalidate_manual_review()


def manual_fields(prefix, row=None):
    row = row or {}
    st.text_input('자료 제목', value=row.get('title', ''), key=prefix + 'title')
    st.text_input('발행기관 또는 출처', value=row.get('publisher', ''), key=prefix + 'publisher')
    st.text_input('원문 URL (선택)', value=row.get('url', ''), key=prefix + 'url')
    st.text_input('발행일 (선택, YYYY-MM-DD)', value=row.get('published_at', ''), key=prefix + 'published_at')
    st.text_area('원문 텍스트', value=row.get('text', ''), key=prefix + 'text')


st.title("AI 블로그 자동화")
st.caption("작업 입력 → 자료 검색·수집 → 원고 편집 → 검증·승인 순서로 진행하세요.")
st.warning("Mock 자료 안내: 연습용 자료 — 실제 원문 아님. Mock 규칙 검증과 사용자 승인만으로는 게시할 수 없습니다.")
sync_version()

# Containers fix the visual order without changing save/load execution or widget state timing.
input_section = st.container()
search_section = st.container()
draft_section = st.container()
review_section = st.container()

with input_section:
    st.header("① 작업 입력 및 저장·불러오기")
    topic = st.text_input("블로그 주제", key="topic")
    references = st.text_area("참고자료", key="references")

with search_section:
    st.header("② 자료 검색 및 원문 수집")
    scenario = st.selectbox("Mock 검색 시나리오", SCENARIOS)
    mode = st.selectbox("검색 공급자", ["mock", "real", "tavily"], format_func=lambda value: {"mock":"Mock (기본)", "real":"실제 검색 (미연결)", "tavily":"Tavily (실제 호출 기본 차단)"}[value])
    if mode == "tavily":
        st.info("Tavily는 검색 요약만 제공합니다. 원문 수집·사실 검증은 구현하지 않았으며 실제 호출은 기본 차단됩니다.")
    if st.button("Tavily 검색 실행" if mode == "tavily" else "Mock 검색 실행"):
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
        st.caption("검색 요약 · 원문 수집 · 사실 검증은 별도 단계입니다. 앱에서는 연습용 수집만 실행합니다.")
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

    st.subheader('실제 자료 직접 등록')
    st.caption('제목·출처·원문 텍스트는 필수입니다. 입력한 자료는 그대로 보관하며 URL을 조회하지 않습니다.')
    with st.form('manual_register', clear_on_submit=False):
        manual_fields('manual_new_')
        st.form_submit_button('자료 등록', on_click=submit_manual, args=('manual_new_',))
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
                prefix = 'manual_edit_' + row['source_id'] + '_' + manual_revision([row]) + '_'
                with st.form(prefix + 'form'):
                    manual_fields(prefix, row)
                    st.form_submit_button('자료 수정 반영', on_click=submit_manual,
                                          args=(prefix, row['source_id']))
            st.button('자료 삭제', key='manual_delete_' + row['source_id'],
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
            st.session_state["active_work_id"] = data["work_id"]
            st.session_state["document_states"] = data["v0.2"]["document_states"]
            bind_work(file_path, data)
            st.session_state["selected_file"] = filename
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
        st.selectbox("불러오거나 저장할 작업 선택", filenames, key="selected_file")
        st.button("불러오기", on_click=load_selected_file)
    else:
        st.info("저장된 JSON 파일이 없습니다.")

    if "load_error" in st.session_state:
        st.error(st.session_state.pop("load_error"))
    if "load_success" in st.session_state:
        st.success(st.session_state.pop("load_success"))

with draft_section:
    st.header("③ 원고 작성 및 편집")
    if "draft" not in st.session_state:
        st.session_state["draft"] = ""

    if st.button("예시 원고 생성"):
        st.session_state["draft"] = generate_draft(topic, references, sources)
        st.session_state["draft_title"] = topic

    sync_version()

    st.text_input("원고 제목", key="draft_title")
    st.text_area("원고", key="draft", height=300)
    st.caption("전체 원고 입력창에서 직접 수정한 내용은 문장 수정 이력에 기록되지 않습니다. 수정 이력을 남기려면 ④ 문장별 근거 후보 확인의 '문장 수정 반영' 기능을 이용하세요.")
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
    st.header("④ 검증·승인 및 게시 준비 상태")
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
