"""Session-only quality review for Korean policy and support notices."""
from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
import re
from uuid import uuid4

from candidate_analysis import numeric_values
from claim_review import check_source_link
from evidence_candidates import spans, validate_book
from final_review import EVIDENCE_ITEMS, ITEMS, STATE as FINAL_STATE, review_revision
from workspace_ui import action_button, widget_key
from recovery_restore import restore_incomplete
from semantic_review import validate_result
from semantic_session import OUTCOME_LABELS, prepare_current


STATE = 'content_quality_session'
VERSION = 1
AREAS = ('사실 정확성 및 근거 충실도', '정보 완전성', '문장 가독성',
         '구성 및 논리성', '출처 표시', '제목 적절성')
# Key -> area index, label, points. Accuracy and evidence links use claim records.
CRITERIA = {
    'accuracy': (0, '핵심 주장과 원문 대조', 25),
    'links': (0, '주장과 원문 발췌 연결', 10),
    'required': (1, '대상·기간·금액·조건·예외 등 핵심 정보', 15),
    'next_steps': (1, '신청 방법 등 독자의 다음 행동', 5),
    'length': (2, '문장·문단 길이의 적절성', 5),
    'repetition': (2, '동일 문장 반복의 적절성', 5),
    'clarity': (2, '한국어 표현의 명료성', 5),
    'ordering': (3, '핵심 정보 배치와 읽을 순서', 10),
    'flow': (3, '문단 전환과 결론의 타당성', 5),
    'placement': (4, '핵심 사실 근처의 출처 표시', 6),
    'identity': (4, '출처 링크 또는 식별 정보의 일치', 4),
    'title_match': (5, '제목과 본문의 주제·대상·기간·수치 일치', 3),
    'title_promise': (5, '제목에서 예고한 정보의 본문 충족', 2),
}
MANUAL = tuple(key for key in CRITERIA if key not in ('accuracy', 'links'))
GRADES = {'full': '충족', 'half': '부분 충족', 'zero': '미충족',
          'excluded': '적용 제외', 'pending': '미평가'}
DISPOSITIONS = {'confirmed': '원문과 대조해 확인', 'error': '원문과 대조해 오류 확인',
                'nonclaim': '핵심 사실 주장 범위 밖', 'pending': '미확인'}


@dataclass(frozen=True)
class ClaimCheck:
    outcome: str
    reason: str
    source_id: str = ''
    start: int = 0
    end: int = 0


@dataclass(frozen=True)
class Session:
    binding: str
    epoch: str
    reference_hash: str | None = None
    grades: dict = field(default_factory=dict)
    claims: dict = field(default_factory=dict)
    notice: str = ''


def _values(text):
    values = {key: set(items) for key, items in numeric_values(text).items()}
    for year, month, day in re.findall(r'(?<!\d)(\d{4})[-./](\d{1,2})[-./](\d{1,2})(?!\d)', text):
        values.setdefault('year', set()).add(year)
        values.setdefault('date', set()).add(f'{int(month)}월{int(day)}일')
    for percent in re.findall(r'(?<![\d.])\d+(?:\.\d+)?(?=\s*[%％])', text):
        values.setdefault('percent', set()).add(percent.rstrip('0').rstrip('.') if '.' in percent else percent)
    return values


def diagnose(title, draft):
    sentences = tuple(spans(draft))
    occurrences = {}
    for start, end, text in sentences:
        occurrences.setdefault(' '.join(text.split()), []).append((start, end))
    boundaries = [0, *(m.end() for m in re.finditer(r'\r?\n[ \t]*(?:\r?\n)+', draft)), len(draft)]
    paragraphs = []
    for start, end in zip(boundaries, boundaries[1:]):
        block = draft[start:end]
        if block.strip():
            left = start + len(block) - len(block.lstrip())
            right = start + len(block.rstrip())
            paragraphs.append((left, right))
    body_values = _values(draft)
    differences = {}
    for key, values in _values(title).items():
        other = body_values.get(key)
        if other and values - other:
            differences[key] = (sorted(values - other), sorted(other))
    return dict(sentences=sentences, paragraphs=paragraphs,
                duplicates=[locations for locations in occurrences.values() if len(locations) > 1],
                differences=differences)


def confirm_claim(outcome, reason, sources, source_id='', quote=''):
    if outcome not in DISPOSITIONS or not reason.strip():
        raise ValueError('판정 사유를 입력하세요.')
    if outcome in ('nonclaim', 'pending'):
        return ClaimCheck(outcome, reason.strip())
    rows = [row for row in sources if row['source_id'] == source_id]
    if len(rows) != 1 or not quote.strip():
        raise ValueError('등록 원문과 대조한 정확한 구절을 입력하세요.')
    row, = rows
    start = row['text'].find(quote)
    end = start + len(quote)
    if start < 0 or row['text'].find(quote, start + 1) >= 0:
        raise ValueError('구절이 원문에서 한 번만 나타나도록 정확한 전체 구절을 입력하세요.')
    link = dict(source_id=source_id, source_sha256=row['sha256'], start=start, end=end, excerpt=quote)
    if check_source_link(link, sources)['status'] != 'linked':
        raise ValueError('선택한 자료의 본문 또는 해시를 확인하세요.')
    return ClaimCheck(outcome, reason.strip(), source_id, start, end)


def score(sentences, claims, grades, final_issues=()):
    starts = {start for start, _, _ in sentences}
    dispositions = {start: check for start, check in claims.items() if start in starts}
    factual = [check for check in dispositions.values() if check.outcome in ('confirmed', 'error')]
    unreviewed = starts - {start for start, check in dispositions.items() if check.outcome != 'pending'}
    grades = {**grades}
    if not unreviewed and factual:
        # Each assessed claim includes an independently validated source excerpt.
        # Integer hundredths avoid rounding the displayed partial total twice.
        count = len(factual)
        matched = sum(check.outcome == 'confirmed' for check in factual)
        grades['accuracy'] = ('evaluated', (2500 * matched + count // 2) // count, '')
        grades['links'] = ('evaluated', 1000, '')
    errors = {start: check for start, check in dispositions.items() if check.outcome == 'error'}
    reviewed_points = sum(CRITERIA[k][2] for k, v in grades.items() if v[0] == 'evaluated')
    excluded_points = sum(CRITERIA[k][2] for k, v in grades.items() if v[0] == 'excluded')
    points = sum(v[1] for v in grades.values() if v[0] == 'evaluated')
    return dict(grades=grades, errors=errors, unreviewed=unreviewed, points=points,
                evaluated=reviewed_points, excluded=excluded_points,
                pending=100 - reviewed_points - excluded_points,
                total=points if reviewed_points == 100 and not errors and not final_issues else None)


def reset(state):
    # Discard the epoch too, so old callbacks stay invalid after restore rollback.
    state.pop(STATE, None)


def _hash(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def synchronize(state):
    if restore_incomplete(state):
        reset(state)
        return None
    document = review_revision(state)
    final = state.get(FINAL_STATE)
    issues = tuple((ITEMS[key], final.reviews[key].basis) for key in ITEMS
                   if final and final.revision == document and key in EVIDENCE_ITEMS
                   and key in final.reviews and final.reviews[key].outcome == 'issue')
    failure = state.get('semantic_failure')
    binding = _hash([VERSION, document, state.get('evidence_candidates'),
                     state.get('semantic_epoch'), state.get('semantic_consent_epoch'),
                     state.get('semantic_result'), getattr(failure, 'event_id', None),
                     getattr(failure, 'resolved', None), issues])
    session = state.get(STATE)
    if session is None or session.binding != binding:
        session = Session(binding, str(uuid4()))
        state[STATE] = session
    return session, issues


def references(state, root):
    """Revalidate the current candidate book and meaning review using their original contracts."""
    draft, title = state.get('draft', ''), state.get('draft_title', '')
    sources = state.get('manual_sources', [])
    book = state.get('evidence_candidates')
    available, selected, semantic = {}, {}, {}
    if book is not None:
        try:
            validated = validate_book(book, draft, sources, title)
        except (ValueError, TypeError, KeyError):
            pass
        else:
            for row in validated['sentences']:
                candidates = row['candidates']  # validate_book rebuilds exact excerpts from checked sources.
                available[row['start']] = len(candidates)
                for candidate in candidates:
                    if candidate['candidate_id'] == validated['selections'].get(row['sentence_id']):
                        selected[row['start']] = candidate
    raw = state.get('semantic_result')
    meaning_status = '현재 의미 검토 결과 없음'
    if raw is not None:
        try:
            prepared = prepare_current(state, root)
            reviewed = validate_result(raw, prepared)
        except (ValueError, TypeError, KeyError, OSError):
            meaning_status = '현재 입력으로 재검증되지 않은 의미 검토 결과 제외'
        else:
            claims = {claim['sentence_id']: claim['start'] for claim in prepared['input']['claims']}
            for row in reviewed['ai_result']['assessments']:
                semantic.setdefault(claims[row['sentence_id']], []).append(row['outcome'])
            meaning_status = f'현재 AI 의미 대조 범위 {len(semantic)}개 문장'
    return dict(available=available, selected=selected, semantic=semantic, meaning_status=meaning_status)


def apply_action(state, root, epoch, action, *, item=None, outcome=None, reason='', source_id='', quote=''):
    current = synchronize(state)
    if current is None or current[0].epoch != epoch:
        return False
    session, _ = current
    reference_hash = _hash(references(state, root))
    if action == 'start' and session.reference_hash is None and state.get('draft', '').strip():
        state[STATE] = replace(session, reference_hash=reference_hash, epoch=str(uuid4()))
        return True
    if session.reference_hash is None:
        return False
    if reference_hash != session.reference_hash:
        reset(state)
        return False
    try:
        if action == 'criterion' and item in MANUAL and outcome in GRADES and reason.strip():
            points = {'full': CRITERIA[item][2] * 100, 'half': CRITERIA[item][2] * 50, 'zero': 0}
            status = 'evaluated' if outcome in points else outcome
            state[STATE] = replace(session, grades={**session.grades, item: (status, points.get(outcome), reason.strip())},
                                   epoch=str(uuid4()), notice='')
            return True
        if action == 'claim' and type(item) is int and any(start == item for start, _, _ in spans(state['draft'])):
            check = confirm_claim(outcome, reason, state.get('manual_sources', []), source_id, quote)
            state[STATE] = replace(session, claims={**session.claims, item: check},
                                   epoch=str(uuid4()), notice='')
            return True
        raise ValueError('평가 대상과 판정 근거를 입력하세요.')
    except ValueError as error:
        state[STATE] = replace(session, notice=str(error))
        return False


def _points(hundredths):
    return f'{hundredths / 100:.2f}'.rstrip('0').rstrip('.')


def refresh_view(state, root):
    current = synchronize(state)
    if current is None:
        return None
    session, final_issues = current
    if session.reference_hash is None:
        return session, final_issues, '미시작', None, None, None
    refs = references(state, root)
    if _hash(refs) != session.reference_hash:
        reset(state)
        return session, final_issues, '다시 점검 필요', None, None, None
    diagnostics = diagnose(state.get('draft_title', ''), state.get('draft', ''))
    report = score(diagnostics['sentences'], session.claims, session.grades, final_issues)
    status = '오류 확인' if report['errors'] else '평가 완료' if report['pending'] == 0 else '진행 중'
    return session, final_issues, status, refs, diagnostics, report


def summary(prepared_view):
    """Summarize only the current quality report already prepared by the app."""
    report = prepared_view[5] if prepared_view else None
    grades = report['grades'] if report else {}
    for index, area in enumerate(AREAS):
        criteria = [(key, weight) for key, (group, _, weight) in CRITERIA.items() if group == index]
        evaluated = [(grades[key][1], weight) for key, weight in criteria
                     if grades.get(key, (None,))[0] == 'evaluated']
        excluded = sum(grades.get(key, (None,))[0] == 'excluded' for key, _ in criteria)
        remaining = len(criteria) - len(evaluated) - excluded
        pieces = []
        if evaluated:
            pieces.append(f'{_points(sum(p for p, _ in evaluated))}/{sum(w for _, w in evaluated)}점')
        if remaining:
            pieces.append(f'미평가 {remaining}개')
        if excluded:
            pieces.append(f'적용 제외 {excluded}개')
        yield area, ' · '.join(pieces)


def render(state, root, *, prepared_view=None):
    import streamlit as st

    current = prepared_view if prepared_view is not None else refresh_view(state, root)
    if current is None:
        return '확인 불가'
    session, final_issues, status, refs, diagnostics, report = current
    draft = state.get('draft', '')
    st.subheader('원고 품질 점검 v1.0')
    st.caption('정책·지원사업 안내문의 품질과 평가 범위를 점검합니다. 결과는 현재 세션에만 표시됩니다.')
    if final_issues:
        st.warning('확인된 검수 지적 사항을 먼저 검토하세요. 종합 점수는 보류됩니다.')
        for label, basis in final_issues:
            st.text(f'최종 검수 · {label} — {basis}')
    if status == '미시작':
        action_button(st.button, '로컬 품질 점검 시작', disabled=not draft.strip(), key='quality_start_' + session.epoch,
                      on_click=apply_action, args=(state, root, session.epoch, 'start'))
        return status
    if status == '다시 점검 필요':
        st.warning('참조 검토 결과가 달라졌습니다. 품질 점검을 다시 시작하세요.')
        return status
    sentences = diagnostics['sentences']
    sources = {source['source_id']: source for source in state.get('manual_sources', [])}
    if report['errors']:
        st.warning('원문 대조에서 확인한 오류를 먼저 검토하세요. 종합 점수는 보류됩니다.')
        ends = {start: end for start, end, _ in sentences}
        for start, check in report['errors'].items():
            source = sources[check.source_id]
            st.text(f'원고 {start}:{ends[start]} — {check.reason}')
            st.text(f'{source["title"]} {check.start}:{check.end} — {source["text"][check.start:check.end]}')

    result_label = (f'평가한 범위 {report["evaluated"]}점 중 {_points(report["points"])}점'
                    if report['evaluated'] else '평가한 항목 없음 · 점수 미산정')
    st.write(f'{result_label} · 미평가 {report["pending"]}점 · 적용 제외 {report["excluded"]}점')
    if report['total'] is not None:
        st.write(f'품질 종합 점수 {_points(report["total"])} / 100')
    with st.expander('영역별 점수·미평가 사유', expanded=False):
        for index, area in enumerate(AREAS):
            st.markdown('**' + area + '**')
            for key, (group, label, weight) in CRITERIA.items():
                if group != index:
                    continue
                entry = report['grades'].get(key)
                if entry is None:
                    text = ('모든 문장 범위를 검토하고 하나 이상의 핵심 주장을 원문과 대조해야 합니다.'
                            if key in ('accuracy', 'links') else '사람 평가 근거가 아직 없습니다.')
                    st.text(f'{label} ({weight}점) · 미평가 — {text}')
                else:
                    grade_status, points, reason = entry
                    summary = f'{_points(points)}/{weight}점' if grade_status == 'evaluated' else GRADES[grade_status]
                    st.text(f'{label} · {summary}' + (f' — {reason}' if reason else ''))

    with st.expander('원고 진단과 개선 위치'):
        st.text(f'문장 {len(sentences)}개 · 문단 {len(diagnostics["paragraphs"])}개')
        st.caption('길이·동일 반복·제목 수치 차이는 검토 단서입니다. 목록·인용·소제목도 문장 구간으로 잡힐 수 있습니다.')
        for label, positions in [
            ('문장', [(start, end) for start, end, _ in sentences]),
            ('문단', diagnostics['paragraphs']),
        ]:
            locations = sorted(positions, key=lambda span: span[0])
            st.text(f'{label} 위치(0부터)와 길이 · 처음 30개\n' +
                    ', '.join(f'{start}:{end} ({end-start}자)' for start, end in locations[:30]))
        for locations in diagnostics['duplicates'][:30]:
            st.text('동일 문장 반복 위치 — ' + ', '.join(f'{start}:{end}' for start, end in locations))
        labels = dict(amount='금액', date='날짜', year='연도', age='나이', duration='기간', percent='비율')
        for kind, (title_values, body_values) in diagnostics['differences'].items():
            st.text(f'추가 확인 · {labels[kind]} — 제목 {", ".join(title_values)} / 본문 {", ".join(body_values)}')

    if session.notice:
        st.warning(session.notice)
    with st.expander('주장 범위와 사람의 원문 대조', expanded=True):
        st.caption(refs['meaning_status'] + ' · AI 판단은 원문 대조를 보조합니다.')
        st.caption('원문을 직접 대조한 뒤 판정 근거를 남기세요. 구절·위치의 일치는 출처 연결을 확인합니다.')
        confirmed = sum(check.outcome == 'confirmed' for check in session.claims.values())
        outside = sum(check.outcome == 'nonclaim' for check in session.claims.values())
        st.text(f'원문 확인 {confirmed} · 확인된 오류 {len(report["errors"])} · '
                f'핵심 주장 범위 밖 {outside} · 미확인 {len(report["unreviewed"])}')
        if report['unreviewed']:
            st.text('미확인 원고 위치 · 처음 30개 — ' + ', '.join(map(str, sorted(report['unreviewed'])[:30])))
        by_start = {start: (end, text) for start, end, text in sentences}
        prefix = widget_key(state, 'quality_' + session.epoch)
        positions = list(by_start)
        first_pending = next((i for i, pos in enumerate(positions) if pos in report['unreviewed']), 0)
        start = st.selectbox('대조할 문장', positions, index=first_pending, key=prefix + '_sentence',
                            format_func=lambda pos: f'{pos}:{by_start[pos][0]} — {by_start[pos][1][:100]}')
        st.text(by_start[start][1])
        st.caption(f'현재 연결된 근거 후보 {refs["available"].get(start, 0)}개')
        choice = refs['selected'].get(start)
        if choice:
            st.text(f'선택 근거 · {choice["title"]} {choice["start"]}:{choice["end"]}\n{choice["excerpt"]}')
        outcomes = refs['semantic'].get(start)
        if outcomes:
            st.text('AI 문맥 판단 · ' + ' / '.join(OUTCOME_LABELS[outcome] for outcome in dict.fromkeys(outcomes)))
        check = session.claims.get(start)
        if check:
            st.text(f'기록 · {DISPOSITIONS[check.outcome]} — {check.reason}')
            if check.source_id:
                source = sources[check.source_id]
                st.text(f'{source["title"]} {check.start}:{check.end} — {source["text"][check.start:check.end]}')

        default_source, default_quote = '', ''
        if check and check.source_id:
            default_source = check.source_id
            default_quote = sources[default_source]['text'][check.start:check.end]
        elif choice:
            text = sources[choice['source_id']]['text']
            quote = choice['excerpt']
            if quote and text.find(quote) == choice['start'] and text.find(quote, choice['start'] + 1) == -1:
                default_source, default_quote = choice['source_id'], quote
                st.caption('현재 문장의 선택 근거를 입력란에 채웠습니다. 원문을 대조한 뒤 판정과 근거를 기록하세요.')

        if len(default_quote) > 2000:
            default_quote = ''
        form = prefix + f'_at_{start}'
        dispositions = ['pending', 'nonclaim', 'confirmed', 'error']
        source_ids = ['', *sources]
        with st.form(form):
            st.selectbox('문장 판정', dispositions, index=dispositions.index(check.outcome) if check else 0,
                         format_func=DISPOSITIONS.get, key=form + '_disposition')
            st.selectbox('대조한 등록 자료', source_ids, index=source_ids.index(default_source), key=form + '_source',
                         format_func=lambda sid: sources[sid]['title'] if sid else '선택')
            st.text_area('대조한 원문 구절', value=default_quote, max_chars=2000, key=form + '_quote')
            st.text_input('문장 판정 근거', value=check.reason if check and len(check.reason) <= 500 else '', max_chars=500, key=form + '_claim_reason')

            def submit_claim():
                # Check the displayed position, not a newly changed widget value.
                if state.get(prefix + '_sentence') == start:
                    apply_action(state, root, session.epoch, 'claim', item=start,
                                 outcome=state.get(form + '_disposition'),
                                 reason=state.get(form + '_claim_reason', ''),
                                 source_id=state.get(form + '_source', ''), quote=state.get(form + '_quote', ''))

            action_button(st.form_submit_button, '문장 대조 기록', on_click=submit_claim)

    with st.expander('품질 평가 근거 기록'):
        with st.form(prefix + '_criterion'):
            st.selectbox('평가 기준', MANUAL, format_func=lambda key: CRITERIA[key][1], key=prefix + '_criterion_id')
            st.selectbox('충족 수준', ['pending', 'full', 'half', 'zero', 'excluded'],
                         format_func=GRADES.get, key=prefix + '_grade')
            st.text_input('항목 판정 근거', max_chars=500, key=prefix + '_criterion_reason')

            def submit_grade():
                apply_action(state, root, session.epoch, 'criterion',
                             item=state.get(prefix + '_criterion_id'), outcome=state.get(prefix + '_grade'),
                             reason=state.get(prefix + '_criterion_reason', ''))

            action_button(st.form_submit_button, '품질 평가 항목 기록', on_click=submit_grade)

    return status
