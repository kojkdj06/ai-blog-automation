"""작업 파일에 남기는 최종 검수 기록. 외부 호출·파일 접근 없음.

사람이 이미 누른 판정을 담는다: 최종 검수 항목 기록, 간편 화면에서 아직 완료를 누르지 않은 판정, 문장 범위 결정
(해설·안내 확인 등). AI 의미 대조가 낸 의심도 함께 담는다. 빠뜨리면 다시 열었을 때 의심이 없던 것처럼 보이고, 의심을
보기 전에 누른 판정이 되살아난다.
- 'AI 대조 후 한 번에 처리'한 문장(assisted)과 '수정 필요'로 판정했던 문장(fixed)도 표시를 함께 남긴다. AI 의견 자체는 남기지 않는다.
  fixed가 있는 기록은 이 칸을 모르는 이전 버전에서 열면 버려진다(원고·자료는 그대로 열리고 검수만 처음부터 한다).
- 저장할 때의 내용(주제·참고자료·제목·원고·등록 자료·근거 선택)에 묶는다. 한 글자라도 다르거나 형식이 맞지 않으면
  기록 전체를 버리고 처음부터 검수한다. 기록 때문에 파일 열기가 막히지는 않는다.
- 통과 여부를 저장하거나 정하지 않는다. 되살린 뒤 final_review.refresh_view가 통과 조건을 다시 계산한다.
- 작업 파일에는 저장 버튼과 자동 저장 모두 같은 규칙으로 넣는다. 복구본(data/private/recovery)에는 넣지 않는다. Blogger 전송 확인·승인, AI 검토 결과의 설명·인용과 전송 동의도 담지 않는다.
"""
from dataclasses import replace
from hashlib import sha256
import json
from uuid import uuid4

from evidence_candidates import CURRENT_METHOD, spans
from final_review import (AI_LABELS, DOUBTS, EVIDENCE_ITEMS, FIXED, ITEMS, STATE as REVIEW_STATE, ItemReview, ReviewSession,
                          decide, review_revision)
from manual_sources import revision as sources_revision
from recovery_restore import restore_incomplete
from review_scope import STATE as SCOPE_STATE, Scope, allowed_scope, scope_revision
from review_scope_records import MAX_REASON, MAX_SENTENCE
from simple_review import CONFLICT, FIX, MATCH, NO_CONFLICT, STATE as SIMPLE_STATE
from work_topic import draft_pending, transition_pending

KEY = 'final_review_record'
VERSION = 1
RESTORED, IGNORED = 'restored', 'ignored'


def _current(state):
    """(검수 세션, 문장 범위). 지금 내용의 검수가 아니면 None."""
    session, scope = state.get(REVIEW_STATE), state.get(SCOPE_STATE)
    if (session is None or scope is None or restore_incomplete(state) or transition_pending(state)
            or draft_pending(state) or session.revision != review_revision(state)
            or scope.revision != scope_revision(state) or session.scope_epoch != scope.epoch):
        return None
    return session, scope


def _failing(session):
    """AI 검토 실패 때문에 보류 중인 검수. 남기지도 옮기지도 않고 처음부터 검수하게 한다.

    실패 사실은 세션에만 있어서, 판정만 남기면 다시 열었을 때 실패가 없던 것처럼 보인다. 실패한 항목을 사람이 모두
    직접 검토해 기록했으면 실패 때문에 보류하는 것이 아니다."""
    failure = session.observed_failure
    reasons = decide(session.reviews, failed_items=session.pending_items)[1]
    return failure is not None and not failure.resolved and any(code == 'ai_failure' for code, _ in reasons)


def _progress(data, epoch):
    """간편 화면에서 진행 중인 판정(simple_review의 임시 값). 누른 것이 없으면 None."""
    if not isinstance(data, dict) or data.get('epoch') != epoch:
        return None
    progress = dict(sources=sorted(sid for sid, checked in data['sources'].items() if checked),
                    rows={sid: [option, outcome, list(findings)]
                          for sid, (option, outcome, findings) in data['rows'].items()},
                    conflicts=[data['conflicts'], data['conflicts_seen']] if data['conflicts'] else [],
                    checks=sorted(item for item, checked in data['checks'].items() if checked),
                    carried=sorted(set(data.get('carried', ())) & set(data['rows'])))
    assisted = sorted(set(data.get('assisted', ())) & set(data['rows']))
    if assisted:  # 없을 때는 적지 않아, 이 칸을 모르는 이전 버전도 같은 기록을 읽는다
        progress['assisted'] = assisted
    if data['conflicts'] and data.get('conflicts_assisted'):
        progress['conflicts_assisted'] = True
    return progress if any(progress.values()) else None


def _record(state, session, scope):
    texts = {start: text for start, _, text in spans(state.get('draft', ''))}
    starts = {text: start for start, text in reversed(texts.items())}
    record = dict(reviews={item: dict(outcome=review.outcome, basis=review.basis)
                           for item, review in session.reviews.items()},
                  failed_items=sorted(session.pending_items),
                  scope=[dict(start=start, sentence=texts[start][:MAX_SENTENCE], outcome=outcome, reason=reason)
                         for start, (outcome, reason) in sorted(scope.overrides.items())],
                  doubts=sorted([starts[text], list(evidence), outcome]
                                for (text, evidence), outcome in (state.get(DOUBTS) or {}).items() if text in starts),
                  progress=_progress(state.get(SIMPLE_STATE), session.epoch))
    fixed = sorted(starts[text] for text in state.get(FIXED, ()) if text in starts)
    if fixed:  # 없을 때는 적지 않아 이전 버전도 같은 기록을 읽는다
        record['fixed'] = fixed
    return record if any(record.values()) else None


def capture(state):
    """지금 검수에서 파일에 남길 판정(JSON 값). 남길 것이 없으면 None. 세션은 바꾸지 않는다."""
    current = _current(state)
    return None if current is None or _failing(current[0]) else _record(state, *current)


def withheld(state):
    """판정이 있는데도 AI 검토 실패로 보류 중이라 파일에 남기지 않는 상태(화면 안내용)."""
    current = _current(state)
    return current is not None and _failing(current[0]) and _record(state, *current) is not None


def content_revision(data):
    """작업 파일에서 판정이 기대는 내용 전체의 해시."""
    meta = data['v0.2']
    book = meta.get('evidence_candidates') or {}
    payload = [data['블로그 주제'], data['참고자료'], meta.get('draft_title', ''), data.get('원고', ''),
               sources_revision(meta.get('manual_sources', [])), meta.get('document_states'),
               [book.get(key) for key in ('context_revision', 'method', 'selections', 'auto_links')]]
    return sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def attach(state, data):
    """저장 직전의 작업 묶음(data)에 지금 검수 기록을 넣는다."""
    record = capture(state)
    if record is not None:
        data['v0.2'][KEY] = dict(record, version=VERSION, content=content_revision(data))


def rebind(state, work_id, documents):
    """'새 작업 저장'으로 작업 ID만 바뀔 때 현재 검수를 새 ID로 옮긴다. 옮길 검수가 없으면 ID만 바꾼다."""
    current = _current(state)
    movable = current is not None and not _failing(current[0])
    state['active_work_id'], state['document_states'] = work_id, documents
    if not movable:
        return False
    session, scope = current
    state[SCOPE_STATE] = replace(scope, revision=scope_revision(state))
    # AI 검토 실패는 작업 ID에 묶여 저장과 함께 사라지므로, 직접 검토가 필요한 항목으로 바꿔 남긴다.
    state[REVIEW_STATE] = replace(session, revision=review_revision(state), failed_items=session.pending_items,
                                  observed_failure=None)
    return True


def _need(condition):
    if not condition:
        raise ValueError('저장된 검수 기록이 올바르지 않습니다.')


def _texts(values, allowed):
    _need(type(values) is list and all(type(value) is str for value in values)
          and len(set(values)) == len(values) and set(values) <= set(allowed))
    return values


def _read(record, data):
    """형식과 내용이 모두 맞을 때만 (항목 기록, 실패 항목, 범위 결정, AI 의심, 수정 필요였던 문장, 진행 중 판정). 아니면 ValueError."""
    meta = data['v0.2']
    book = meta.get('evidence_candidates') or {}
    _need(type(record) is dict and set(record) - {'fixed'} == {'version', 'content', 'reviews', 'failed_items', 'scope',
                                                   'doubts', 'progress'})
    _need(type(record['version']) is int and record['version'] == VERSION
          and record['content'] == content_revision(data) and book.get('method', CURRENT_METHOD) == CURRENT_METHOD)

    _need(type(record['reviews']) is dict and set(record['reviews']) <= set(ITEMS))
    reviews = {}
    for item, row in record['reviews'].items():
        _need(type(row) is dict and set(row) == {'outcome', 'basis'} and type(row['basis']) is str
              and row['outcome'] in ('confirmed', 'manual', 'issue')
              and (row['outcome'] == 'confirmed') == (not row['basis'].strip()))
        reviews[item] = ItemReview(row['outcome'], row['basis'])
    failed_items = frozenset(_texts(record['failed_items'], EVIDENCE_ITEMS))

    texts = {start: text for start, _, text in spans(data.get('원고', ''))}
    _need(type(record['scope']) is list)
    overrides = {}
    for row in record['scope']:
        _need(type(row) is dict and set(row) == {'start', 'sentence', 'outcome', 'reason'}
              and type(row['start']) is int and row['start'] not in overrides and type(row['reason']) is str
              and 0 < len(row['reason'].strip()) and len(row['reason']) <= MAX_REASON)
        text = texts.get(row['start'])
        _need(text is not None and row['sentence'] == text[:MAX_SENTENCE] and allowed_scope(row['outcome'], text))
        overrides[row['start']] = (row['outcome'], row['reason'])

    _need(type(record['doubts']) is list)
    doubts = {}
    for start, evidence, outcome in record['doubts']:
        _need(type(start) is int and start in texts and type(evidence) is list
              and all(type(value) is str for value in evidence)
              and (len(evidence) == 1 and outcome in AI_LABELS and outcome != 'supports_in_context'
                   or len(evidence) == 2 and outcome == 'potential_conflict'))
        doubts[texts[start], tuple(evidence)] = outcome

    fixed = record.get('fixed', [])
    _need(type(fixed) is list and all(type(start) is int and start in texts for start in fixed))
    fixed = {texts[start] for start in fixed}

    progress = record['progress']
    if progress is not None:
        _need(type(progress) is dict
              and set(progress) - {'assisted', 'conflicts_assisted'} == {'sources', 'rows', 'conflicts', 'checks', 'carried'}
              and type(progress['rows']) is dict)
        conflicts, seen = progress['conflicts'] or ('', '')
        _need(conflicts in ('', NO_CONFLICT, CONFLICT) and type(seen) is str)
        together = progress.get('conflicts_assisted', False)
        _need(type(together) is bool and (not together or conflicts == NO_CONFLICT))
        rows = {}
        for sid, row in progress['rows'].items():
            _need(type(row) is list and len(row) == 3 and type(row[0]) is str and row[1] in (MATCH, FIX)
                  and type(row[2]) is list and all(type(text) is str for text in row[2]))
            rows[sid] = (row[0], row[1], tuple(row[2]))
        _need(set(rows) <= {sentence['sentence_id'] for sentence in book.get('sentences', ())})
        # 'fixed' 칸이 없던 때 저장한 '수정 필요'도 기억한다
        fixed |= {s['text'] for s in book['sentences'] if s['sentence_id'] in rows and rows[s['sentence_id']][1] == FIX}
        assisted = _texts(progress.get('assisted', []), rows)
        _need(all(rows[sid][1] == MATCH for sid in assisted))
        sources = _texts(progress['sources'], [row['source_id'] for row in meta.get('manual_sources', [])])
        progress = dict(sources=dict.fromkeys(sources, True), rows=rows, conflicts=conflicts, conflicts_seen=seen,
                        checks=dict.fromkeys(_texts(progress['checks'], ('privacy', 'draft')), True),
                        carried=_texts(progress['carried'], rows), assisted=assisted, conflicts_assisted=together)
    return reviews, failed_items, overrides, doubts, fixed, progress


def restore(state, data):
    """불러오기의 마지막 단계. state에는 이미 data의 내용이 들어 있고 이전 검수는 지워져 있어야 한다.

    기록이 없으면 '', 되살렸으면 RESTORED, 기록이 이 파일 내용과 맞지 않아 버렸으면 IGNORED."""
    record = data.get('v0.2', {}).get(KEY)
    if record is None:
        return ''
    try:
        reviews, failed_items, overrides, doubts, fixed, progress = _read(record, data)
    except (ValueError, TypeError, KeyError, AttributeError):
        return IGNORED
    scope = Scope(scope_revision(state), str(uuid4()), overrides, modified=bool(overrides))
    session = ReviewSession(review_revision(state), str(uuid4()), reviews, failed_items, scope_epoch=scope.epoch)
    state[SCOPE_STATE], state[REVIEW_STATE], state[DOUBTS], state[FIXED] = scope, session, doubts, fixed
    if progress is not None:
        state[SIMPLE_STATE] = dict(progress, epoch=session.epoch)
    return RESTORED
