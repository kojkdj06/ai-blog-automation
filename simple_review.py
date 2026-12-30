"""간편 최종 검수: 기존 최종 검수 기록(final_review)을 그대로 쓰는 한 화면 판정 흐름.

- 화면의 줄별 판정(출처 확인, 문장 일치/수정 필요, 상충, 개인정보, 원고)은 현재 검수 세션(epoch)에만
  묶인 임시 값이다. 원고·자료·근거 선택·문장 분류가 바뀌면 세션 epoch가 바뀌어 모두 무효가 된다.
  예외: 이 화면의 '이 문장 고치기'로 한 문장만 고친 경우, 바뀌지 않은 문장의 판정과 출처 확인만 조건을 따져
  새 세션으로 이어받는다(carry_over). 이어받은 판정은 완료 기록에 따로 표시된다.
- "최종 검수 완료"를 눌러야 기존 형식으로 기록한다. 모두 일치면 근거 문구가 붙은 독립 검토(manual)와
  확인(confirmed), 하나라도 수정 필요·상충이면 오류(issue) 기록이 되어 반려된다.
- 자동 통과 없음: 모든 판정은 사람이 누른 값이다. 근거 후보 선택(evidence_candidates)은 바꾸지 않는다.
  구독 AI와 앱 점검을 모두 지난 문장(assisted_review)은 버튼 한 번으로 함께 '일치'로 판정할 수 있고, 완료 기록에
  직접 대조한 문장과 구분해 남긴다. AI가 확인 필요로 본 문장은 하나씩 판정한다.
- 외부 호출 없음. 단, 구독 AI 대조(subscription_review)가 실행 파일에서 켜져 있으면 사람이 동의 버튼을 누를 때만 보낸다.
"""
from collections import namedtuple
from hashlib import sha256
import json
import re

import claim_points
from case_evidence import MARKER, cited_sources, claim_core, coverage, direction_agrees
from claim_review import check_source_link
from evidence_candidates import CURRENT_METHOD, spans
from final_review import (DIFFERENT_WORDS, EVIDENCE_ITEMS, FIXED, ITEMS, OTHER_PASSAGE, apply_action, comparison_coverage, synchronize)
from final_review_display import compare_claim, privacy_findings
from review_comparison import colored, comparison_topics, escape, highlighted, marked, render_pair, selected_pairs
from review_scope import commentary_candidates, doubted_texts, sentence_scope

STATE = 'simple_review'
MAX_BASIS = 500
MATCH, FIX = 'match', 'fix'
NO_CONFLICT, CONFLICT = 'none', 'conflict'
FULL_PREFIX = 'full:'  # 선택지: 등록 원문 전체에서 사람이 직접 확인
PAIR_LABELS = ('원고 (확인할 문장)', '원문 (근거)')
COMMENTARY_LABEL = '사실 주장 없음 · 대조에서 빼기'
CONFLICT_GUIDE = ('여러 자료가 같은 대상을 서로 다르게 말하면 "상충"입니다. 예: 한 자료는 월 20만 원, 다른 자료는 월 25만 원. '
                  '자료마다 다른 내용을 다루거나 같은 말을 다르게 적은 것은 상충이 아닙니다. 위에 다른 내용이 보이지 않고 '
                  '직접 발견한 것도 없으면 "상충 없음"을 누르세요.')


def _book(state):
    """현재 원고·자료와 맞는 근거 후보 묶음. 낡았거나 이전 방식이면 None."""
    book = state.get('evidence_candidates')
    _, count = selected_pairs(state)
    if not book or count is None or book.get('method') != CURRENT_METHOD:
        return None
    return book


def _options(sentence, selected, sources):
    """문장 한 줄에서 비교할 수 있는 원문 구절. (option_id, 표시명, 발췌, 종류, source_id)."""
    registered = list(sources.values())
    rows = []
    linked = [c for c in sentence['candidates']
              if c.get('classification', {}).get('status', 'related') == 'related'
              and check_source_link(c, registered)['status'] == 'linked']
    linked.sort(key=lambda c: c['candidate_id'] != selected)
    for number, candidate in enumerate(linked, 1):
        label = '앱이 고른 근거' if candidate['candidate_id'] == selected else f'후보 {number}'
        rows.append((candidate['candidate_id'], label, candidate['excerpt'], 'candidate', candidate['source_id']))
    review = [c for c in sentence.get('review_candidates', ()) if c['source_id'] in sources]
    for number, candidate in enumerate(review, 1):
        rows.append((candidate['candidate_id'], f'동일성 확인 필요 구절 {number}', candidate['excerpt'], 'review',
                     candidate['source_id']))
    for sid in sources:
        rows.append((FULL_PREFIX + sid, '원문 전체에서 직접 확인', '', 'full', sid))
    return rows


ISSUE_ITEMS = ('source', 'numbers', 'dates', 'scope')


def row_findings(text, issues):
    """앱이 이 문장에서 감지한 의심 사항(수치 불일치, AI 비교 의견 등). 판정 전 사람에게 보여 줄 문구.

    같은 의심 사항이 여러 항목에 걸리면 한 번만 세고 관련 항목을 함께 적는다."""
    grouped = {}
    for item in ISSUE_ITEMS:
        for finding in (issues or {}).get(item, ()):
            if finding.claim == text and finding.message:
                message = finding.message
                if message.startswith(OTHER_PASSAGE) and finding.excerpt:
                    # 판정은 이 문구를 함께 보관한다. 어느 구절인지 적지 않으면 다른 구절에 온 새 의심이 이미 본 것과 같아 보인다.
                    message += f' · 「{finding.source}」 ' + ' '.join(finding.excerpt.split())
                grouped.setdefault(message, []).append(ITEMS[item])
    return tuple(sorted(message + ' (관련 항목: ' + ', '.join(dict.fromkeys(items)) + ')'
                        for message, items in grouped.items()))


def current_issues(state, local=None, meaning=None):
    """지금 상태로 다시 계산한 앱 의심 사항. 화면이 쓴 AI 검토 결과(local, meaning)가 지금과 다르면 None.

    판정·완료 때 화면이 넘겨준 목록을 믿지 않고 여기서 다시 계산한다(고급 화면 apply_quick_check와 같은 규칙)."""
    if state.get('semantic_review') != local or state.get('semantic_result') != meaning:
        return None
    pairs, count = selected_pairs(state)
    return comparison_coverage(state, pairs, count, local, meaning)[3]


def failed_items(session):
    """AI 검토 실패 등으로 독립 수동 검토가 필요한데 아직 직접 기록이 없는 항목."""
    return [item for item in ITEMS if item in session.pending_items
            and not ((review := session.reviews.get(item)) and review.outcome == 'manual' and review.basis.strip())]


def _set_aside(state, book):
    """해설·안내로 확인해 대조에서 뺀 문장의 위치. AI가 모순·조건 누락을 의심한 문장은 빼지 않고 문장 줄로 보여 준다."""
    doubted = doubted_texts(state)
    return {s['start'] for s in book['sentences'] if s['text'] not in doubted
            and sentence_scope(state, s['start'], s['text'])[0] in ('transition', 'commentary')}


def fact_rows(state, issues=None):
    """검증 범위(사실·판단 불확실) 문장. 해설 확인 후보는 따로 묶으므로 제외한다. 근거 묶음이 낡았으면 None.

    issues는 final_review.refresh_view 결과의 앱 의심 사항(coverage[3])이다."""
    book = _book(state)
    if book is None:
        return None
    sources = {row['source_id']: row for row in state.get('manual_sources', [])}
    eligible = {start for start, _ in commentary_candidates(state, spans(state.get('draft', '')))}
    aside, rows = _set_aside(state, book), []
    for number, sentence in enumerate(book['sentences'], 1):
        if sentence['start'] in aside or sentence['start'] in eligible:
            continue
        selected = book['selections'].get(sentence['sentence_id'], '')
        rows.append(dict(number=number, sentence=sentence, selected=selected,
                         options=_options(sentence, selected, sources),
                         findings=row_findings(sentence['text'], issues),
                         topics=comparison_topics(sentence['text']) & {'numbers', 'dates', 'scope'}))
    return rows


def default_option(row, sources=()):
    """처음 보여 줄 구절. 앱이 고른 근거가 없으면 같은 종류의 후보 중 확인할 말이 가장 많이 든 구절.

    후보가 없거나 확인할 말이 하나도 없는 후보뿐이면, 문장과 가장 가까운 구절이 있는 자료의 '원문 전체'를 고른다."""
    if not row['options']:
        return ''
    first, claim = row['options'][0], row['sentence']['text']
    if not sources or first[0] == row['selected']:
        return first[0]
    owners = {s['source_id']: s for s in sources}
    ranked = [(claim_points.coverage(claim, o[2], owners.get(o[4])), o[0]) for o in row['options']
              if o[3] == first[3] != 'full']
    best = max(ranked, key=lambda entry: entry[0], default=((0,), first[0]))
    if best[0][0]:
        return best[1]
    found = claim_points.compare(claim, '', sources).passages
    return FULL_PREFIX + found[0].source_id if found else best[1]


def option_warning(row, option_id):
    """앱이 감지한 차이(참고용). 판정은 사람이 한다."""
    option = next((o for o in row['options'] if o[0] == option_id), None)
    if option is None or option[3] == 'full':
        return ''
    kind, detail = compare_claim(row['sentence']['text'], option[2])
    if kind == 'different_values':
        return '앱이 값 차이를 감지했습니다 · ' + ' / '.join(f'{name} (원고 {left}, 원문 {right})'
                                                    for name, left, right in detail)
    if option[3] == 'review':
        return '같은 사업·제도인지 앱이 확정하지 못한 구절입니다. 원문 맥락을 직접 확인하세요.'
    return ''


def explained_count(state):
    book = _book(state)
    return len(_set_aside(state, book)) if book else 0


def _current(state, session):
    data = state.get(STATE)
    if not isinstance(data, dict) or data.get('epoch') != session.epoch:
        data = dict(epoch=session.epoch, sources={}, rows={}, conflicts='', conflicts_seen='', checks={})
        state[STATE] = data
    return data


def _session(state, epoch):
    session = synchronize(state)
    if session is None or session.epoch != epoch:
        return None
    return session


def set_source(state, epoch, source_id, checked):
    session = _session(state, epoch)
    sources = {row['source_id'] for row in state.get('manual_sources', [])}
    if session is None or source_id not in sources or type(checked) is not bool:
        return False
    data = _current(state, session)
    data['sources'] = {**data['sources'], source_id: checked}
    return True


def carry_over(state, previous_book, previous, edited_ids, previous_scope=None):
    """4단계에서 문장 하나를 고친 뒤, 바뀌지 않은 문장의 판정을 새 검수 세션으로 이어받는다. 이어받은 수를 돌려준다.

    이어받는 조건(모두): 판정이 있던 문장의 글자가 고친 뒤에도 같고 원고에 한 번만 나옴, 고친 문장의 바로 앞
    문장이나 고친 문장부터 같은 소제목 끝까지의 문장이 아님(문맥이 기대는 문장, inline_edit.recheck_indices),
    앱이 고른 근거가 같음. 판정 때 본 비교 구절과 앱 의심 사항이 지금과
    다르면 _valid_verdict가 그 판정을 무효로 본다(다시 판정). 출처 확인은 자료가 그대로라 이어받고,
    자료 간 상충·개인정보·원고 전체 읽음은 원고가 바뀌었으니 다시 받는다. 완료 기록에 이어받은 수를 남긴다.
    해설·안내 확인 같은 문장 범위 결정(previous_scope)은 판정보다 먼저 다시 기록한다. 그 기록이 검수 세션을
    바꾸므로 순서가 반대면 이어받은 판정이 지워진다."""
    from inline_edit import recheck_indices, unique_texts
    from review_scope import carry_scope
    carry_scope(state, previous_scope, previous_book, edited_ids)
    session = synchronize(state)
    book = _book(state)
    if session is None or book is None or not isinstance(previous, dict):
        return 0
    old = previous_book['sentences']
    near = recheck_indices(old, edited_ids)
    unique_old = unique_texts(old)
    fresh = unique_texts(book['sentences'])
    rows = {}
    for index, sentence in enumerate(old):
        verdict = previous.get('rows', {}).get(sentence['sentence_id'])
        target = fresh.get(sentence['text'])
        if (verdict is None or index in near or unique_old.get(sentence['text']) is not sentence
                or target is None):
            continue
        if previous_book['selections'].get(sentence['sentence_id'], '') != book['selections'].get(target['sentence_id'], ''):
            continue
        rows[target['sentence_id']] = tuple(verdict)
    sources = {row['source_id'] for row in state.get('manual_sources', [])}
    data = _current(state, session)
    data['rows'] = rows
    data['carried'] = sorted(rows)
    assisted = {s['text'] for s in old if s['sentence_id'] in previous.get('assisted', ())}
    data['assisted'] = sorted(s['sentence_id'] for s in book['sentences']
                              if s['sentence_id'] in rows and s['text'] in assisted)
    data['sources'] = {sid: value for sid, value in previous.get('sources', {}).items() if sid in sources}
    return len(rows)


def _forget_marks(data, sentence_id):
    for mark in ('carried', 'assisted'):
        data[mark] = [sid for sid in data.get(mark, ()) if sid != sentence_id]


def set_row(state, epoch, sentence_id, option_id, outcome, local=None, meaning=None):
    """판정과 함께 지금의 앱 의심 사항을 기록한다. 의심 사항이 바뀌면 판정은 무효가 된다."""
    session = _session(state, epoch)
    issues = current_issues(state, local, meaning)
    if session is None or issues is None or outcome not in (MATCH, FIX, None):
        return False
    row = next((r for r in fact_rows(state, issues) or () if r['sentence']['sentence_id'] == sentence_id), None)
    if row is None or option_id not in {o[0] for o in row['options']}:
        return False
    data = _current(state, session)
    _forget_marks(data, sentence_id)
    rows = dict(data['rows'])
    if outcome is None:
        rows.pop(sentence_id, None)
    else:
        rows[sentence_id] = (option_id, outcome, row['findings'])
        # 반려하면 판정은 비지만 '수정 필요'였다는 사실은 남긴다. AI 통과 묶음에 다시 들어가지 않게 한다(assisted_review).
        fixed = set(state.get(FIXED, ())) - {row['sentence']['text']}
        state[FIXED] = fixed | {row['sentence']['text']} if outcome == FIX else fixed
    data['rows'] = rows
    return True


def clear_row(state, epoch, sentence_id):
    """비교 구절을 바꾸면 그 줄의 판정을 지운다(다른 구절로 한 판정이 남지 않게)."""
    session = _session(state, epoch)
    if session is None:
        return False
    data = _current(state, session)
    _forget_marks(data, sentence_id)
    data['rows'] = {key: value for key, value in data['rows'].items() if key != sentence_id}
    return True


def judged_rows(data, rows):
    """지금도 유효한 판정만 {sentence_id: 판정}."""
    return {row['sentence']['sentence_id']: data['rows'][row['sentence']['sentence_id']] for row in rows
            if _valid_verdict(row, data['rows'].get(row['sentence']['sentence_id']))}


def accept_assisted(state, epoch, chosen, local=None, meaning=None, *, conflicts=False):
    """AI 통과 문장들을 한 번에 '일치'로 판정한다. chosen은 화면에 보인 {sentence_id: option_id}.

    conflicts면 자료 간 상충도 '상충 없음'으로 함께 판정한다. 통과 여부를 여기서 다시 계산해 화면에 보인 것과
    똑같을 때만 기록한다(하나라도 다르면 전부 기록하지 않음)."""
    from assisted_review import check
    session = _session(state, epoch)
    issues = current_issues(state, local, meaning)
    if session is None or issues is None or not chosen:
        return False
    data = _current(state, session)
    rows = fact_rows(state, issues) or []
    if check(state, rows, judged_rows(data, rows)).ready != chosen:
        return False
    if conflicts:
        pairs, count = selected_pairs(state)
        shown = comparison_coverage(state, pairs, count, local, meaning)[0]
        if (conflict_verdict(data, issues) or not ai_read_all(state, rows, judged_rows(data, rows))
                or not conflicts_clear(state, conflicts_now(state, shown, issues))):
            return False
        data.update(conflicts=NO_CONFLICT, conflicts_seen=conflict_stamp(issues), conflicts_assisted=True)
    findings = {row['sentence']['sentence_id']: row['findings'] for row in rows}
    for sid in chosen:
        _forget_marks(data, sid)
    data['rows'] = {**data['rows'], **{sid: (option, MATCH, findings[sid]) for sid, option in chosen.items()}}
    data['assisted'] = sorted({*data['assisted'], *chosen})
    return True


def undo_assisted(state, epoch):
    """한 번에 처리한 판정만 모두 지운다. 직접 누른 판정은 그대로 둔다."""
    session = _session(state, epoch)
    if session is None:
        return False
    data = _current(state, session)
    for sid in tuple(data.get('assisted', ())):
        data['rows'] = {key: value for key, value in data['rows'].items() if key != sid}
        _forget_marks(data, sid)
    if data.pop('conflicts_assisted', False):
        data.update(conflicts='', conflicts_seen='')
    return True


def doubt_match(state, epoch, sentence_id):
    """판정한 뒤에 AI가 그 문장을 확인 필요로 보았으면 '일치'를 지워 의심을 보고 다시 판정하게 한다."""
    session = _session(state, epoch)
    verdict = _current(state, session)['rows'].get(sentence_id) if session else None
    return bool(verdict and verdict[1] == MATCH) and clear_row(state, epoch, sentence_id)


def conflict_stamp(issues):
    """화면에 있는 자료 간 상충 의견 전체를 가리키는 값."""
    found = sorted({(f.message, f.claim, f.excerpt, f.source) for f in issues.get('conflicts', ())})
    return sha256(json.dumps(found, ensure_ascii=False).encode()).hexdigest()


def conflict_verdict(data, issues):
    """자료 간 상충 판정. 판정한 뒤 앱의 상충 의견이 달라졌으면 무효('')."""
    return data['conflicts'] if data['conflicts_seen'] == conflict_stamp(issues) else ''


def set_conflicts(state, epoch, outcome, local=None, meaning=None):
    """판정과 함께 그때 화면에 있던 상충 의견을 기록한다."""
    session = _session(state, epoch)
    issues = current_issues(state, local, meaning)
    if session is None or issues is None or outcome not in (NO_CONFLICT, CONFLICT, ''):
        return False
    _current(state, session).update(conflicts=outcome, conflicts_seen=conflict_stamp(issues), conflicts_assisted=False)
    return True


def set_check(state, epoch, item, checked):
    session = _session(state, epoch)
    if session is None or item not in ('privacy', 'draft') or type(checked) is not bool:
        return False
    data = _current(state, session)
    data['checks'] = {**data['checks'], item: checked}
    return True


def _valid_verdict(row, verdict):
    """판정한 구절이 아직 선택지에 있고, 판정 때 본 앱 의심 사항이 지금과 같을 때만 유효."""
    return (isinstance(verdict, (tuple, list)) and len(verdict) == 3
            and verdict[0] in {o[0] for o in row['options']} and tuple(verdict[2]) == row['findings'])


def progress(state, session, issues):
    """(남은 일 목록, 수정 필요 문장 행, 판정 값). 남은 일이 없어야 완료 버튼이 켜진다."""
    data = _current(state, session)
    rows = fact_rows(state, issues)
    todo = []
    if not state.get('draft', '').strip():
        todo.append('원고가 비어 있습니다.')
    sources = state.get('manual_sources', [])
    if not sources:
        todo.append('등록 원문이 없습니다.')
    if rows is None:
        todo.append('② "근거 다시 연결"을 먼저 누르세요.')
        rows = []
    unchecked = [s for s in sources if data['sources'].get(s['source_id']) is not True]
    if unchecked:
        todo.append(f'① 출처 확인 {len(unchecked)}건')
    eligible = commentary_candidates(state, spans(state.get('draft', ''))) if _book(state) else []
    if eligible:
        todo.append(f'② 먼저 할 일(사실 주장이 없는 문장) {len(eligible)}건')
    judged = judged_rows(data, rows)
    missing = len(rows) - len(judged)
    if missing:
        todo.append(f'② 문장 대조 {missing}건')
    failed = failed_items(session)
    if failed:
        todo.append('AI 검토 실패 항목 직접 검토 필요(고급 화면) · ' + ', '.join(ITEMS[item] for item in failed))
    if not conflict_verdict(data, issues):
        todo.append('② 자료 간 상충 확인')
    for item in ('privacy', 'draft'):
        if data['checks'].get(item) is not True:
            todo.append('③ ' + ITEMS[item].removesuffix(' 확인') + ' 확인')
    blocked = [ITEMS[item] for item, review in session.reviews.items() if review.outcome == 'issue']
    if blocked:
        todo.append('기존 오류 기록 철회 필요(고급 화면 상세 확인) · ' + ', '.join(blocked))
    fixes = [row for row in rows if judged.get(row['sentence']['sentence_id'], ('', ''))[1] == FIX]
    return todo, fixes, judged


COMPARED_UNITS = frozenset(('money', 'date', 'year', '%', '%p', '명', '가구', '세대', '세', '개월', '년', '일', '주', '시간'))
SAME_TOPIC = 0.45  # 숫자를 뺀 글자가 이만큼 겹치면 같은 대상으로 보고 두 구절을 바로 펼친다. 못 미쳐도 한 줄로는 늘 보인다


def _other_values(text, against):
    """text에 있는 값 중 against에 같은 종류의 값은 있지만 같은 값은 없는 것."""
    def same(left, right):
        if left.unit == right.unit == 'date':
            return left.value[0] == right.value[0] and (left.value[1] == right.value[1] or None in (left.value[1], right.value[1]))
        return left.unit == right.unit and left.value == right.value

    others = claim_points.quantities(against)
    return [q for q in claim_points.quantities(text) if q.unit in COMPARED_UNITS and any(q.unit == o.unit for o in others)
            and not any(same(q, o) for o in others)]


def _opposite(first, second):
    """늘고 줄음·부정이 다르거나 이상·이하 같은 표현이 다름."""
    limits = lambda text: set(re.findall('이상|이하|미만|초과', text))
    return not direction_agrees(first, second) or not direction_agrees(second, first) or bool(
        limits(first) and limits(second) and limits(first) != limits(second))


def _disagree(first, second):
    """두 글이 다르게 말할 수 있는 표시가 있는지: 같은 종류의 값(금액·날짜·비율 등)이 다름, 늘고 줄음·부정, 이상·이하 같은 표현."""
    return bool(_other_values(first, second) or _other_values(second, first) or _opposite(first, second))


def _clearly_disagree(first, second):
    """같은 대상으로 보이고, 양쪽에 서로 없는 값이 있거나 방향이 반대인지. 펼쳐 보일지만 정한다."""
    plain = lambda text: re.sub(r'\d[\d,.]*', ' ', claim_core(text))
    same_topic = max(coverage(plain(first), plain(second)), coverage(plain(second), plain(first))) >= SAME_TOPIC
    left, right = _other_values(first, second), _other_values(second, first)
    return same_topic and (bool({q.unit for q in left} & {q.unit for q in right}) or _opposite(first, second))


def _difference(first, second):
    """한 줄에 적을 다른 점: second에만 있는 값. 없으면 무엇이 다른지."""
    values = list(dict.fromkeys(q.text for q in _other_values(second, first)))
    if values:
        return values
    return ['값이 일부만 있음'] if _other_values(first, second) else ['늘고 줄음·부정·이상/이하 표현이 다름']


# pairs: 펼쳐 보일 두 구절 [((이름, 글), (이름, 글))] / lines: 다른 표시는 있지만 다른 대상이거나 한쪽이 덜 말한 것 같은 구절
# [((이름, 글), [(이름, 글)])], 앞 구절마다 한 줄로 늘 보인다 / notes: 그 밖의 의심 [(문구, [(원고, 구절, 자료명)])]
# unsure: 같은 대상인지 모르거나 말만 다르고 _disagree의 표시는 없는 구절 [(자료명, 구절)], 접어서 보인다
# settled: AI가 같은 내용이거나 다른 이야기라고 본 짝 [(왼쪽, 오른쪽)], 접어서 보인다
# asked: AI가 아직 보지 않은 구절 [(근거 묶음의 문장, 구절 후보)]
ConflictView = namedtuple('ConflictView', 'pairs lines notes unsure settled asked')
AI_CONFLICT = 'AI가 근거로 쓴 자료끼리 내용이 다를 수 있다고 했습니다.'


def _ai_answer(seen, sentence, candidate):
    """상충 의심 구절에 대한 AI 의견: 'same'(같은 내용), 'other'(다른 이야기), 'doubt'(다르게 말하거나 판단 못 함), 아직 없으면 ''.

    AI가 같은 내용이라고 해도 문장의 값이 그 구절의 값과 다르거나 반대로 말하면 믿지 않는다."""
    opinion = seen.get((sentence['sentence_id'], candidate['candidate_id']))
    if opinion is None:
        return ''
    if opinion['outcome'] == 'insufficient_evidence':
        return 'other'
    claim, excerpt = claim_core(sentence['text']), candidate['excerpt']
    same = opinion['outcome'] == 'supports_in_context' and not _other_values(claim, excerpt) and not _says_opposite(claim, claim, excerpt)
    return 'same' if same else 'doubt'


def _says_opposite(claim, first, second):
    """이 문장이 다루는 토막끼리 늘고 줄음·부정·이상과 이하가 반대인지."""
    from assisted_review import closest_parts
    plain = lambda text: re.sub('오늘|하늘', '', text)
    return any(_opposite(plain(a), plain(b)) for a in closest_parts(claim, first) for b in closest_parts(claim, second))


def _other_source_denies(state, seen):
    """AI가 문장과 다르게 말한다고 본 구절 중, 문장이 근거로 삼은 자료가 아닌 다른 자료의 것. [(문장, 고른 근거 또는 None, 구절 후보)]"""
    chosen = {sentence['sentence_id']: candidate for sentence, candidate in selected_pairs(state)[0]}
    found = []
    for row in (state.get('evidence_candidates') or {}).get('sentences', ()):
        mine = chosen.get(row['sentence_id'])
        own = cited_sources(row['text']) or ({mine['source_id'].casefold()} if mine else set())
        for candidate in (*row.get('candidates', ()), *row.get('review_candidates', ())):
            opinion = seen.get((row['sentence_id'], candidate['candidate_id']))
            if opinion and opinion['outcome'] == 'contradicts_in_context' and own != {candidate['source_id'].casefold()}:
                found.append((row, mine if mine and mine['source_id'] != candidate['source_id'] else None, candidate))
    return found


def conflict_view(state, shown, issues, seen=None, reported=()):
    """'자료 간 상충' 칸에 보일 것(ConflictView). 판정은 바꾸지 않는다.

    seen은 AI의 구절별 의견(subscription_review.passage_opinions), reported는 AI가 자료 간 차이를 의심한 문장 ID.
    AI나 로컬 검토가 자료 간 충돌을 의심했으면 두 자료의 짝은 하나도 접지 않는다."""
    seen = seen or {}
    chosen = {sentence['text']: candidate for sentence, candidate in selected_pairs(state)[0]}
    titles = [source['title'] for source in state.get('manual_sources', [])]
    open_question = {}
    for row in (state.get('evidence_candidates') or {}).get('sentences', ()):
        for candidate in row.get('review_candidates', ()):
            open_question.setdefault((row['text'], candidate['excerpt'], candidate['classification']['reason']), (row, candidate))
    pairs, lines, notes, unsure, settled, asked = [], {}, {}, [], [], {}

    def add(found, item):
        if item not in found:
            found.append(item)

    def answer(sentence, *candidates, ask):
        answers = [_ai_answer(seen, sentence, candidate) for candidate in candidates]
        for candidate, given in zip(candidates, answers):
            if ask and not given and 'candidate_id' in candidate:
                asked[sentence['sentence_id'], candidate['candidate_id']] = sentence, candidate
        return next((given for given in ('doubt', '', 'other') if given in answers), 'same')

    def differs(left, right, given, claim):
        if given == 'same' and _says_opposite(claim, left[1], right[1]):
            given = 'doubt'  # AI가 같은 내용이라고 해도 두 구절이 반대로 말하면 사람이 본다
        if raised or given == 'doubt' or not given and _clearly_disagree(left[1], right[1]):
            add(pairs, (left, right))
        elif given:
            add(settled, (left, right))
        else:
            add(lines.setdefault(left, []), right)

    raised = [f for f in issues.get('conflicts', ()) if f.message != DIFFERENT_WORDS
              and (f.claim, f.excerpt, f.message) not in open_question]
    for sentence, left, right in shown.get('conflicts', ()):
        pair = (left['title'], left['excerpt']), (right['title'], right['excerpt'])
        differ = raised or _disagree(left['excerpt'], right['excerpt'])
        given = answer(sentence, left, right, ask=differ)  # 다른 점이 보이지 않는 구절까지 묻지는 않는다(하루 실행 횟수)
        if differ or given == 'doubt':
            differs(*pair, given, claim_core(sentence['text']))
        else:
            for passage in pair:
                add(unsure, passage)
    listed = {passage for pair in pairs for passage in pair} | {p for left, found in lines.items() for p in (left, *found)}
    for finding in issues.get('conflicts', ()):
        if finding.message == DIFFERENT_WORDS and shown.get('conflicts'):
            continue  # 그 짝은 위에서 넣었다
        passage = (finding.source, finding.excerpt)
        if (finding.claim, finding.excerpt, finding.message) in open_question:
            mine = chosen.get(finding.claim)
            sentence, candidate = open_question[finding.claim, finding.excerpt, finding.message]
            if (mine and mine['title'] == finding.source and titles.count(finding.source) == 1
                    or cited_sources(finding.claim) == {candidate.get('source_id', '').casefold()}):
                add(unsure, passage)  # 문장의 근거와 같은 자료라 '자료 간' 차이가 아니다. 문장별 대조에서 본다
                continue
            left = (mine['title'], mine['excerpt']) if mine else ('원고', finding.claim)
            differ = _disagree(left[1], finding.excerpt)
            given = answer(sentence, candidate, ask=differ)
            if given == 'doubt':
                add(pairs, (left, passage))
            elif passage not in listed and differ:
                differs(left, passage, given, claim_core(finding.claim))
            elif passage not in listed:
                add(unsure, passage)
            continue
        found = notes.setdefault(finding.message, [])
        if finding.claim and finding.excerpt and passage not in listed:
            add(found, (finding.claim, finding.excerpt, finding.source))
    for sentence, mine, candidate in _other_source_denies(state, seen):
        left, passage = (mine['title'], mine['excerpt']) if mine else ('원고', sentence['text']), (candidate['title'], candidate['excerpt'])
        add(pairs, (left, passage))
        unsure = [item for item in unsure if item != passage]
    if reported:
        notes.setdefault(AI_CONFLICT, [])
    return ConflictView(pairs, list(lines.items()), list(notes.items()), unsure, settled, list(asked.values()))


def conflicts_now(state, shown, issues):
    """지금 받은 구독 AI 의견까지 넣은 ConflictView."""
    import subscription_review
    return conflict_view(state, shown, issues, subscription_review.passage_opinions(state),
                         subscription_review.reported_conflicts(state))


def conflicts_clear(state, view):
    """AI 통과 문장과 함께 '상충 없음'으로 처리해도 되는지. AI가 의심 구절을 모두 보았고, AI도 앱도 남긴 의심이 없어야 한다."""
    import subscription_review
    return bool(subscription_review.passage_opinions(state)) and not (view.pairs or view.lines or view.notes or view.asked)


def ai_read_all(state, rows, judged):
    """AI가 보지 못했고 사람도 판정하지 않은 문장이 없는지. 남아 있으면 상충이 더 나올 수 있어 한 번에 처리하지 않는다."""
    import subscription_review
    provider = subscription_review.active_provider()
    read = subscription_review.opinions(state, provider)['items'] if provider else {}
    return all(row['sentence']['sentence_id'] in read or row['sentence']['sentence_id'] in judged for row in rows)


def doubt_conflicts(state, epoch):
    """한 번에 '상충 없음'으로 처리한 뒤 AI가 자료 간 차이를 찾았으면 그 판정을 지워 사람이 보게 한다. 직접 누른 판정은 그대로 둔다."""
    import subscription_review
    session = _session(state, epoch)
    data = _current(state, session) if session else {}
    if not data.get('conflicts_assisted') or not (
            subscription_review.reported_conflicts(state) or _other_source_denies(state, subscription_review.passage_opinions(state))):
        return False
    data.update(conflicts='', conflicts_seen='', conflicts_assisted=False)
    return True


def _render_conflicts(state, view, done=False, read_all=True):
    import streamlit as st

    sources = state.get('manual_sources', [])
    pairs, lines, notes, unsure, settled, _ = view
    text = lambda value: short_citations(value, (), sources)[0]
    if pairs:
        st.warning(f'서로 다르게 말할 수 있는 곳 {len(pairs)}곳입니다. 같은 대상인데 내용이 다르면 "상충 있음"을 누르세요.')
    for (left, first), (right, second) in pairs:
        render_pair(text(first), text(second), labels=(escape(_clip(left, 40)), escape(_clip(right, 40))))
    for message, found in notes:
        st.warning(message)
        for claim, excerpt, source in found:
            render_pair(text(claim), text(excerpt), labels=('원고', escape(_clip(source, 40)) or '원문'))
        if not found and not pairs and not lines:
            st.caption('함께 보여 줄 구절이 없습니다. 위 문장별 대조에서 본 내용으로 판단하세요.')
    if lines:
        st.markdown(f'아래 {len(lines)}줄은 값이나 표현이 다르지만, 앱이 보기에 **다른 대상이거나 한쪽이 덜 말한 곳**입니다. '
                    '앱의 짐작이 틀릴 수 있으니 훑어보고, 같은 대상을 다르게 말하면 "상충 있음"을 누르세요.')
    for (left, first), found in lines:
        words = list(dict.fromkeys(word for _, second in found for word in _difference(first, second)))
        shown_words = ' · '.join(words[:4]) + (f' 외 {len(words) - 4}개' if len(words) > 4 else '')
        with st.expander(escape(f'{_clip(claim_core(text(first)), 45)} ↔ {shown_words}')):
            st.markdown(f'**{escape(_clip(left, 40))}** · {highlighted(text(first))}')
            for source, second in found:
                st.markdown(f'**{escape(_clip(source, 40))}** · {highlighted(text(second))}')
    if not pairs and not lines and not notes:
        st.markdown('등록한 자료가 1건이라 서로 비교할 자료가 없습니다. "상충 없음"을 누르세요.' if len(sources) == 1 else
                    ('AI와 앱이' if read_all and conflicts_clear(state, view) else '앱이')
                    + ' 자료끼리 다르게 말하는 곳을 찾지 못했습니다.'
                    + ('' if done else ' 직접 본 것도 없으면 "상충 없음"을 누르세요.'))
    if settled:
        with st.expander(f'AI가 같은 내용이거나 다른 이야기로 본 곳 {len(settled)}곳'):
            for (left, first), (right, second) in settled:
                st.markdown(f'**{escape(_clip(left, 40))}** · {highlighted(text(first))}  \n'
                            f'**{escape(_clip(right, 40))}** · {highlighted(text(second))}')
    if unsure:
        with st.expander(f'비슷한 이야기를 하는 구절 {len(unsure)}개 (다른 값은 못 찾음)'):
            for source, excerpt in unsure:
                st.markdown(f'**{escape(_clip(source, 40))}** · {highlighted(excerpt)}')
    with st.expander('상충이 무엇인가요?'):
        st.caption(CONFLICT_GUIDE)


def _clip(text, size):
    text = ' '.join(text.split())
    return text if len(text) <= size else text[:size - 1] + '…'


def _source_name(state, source_id):
    source = next((s for s in state.get('manual_sources', []) if s['source_id'] == source_id), None)
    return _clip(source['title'], 24) if source else '자료'


def _line(state, row, verdict, carried=(), assisted=()):
    option = next(o for o in row['options'] if o[0] == verdict[0])
    where = (_source_name(state, option[4]) + (' 원문 전체' if option[3] == 'full' else
                                               ' ‘' + _clip(option[2], 30) + '’'))
    warned = f' (앱 경고 {len(verdict[2])}건 확인 후 판정)' if verdict[2] else ''
    kept = ' (문장 수정 전 판정 이어받음)' if row['sentence']['sentence_id'] in carried else ''
    helped = ' (AI 대조 후 한 번에 처리)' if row['sentence']['sentence_id'] in assisted else ''
    return f'문장 {row["number"]}: ' + ('일치' if verdict[1] == MATCH else '수정 필요') + warned + kept + helped + ' — ' + where


def _matched(rows, assisted):
    """일치 문장을 누가 어떻게 대조했는지. AI 대조 후 한 번에 처리한 문장을 사람이 대조한 것처럼 적지 않는다."""
    helped = sum(sid in assisted for sid in rows)
    if not helped:
        return f'{len(rows)}건 사람 대조 일치'
    return f'{len(rows)}건 일치(사람이 직접 대조 {len(rows) - helped}건, 구독 AI 대조 후 사람이 한 번에 처리 {helped}건)'


def _warned_note(rows, judged, carried=()):
    count = sum(bool(judged[sid][2]) for sid in rows)
    kept = sum(sid in carried for sid in rows)
    return ((f' · 앱 경고가 있던 문장 {count}건 포함' if count else '')
            + (f' · 문장 수정 전 판정 이어받음 {kept}건' if kept else ''))


def _basis(header, lines):
    text = header
    for line in lines:
        if len(text) + 1 + len(line) > MAX_BASIS:
            return text[:MAX_BASIS - 2] + ' …'
        text += '\n' + line
    return text


def commit(state, epoch, local=None, meaning=None):
    """사람이 누른 판정을 기존 최종 검수 기록으로 옮긴다. 성공하면 (True, 결과), 아니면 (False, 사유).

    local, meaning은 화면이 쓴 AI 검토 결과다. 앱 의심 사항은 여기서 다시 계산해 판정 때 본 것과 비교한다."""
    session = _session(state, epoch)
    if session is None:
        return False, '원고나 자료가 바뀌었습니다. 화면의 판정을 다시 확인하세요.'
    issues = current_issues(state, local, meaning)
    if issues is None:
        return False, 'AI 검토 결과가 바뀌었습니다. 화면의 경고를 다시 확인하세요.'
    todo, fixes, judged = progress(state, session, issues)
    if todo:
        return False, '남은 확인 · ' + ', '.join(todo)
    data = _current(state, session)
    rows = {row['sentence']['sentence_id']: row for row in fact_rows(state, issues)}
    sources = state.get('manual_sources', [])
    carried = set(data.get('carried', ())) & set(judged)
    assisted = set(data.get('assisted', ())) & set(judged)

    if fixes or data['conflicts'] == CONFLICT:
        records = {}
        if fixes:
            lines = [_line(state, row, judged[row['sentence']['sentence_id']], carried) + ' · ' + _clip(row['sentence']['text'], 40)
                     for row in fixes]
            basis = _basis(f'간편 검수 · 수정 필요 문장 {len(fixes)}건'
                           + _warned_note([row['sentence']['sentence_id'] for row in fixes], judged, carried), lines)
            for item in {'source'} | set().union(*(row['topics'] for row in fixes)):
                records[item] = basis
        if data['conflicts'] == CONFLICT:
            records['conflicts'] = '간편 검수 · 사람이 자료 간 상충이 있다고 판정했습니다.'
        for item, basis in records.items():
            apply_action(state, epoch, item, 'issue', basis)
        state.pop(STATE, None)
        return True, 'rejected'

    def about(item):
        return [sid for sid, row in rows.items() if item == 'source' or item in row['topics']]

    def lines_for(item):
        return [_line(state, rows[sid], judged[sid], carried, assisted) for sid in about(item)]

    def note_for(item):
        return _warned_note(about(item), judged, carried)

    count = len(rows)
    records = {
        'source': _basis(f'간편 검수 · 출처 {len(sources)}건 자료명·기관·발행일·링크 확인, 사실 문장 {_matched(rows, assisted)}'
                         + note_for('source'), lines_for('source')),
        'conflicts': f'간편 검수 · 자료 간 상충 없음으로 사람이 {"구독 AI 대조 후 한 번에 처리" if data.get("conflicts_assisted") else "판정"}'
                     f'(사실 문장 {count}건 대조 후). '
                     '앱이 비교하지 못한 자료 쌍은 미평가로 확인했습니다.',
    }
    for item in ('numbers', 'dates', 'scope'):
        lines = lines_for(item)
        records[item] = (_basis(f'간편 검수 · {ITEMS[item]} 관련 문장 {_matched(about(item), assisted)}' + note_for(item), lines)
                         if lines else
                         f'간편 검수 · 앱 분류상 {ITEMS[item]} 관련 문장 없음(사실 문장 {_matched(rows, assisted)})')
    assert set(records) == set(EVIDENCE_ITEMS)
    for item in session.pending_items:
        # AI 실패 항목은 고급 화면에서 사람이 직접 쓴 독립 검토 기록(progress가 확인)을 덮어쓰지 않는다.
        records.pop(item, None)
    for item, basis in records.items():
        if not apply_action(state, epoch, item, 'manual', basis):
            return False, ITEMS[item] + ' 기록에 실패했습니다. 고급 화면에서 상태를 확인하세요.'
    for item in ('privacy', 'draft'):
        if not apply_action(state, epoch, item, 'confirmed'):
            return False, ITEMS[item] + ' 기록에 실패했습니다. 고급 화면에서 상태를 확인하세요.'
    state.pop(STATE, None)
    return True, 'recorded'


POINTS_GUIDE = (
    '색이 칠해진 말부터 비교하세요. :green-background[초록]은 그 문장의 원문 구절에, :blue-background[파랑]은 원문의 다른 구절에 있는 말이고, '
    ':orange-background[주황]은 등록 원문에서 못 찾은 말입니다. 구절을 모두 합쳐 읽어 문장 전체가 뒷받침되면 "일치", 원문에 없는 대상·숫자·주장이 '
    '있으면 "수정 필요"를 누르세요.  \n'
    '앱은 낱말만 찾습니다. 색이 초록·파랑이어도 내용이 다를 수 있고, 주황이어도 원문에 다른 말로 적혀 있을 수 있습니다.')
POINT_LINES = (('here', '위 원문 구절에 있음'), ('listed', '아래 구절에 있음'), ('other', '원문의 다른 곳에 있음'),
               ('missing', '원문에서 못 찾음'))
ALL_FOUND = '못 찾은 말은 없습니다. 늘었는지 줄었는지, 예정인지 확정인지, 빠진 조건이 없는지 뜻을 확인하세요.'
COLOR_LEGEND = (':green-background[왼쪽 구절에 있는 말] :blue-background[원문의 다른 곳에 있는 말] :orange-background[원문에서 못 찾은 말]  \n'
                '색은 낱말을 찾은 결과일 뿐입니다. 판정은 뜻을 읽고 하세요.')
SAME_IDENTITY = '같은 사업·제도 이야기인지'


def _around(point, text, source):
    """구절에서 찾은 말 앞뒤만 짧게."""
    hit = claim_points.locate(point, text, claim_points._base_year(source or {}))
    start, end = max(0, hit[0] - 12), min(len(text), hit[1] + 34)
    return ('…' if start else '') + text[start:end].strip('◆◇■□●○▲△▶▷※☞ ') + ('…' if end < len(text) else '')


def check_line(comparison, sources, unsure_identity=False):
    """문장마다 펼치지 않고 보이는 '확인할 점' 한 줄. 이 구절에 없는 숫자·대상·이름을 먼저, 그런 말이 없으면 낱말을 적는다."""
    away = [f for f in comparison.findings if f.state != 'here']
    strong = [f for f in away if f.point.kind != 'word']
    away = strong or away
    lost = [f for f in away if f.state in ('missing', 'outside')]
    moved = [f for f in away if f.state in ('listed', 'other')]
    more = lambda found: f' 외 {len(found) - 3}개' if len(found) > 3 else ''
    parts = []
    if lost:
        parts.append(('원문에서 못 찾음: ' if strong else '같은 말을 못 찾은 낱말: ') + ', '.join(
            colored(f.point.text, f.state) + (f' ({escape(f.note)})' if f.note else '') for f in lost[:3]) + more(lost))
    if moved:
        first, quote = moved[0], moved[0].note
        if first.numbers:
            passage = comparison.passages[first.numbers[0] - 1]
            quote = _around(first.point, passage.text, next((s for s in sources if s['source_id'] == passage.source_id), None))
            quote = ('' if passage.cited else '인용하지 않은 자료 · ') + quote
        parts.append(f'원문의 다른 곳에 있음: {colored(first.point.text, first.state)} “{escape(quote)}”'
                     + ''.join(', ' + colored(f.point.text, f.state) for f in moved[1:3]) + more(moved))
    if strong or moved:
        return ' · '.join(parts)
    # 숫자·대상에 걸리는 것이 없을 때 그냥 넘기기 쉬우므로, 앱이 확정하지 못한 점을 여기서 알려 준다.
    clear = '찾은 말이 모두 이 구절에 있습니다.' if comparison.findings else '앱이 따로 짚을 말이 없습니다.'
    return ' · '.join(parts or [clear]) + (
        ' · ' if parts else ' ') + '뜻이 같은지' + (', ' + SAME_IDENTITY if unsure_identity else '') + ' 보세요.'


def short_citations(text, marks, sources):
    """화면에서만 긴 [자료 ID: …]를 ①의 번호인 [자료 1]로 줄인다. 색 자리(marks)도 함께 옮긴다. 원고는 바꾸지 않는다."""
    numbers = {s['source_id'].casefold(): str(n) for n, s in enumerate(sources, 1)}
    shown, cursor, moves = [], 0, []
    for match in MARKER.finditer(text):
        ids = [part.strip().casefold() for part in match[1].replace(';', ',').split(',') if part.strip()]
        if not ids or any(sid not in numbers for sid in ids):
            continue
        label = '[자료 ' + '·'.join(numbers[sid] for sid in ids) + ']'
        shown += [text[cursor:match.start()], label]
        cursor = match.end()
        moves.append((match.end(), len(label) - len(match[0])))
    shift = lambda position: position + sum(delta for end, delta in moves if end <= position)
    return ''.join(shown) + text[cursor:], [(shift(start), shift(end), state) for start, end, state in marks]


def point_lines(comparison):
    """확인할 말을 있는 곳별로 묶은 화면 문구. 숫자·대상을 낱말보다 먼저 적는다."""
    lines = []
    for state, label in POINT_LINES:
        found = [f for f in comparison.findings if f.state == state or (state == 'missing' and f.state == 'outside')]
        found.sort(key=lambda f: -claim_points.WEIGHT[f.point.kind])
        items = []
        for finding in found:
            details = [f'원문은 ‘{finding.original}’'] if finding.original else []
            if finding.numbers:
                details.insert(0, '구절 ' + '·'.join(map(str, finding.numbers)))
            if finding.note:
                details.append(finding.note)
            items.append(colored(finding.point.text, finding.state) + (' (' + escape(', '.join(details)) + ')' if details else ''))
        if items:
            lines.append(f'**{label}** · ' + ' · '.join(items))
    return lines


def _render_findings(row):
    """앱이 감지한 의심 사항. 판정 버튼을 누르기 전에 보여야 하므로 접지 않는다."""
    import streamlit as st

    if row['findings']:
        st.error(f'앱이 감지한 의심 사항 {len(row["findings"])}건 · 따로 적지 않으면 앱이 고른 근거 기준입니다. '
                 '원문과 직접 대조한 뒤 판정하세요. 판정과 함께 이 경고를 확인했다고 기록됩니다.\n\n'
                 + '\n\n'.join('· ' + escape(text) for text in row['findings']))


def _render_points(state, comparison):
    """확인할 말이 원문 어디에 있는지와 함께 볼 원문 구절. 표시만 하며 판정·기록은 바꾸지 않는다."""
    import streamlit as st

    if comparison.findings:
        st.markdown('  \n'.join(point_lines(comparison)))
        if all(f.state in ('here', 'listed', 'other') for f in comparison.findings):
            st.caption(ALL_FOUND)
    sources = {s['source_id']: s for s in state.get('manual_sources', [])}
    for number, passage in enumerate(comparison.passages, 1):
        name = ' · ' + escape(_source_name(state, passage.source_id)) if len(sources) > 1 else ''
        st.markdown(f'**함께 볼 구절 {number}**{name}' + ('' if passage.cited else ' · 이 문장이 인용하지 않은 자료') + '  \n'
                    + marked(passage.text, claim_points.marks(comparison, passage.text, sources.get(passage.source_id))))


NO_SOURCE_ROW = '비교할 등록 원문이 없습니다. 왼쪽 메뉴 "2. 자료 모으기"에서 원문을 등록한 뒤 이 화면의 "근거 다시 연결"을 누르세요.'
NO_SOURCE_STEPS = (
    '등록 원문이 없어 문장별 대조와 "이 문장 고치기"를 할 수 없습니다. 아래 순서로 하세요.\n'
    '1. 왼쪽 메뉴 "2. 자료 모으기"에서 "자료 찾기" → "선택 자료 수집"으로 원문을 등록합니다. '
    '원문을 직접 붙여 넣을 때는 같은 화면의 "실제 자료 직접 등록"에서 "자료 등록"을 누릅니다.\n'
    '2. 원고가 없거나 원문 없이 만든 원고라면 왼쪽 메뉴 "3. 원고 만들기"에서 원고를 다시 만듭니다.\n'
    '3. 이 화면으로 돌아와 "근거 다시 연결"을 누르면 문장마다 "일치"·"수정 필요"·"이 문장 고치기"가 나옵니다.')
NO_DRAFT_STEPS = '원고가 비어 있습니다. 왼쪽 메뉴 "3. 원고 만들기"에서 원고를 만든 뒤 이 화면으로 돌아오세요.'
APPROVED_GUIDE = (
    '최종 검수를 마쳤습니다. 누른 판정은 검수 기록으로 옮겨져 아래 ①②③ 칸은 비어 보입니다. 다시 누르지 않아도 됩니다.\n'
    '원고나 자료를 바꾸면 처음부터 다시 검수합니다. 다음은 이 화면 아래쪽의 "게시용 원고 만들기"입니다.')


def missing_input_guide(state):
    """4단계 맨 위 안내. 등록 원문이 없거나 원고가 비었을 때 해야 할 순서를 알려 준다(표시만, 판정·기록 불변)."""
    if not state.get('manual_sources'):
        return NO_SOURCE_STEPS
    if not state.get('draft', '').strip():
        return NO_DRAFT_STEPS
    return ''


def _render_edit(state, row, verdict, edit):
    """문장 줄 아래 '이 문장 고치기' 칸. 저장하면 수정 이력이 남고 근거를 다시 연결한다(로컬)."""
    import streamlit as st
    import inline_edit
    from workspace_ui import action_button, widget_key

    sentence = row['sentence']
    book = state.get('evidence_candidates') or {}
    shown, marks = inline_edit.editable(sentence['text'])
    just_edited = state.get('simple_edit_last') == sentence['start']
    with st.expander('이 문장 고치기' + (' · 방금 고친 문장' if just_edited else ''),
                     expanded=bool(verdict and verdict[1] == FIX)):
        if marks:
            shown_marks = short_citations(' '.join(marks), (), state.get('manual_sources', []))[0]
            st.caption('인용 표기 ' + shown_marks + '는 저장할 때 같은 자리에 그대로 붙습니다. 본문만 고치세요.')
        key = widget_key(state, 'simple_edit_' + str(state.get('candidate_widget_epoch', '')) + '_' + sentence['sentence_id'])
        with st.form(key + '_form'):
            st.text_area('고칠 문장', value=shown, key=key)
            st.caption('저장하면 이전 원고가 수정 이력에 남고, 근거 연결과 로컬 점검을 다시 합니다(외부 호출 없음). '
                       '바뀌지 않은 문장의 판정은 이어받고, 바로 앞 문장과 이 문장부터 같은 소제목 끝까지는 다시 판정합니다.')
            action_button(st.form_submit_button, '수정 저장', on_click=edit,
                          args=(key, sentence['sentence_id'], book.get('context_revision', '')))


def _render_assisted(state, epoch, rows, judged, data, waiting_commentary, guard, local, meaning, conflicts):
    """AI 통과 문장 묶음과 남은 문장 수. (아래 목록에서 숨길 문장 ID, 문장별 직접 봐야 하는 이유)를 돌려준다."""
    import streamlit as st
    import assisted_review

    def accept(ready):
        if not accept_assisted(state, epoch, ready, local, meaning, conflicts=conflicts):
            state['simple_review_message'] = '그사이 원고나 AI 의견이 바뀌어 처리하지 않았습니다. 화면을 다시 확인하고 누르세요.'

    checked = assisted_review.check(state, rows, judged)
    hidden = assisted_review.render_passed(
        state, rows, judged, data.get('assisted', ()), checked, guard=guard, accept=accept,
        undo=lambda: undo_assisted(state, epoch), conflicts=conflicts, conflicts_done=bool(data.get('conflicts_assisted')),
        blocked=f'위의 "먼저 할 일"에서 "{COMMENTARY_LABEL}"를 누르면 여기에 한 번에 처리하는 버튼이 나옵니다.' if waiting_commentary else '')
    if hidden:
        rest = [row for row in rows if row['sentence']['sentence_id'] not in hidden]
        waiting = sum(row['sentence']['sentence_id'] not in judged for row in rest)
        st.markdown(f'**직접 볼 문장 {len(rest)}개**' + (f' · 아직 {waiting}개 남음' if waiting else ' · 모두 판정했습니다')
                    if rest else '**직접 볼 문장이 없습니다.**')
    return hidden, checked.notes


def render(state, prepared_view, local=None, meaning=None, *, root=None, edit=None, relink=None):
    """간편 화면. prepared_view는 final_review.refresh_view(state, local, meaning) 결과.

    edit(widget_key, sentence_id, context)는 문장 바로 고치기, relink()는 근거 다시 연결(둘 다 로컬) 콜백이다."""
    import streamlit as st
    from final_review import REASONS
    from workspace_ui import VISIT, action_button, guarded, widget_key
    import assisted_review
    import subscription_review

    st.subheader('최종 검수(간편)')
    guide = missing_input_guide(state)
    if guide:
        st.warning(guide)
    if prepared_view is None:
        st.warning('복구 확인이 끝나지 않아 검수할 수 없습니다.')
        return
    session, _, _, _, status, _ = prepared_view
    epoch = session.epoch
    data = _current(state, session)
    status_label = {'approved': '검수 완료', 'hold': '보류', 'rejected': '반려'}[status]
    st.write('최종 검수 상태: ' + status_label)
    st.caption('모든 판정은 직접 누른 버튼으로만 기록됩니다. 원고·자료·근거 선택이 바뀌면 판정이 초기화됩니다. '
               '세부 기록은 "최종 검수(고급)" 화면에서 볼 수 있습니다.')
    if status == 'approved':
        st.success(APPROVED_GUIDE)
    if status == 'rejected':
        reasons = [ITEMS[item] + ' · ' + review.basis for item, review in session.reviews.items()
                   if review.outcome == 'issue']
        st.error('수정이 필요하다고 기록했습니다. 원고를 고친 뒤 다시 검수하세요.\n' + '\n'.join(reasons))
    if state.get('simple_review_message'):
        st.warning(state.pop('simple_review_message'))
    for key, show in (('simple_edit_notice', st.success), ('simple_edit_warning', st.warning),
                      ('simple_edit_error', st.error)):
        if state.get(key):
            show(state.pop(key))
    issues = prepared_view[3][3]
    failed = failed_items(session)
    if failed:
        st.error('AI 검토가 실패했거나 결과가 불확실한 항목이 있습니다 · ' + ', '.join(ITEMS[item] for item in failed)
                 + '\n"최종 검수(고급)" 화면에서 이 항목을 원문으로 직접 검토하고 근거를 적어 기록해야 '
                 '간편 화면에서 완료할 수 있습니다.')

    def guard(callback, *args):
        return guarded(state, state.get(VISIT), callback, args)

    sources = state.get('manual_sources', [])
    with st.container(border=True):
        st.markdown('### ① 출처 확인')
        st.caption('자료마다 자료명·기관·발행일을 원문 링크에서 확인한 뒤 체크하세요.')
        for number, source in enumerate(sources, 1):
            sid = source['source_id']
            cols = st.columns([6, 2, 2])
            cols[0].markdown(f"**{number}. {source['title']}**  \n"
                             f"{source.get('publisher') or '기관 미입력'} · {source.get('published_at') or '발행일 미입력'}")
            if source.get('url'):
                cols[1].link_button('원문 링크', source['url'])
            else:
                cols[1].caption('링크 없음')
            key = widget_key(state, f'simple_source_{epoch}_{sid}')
            cols[2].checkbox('확인', value=data['sources'].get(sid) is True, key=key,
                             on_change=guard(lambda sid=sid, key=key: set_source(state, epoch, sid, state.get(key))))
        if not sources:
            st.warning(REASONS['missing_source'])

    rows = fact_rows(state, issues)
    view = conflicts_now(state, prepared_view[3][0], issues)
    decided = bool(conflict_verdict(data, issues))
    with st.container(border=True):
        st.markdown('### ② 문장별 대조')
        eligible = commentary_candidates(state, spans(state.get('draft', ''))) if rows is not None else []
        explained = explained_count(state)
        if eligible:
            from review_scope import confirm_commentary
            with st.container(border=True):
                st.markdown(f'**먼저 할 일** · 아래 {len(eligible)}문장이 느낌·의견·마무리 말인지 읽어 주세요. 사실 주장이 없으면 원문과 대조하지 않아도 됩니다.')
                for _, text in eligible:
                    st.text('· ' + text)
                action_button(st.button, COMMENTARY_LABEL, key='simple_commentary_' + epoch, type='primary',
                              on_click=confirm_commentary, args=(state, [start for start, _ in eligible]))
                st.caption('사실 주장이 섞여 있으면 누르지 말고 "3. 원고 만들기"에서 그 문장에 출처를 붙이거나 문장을 지우세요. '
                           '이미 누른 "일치" 판정이 있으면 이 버튼을 누를 때 초기화됩니다.')
        if explained:
            st.caption(f'해설·안내로 확인된 문장 {explained}개는 대조에서 제외했습니다.')
        if rows is None:
            st.info('원고나 자료가 바뀌어 문장별 근거 연결을 다시 해야 합니다. 아래 버튼은 이 PC 안에서만 계산합니다'
                    '(외부 호출 없음). 3. 원고 만들기 화면에서 원고를 직접 고친 경우에도 이 버튼을 누르세요.')
            if relink is not None:
                action_button(st.button, '근거 다시 연결', key='simple_relink', type='primary', on_click=relink)
            rows = []
        judged = judged_rows(data, rows)  # 판정 뒤 앱 의심 사항이 바뀌었으면 빠지고 다시 판정한다
        hidden, notes = set(), {}
        if rows and sources and status != 'approved':
            # 구독 AI가 켜졌을 때만 보인다. AI 통과 문장은 묶어서 처리하고 아래에는 직접 볼 문장만 남긴다.
            # 검수를 마치면 임시 판정이 비므로, 다 끝난 문장을 다시 맡기거나 처리하라고 보이지 않게 뺀다.
            running = subscription_review.render_panel(
                state, rows, {*judged, *assisted_review.fixed_ids(state, rows)}, root, guard=guard,
                forget=lambda sid: doubt_match(state, epoch, sid), asked=() if decided else view.asked)
            view = conflicts_now(state, prepared_view[3][0], issues)  # 방금 받은 AI 의견까지
            if doubt_conflicts(state, epoch):
                decided = False
                st.warning('AI가 자료끼리 다르게 말하는 곳을 새로 찾아 "상충 없음" 처리를 취소했습니다. 아래 "자료 간 상충"을 보고 직접 정하세요.')
            if running:
                hidden = {row['sentence']['sentence_id'] for row in rows}
                st.caption('대조가 끝나면 이 자리에 직접 볼 문장만 나옵니다.')
            else:
                judged = judged_rows(data, rows)  # 방금 받은 AI 의견 때문에 '일치'가 지워졌을 수 있다
                hidden, notes = _render_assisted(state, epoch, rows, judged, data, bool(eligible), guard, local, meaning,
                                                 not decided and ai_read_all(state, rows, judged) and conflicts_clear(state, view))
        if sources and len(hidden) < len(rows):
            st.markdown(COLOR_LEGEND)
            with st.expander('색과 판정 기준 설명'):
                st.markdown(POINTS_GUIDE)
        for row in rows:
            sid = row['sentence']['sentence_id']
            if sid in hidden:
                continue
            verdict = judged.get(sid)
            with st.container(border=True):
                labels = {o[0]: f'{o[1]} · {_source_name(state, o[4])}' for o in row['options']}
                choice_key = widget_key(state, f'simple_option_{epoch}_{sid}')
                current = verdict[0] if verdict and verdict[0] in labels else state.get(choice_key, default_option(row, sources))
                if current not in labels:
                    current = default_option(row, sources)
                ids = list(labels)
                heading = f'문장 {row["number"]}'
                if not ids:
                    st.markdown(f'**{heading}**')
                    _render_findings(row)
                    st.text(row['sentence']['text'])
                    st.warning(NO_SOURCE_ROW)
                    continue
                # 늘 보이는 것은 구절 한 쌍·확인할 점 한 줄·버튼뿐이고, 구절 바꾸기와 낱말 목록은 접어 둔다.
                pair = st.container()
                line = st.container(horizontal=True, vertical_alignment='center')  # 좁은 창에서 버튼 글자가 잘리지 않게
                folded = st.container(horizontal=True, key='simple_fold_' + sid)  # 좁은 창에서는 위아래로 놓인다(ui_style)
                detail = folded.expander('자세히 보기')
                chosen = detail.selectbox('비교할 원문 구절', ids, index=ids.index(current), format_func=labels.get,
                                          key=choice_key, on_change=guard(clear_row, state, epoch, sid))
                option = next(o for o in row['options'] if o[0] == chosen)
                source = next((s for s in sources if s['source_id'] == option[4]), None)
                claim, excerpt, excerpt_label = row['sentence']['text'], option[2], PAIR_LABELS[1]
                if option[3] == 'full':  # 고른 후보가 없으면 그 자료에서 가장 가까운 구절을 대신 보여 준다
                    found = claim_points.compare(claim, '', [source]).passages if source else ()
                    excerpt, excerpt_label = found[0].text if found else '', '원문에서 찾은 구절'
                comparison = claim_points.compare(claim, excerpt, sources)
                shown, marks = short_citations(claim, claim_points.claim_marks(comparison), sources)
                warning = option_warning(row, chosen)
                with pair:
                    render_pair(shown, excerpt or '(비슷한 구절을 찾지 못했습니다. 아래 "원문 전체에서 찾아보기"에서 확인하세요.)',
                                labels=(PAIR_LABELS[0], f'{heading} · {excerpt_label}'), source_first=True, claim_marks=marks,
                                excerpt_marks=claim_points.marks(comparison, excerpt, source) if excerpt else ())
                    _render_findings(row)
                    if warning and option[3] != 'review':
                        st.warning(warning)
                    if sid in notes:
                        st.warning(notes[sid].title)
                        if notes[sid].detail:
                            st.text(notes[sid].detail)  # AI가 쓴 글이라 꾸밈·링크로 바뀌지 않게 그대로 보인다
                    st.markdown('**확인할 점** · ' + check_line(comparison, sources, option[3] == 'review'))
                with detail:
                    _render_points(state, comparison)
                    if warning and option[3] == 'review':
                        st.caption(warning)
                line.button('일치', key=widget_key(state, f'simple_match_{epoch}_{sid}'),
                            type='primary' if verdict and verdict[1] == MATCH else 'secondary',
                            on_click=guard(set_row, state, epoch, sid, chosen, MATCH, local, meaning))
                line.button('수정 필요', key=widget_key(state, f'simple_fix_{epoch}_{sid}'),
                            type='primary' if verdict and verdict[1] == FIX else 'secondary',
                            on_click=guard(set_row, state, epoch, sid, chosen, FIX, local, meaning))
                if verdict:
                    kept = ((' · 문장 수정 전 판정 이어받음' if sid in data.get('carried', ()) else '')
                            + (' · AI 대조 후 한 번에 처리' if sid in data.get('assisted', ()) else ''))
                    line.caption('판정 · ' + ('일치' if verdict[1] == MATCH else '수정 필요') + kept)
                if edit is not None:
                    with folded:
                        _render_edit(state, row, verdict, edit)
        if sources:
            with st.expander('원문 전체에서 찾아보기'):
                names = {s['source_id']: f"{n}. {s['title']}" for n, s in enumerate(sources, 1)}
                shown = st.selectbox('등록 원문', list(names), format_func=names.get,
                                     key=widget_key(state, f'simple_full_source_{epoch}'))
                st.text(next(s['text'] for s in sources if s['source_id'] == shown))
        st.markdown('**자료 간 상충**' + (' · AI 대조 후 "상충 없음"으로 처리했습니다' if data.get('conflicts_assisted') and decided else ''))
        _render_conflicts(state, view, bool(decided), ai_read_all(state, rows, judged))
        conflicts = conflict_verdict(data, issues)
        line = st.container(horizontal=True)
        line.button('상충 없음', key=widget_key(state, f'simple_noconflict_{epoch}'),
                    type='primary' if conflicts == NO_CONFLICT else 'secondary',
                    on_click=guard(set_conflicts, state, epoch, NO_CONFLICT, local, meaning))
        line.button('상충 있음', key=widget_key(state, f'simple_conflict_{epoch}'),
                    type='primary' if conflicts == CONFLICT else 'secondary',
                    on_click=guard(set_conflicts, state, epoch, CONFLICT, local, meaning))

    with st.container(border=True):
        st.markdown('### ③ 마무리')
        title, draft = state.get('draft_title', ''), state.get('draft', '')
        found = privacy_findings(title, draft)
        if found:
            st.warning(f'개인정보 의심 구절 {len(found)}건')
            for where, start, label, text in found[:20]:
                st.text(f'{where} {start + 1}자부터 · {label} · {text}')
        else:
            st.caption('연락처·주민번호 등 검사한 형식에서는 의심 구절이 없습니다. 이름·주소 등은 직접 확인하세요.')
        with st.expander('최종 원고 전체 보기'):
            st.text('제목 · ' + (title or '제목 없음'))
            st.text(draft)
        for item, label in (('privacy', '개인정보가 없음을 확인했습니다.'), ('draft', '제목과 본문 전체를 읽었습니다.')):
            key = widget_key(state, f'simple_check_{epoch}_{item}')
            st.checkbox(label, value=data['checks'].get(item) is True, key=key,
                        on_change=guard(lambda item=item, key=key: set_check(state, epoch, item, state.get(key))))
        todo, fixes, _ = progress(state, session, issues)
        if todo and status != 'approved':  # 완료 뒤에는 임시 판정이 비어 있어 남은 일처럼 보인다
            st.caption('남은 확인 · ' + ', '.join(todo))
        rejecting = bool(fixes) or conflicts == CONFLICT
        label = '수정 필요로 기록(반려)' if rejecting else '최종 검수 완료'

        def finish():
            ok, result = commit(state, epoch, local, meaning)
            if not ok:
                state['simple_review_message'] = result

        action_button(st.button, label, key='simple_finish_' + epoch, type='primary',
                      disabled=bool(todo) or status == 'approved', on_click=finish)
    return status_label
