"""Editorial review of the current work. No publication or transfer authority.

It lives in the session; final_review_record keeps the judgments in the work file."""
from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
from uuid import uuid4

from claim_review import check_source_link
from document_state import evidence_revision
from evidence_candidates import CURRENT_METHOD
from review_scope import STATE as SCOPE_STATE, sentence_scope, synchronize_scope
from manual_sources import revision as source_revision
from recovery_restore import restore_incomplete
from workspace_ui import action_button, bind, guarded, widget_key, VISIT
from review_comparison import (KINDS, auto_pairs, card_evidence, comparison_topics, render_pair, selected_pairs)
from final_review_display import (PRIVACY_PATTERNS, basis_draft, compare_claim, comparison_rows,
                                  comparison_table, privacy_findings)
from source_provenance import lookup_provenance


ITEMS = {
    'source': '출처·원문', 'numbers': '금액·수치', 'dates': '날짜·기간',
    'scope': '대상·조건', 'conflicts': '상충 정보', 'privacy': '개인정보',
    'draft': '최종 원고 확인',
}
EVIDENCE_ITEMS = frozenset(('source', 'numbers', 'dates', 'scope', 'conflicts'))
STATE = 'final_review_session'
ACK = 'final_single_source_ack'
DOUBTS = 'final_review_ai_doubts'  # {(sentence text, evidence IDs): outcome}
DIFFERENT_WORDS = '자료 간 발췌가 다릅니다. 같은 항목과 조건인지 확인하세요.'
FIXED = 'final_review_fixed_texts'  # sentences a person judged to need a correction, until a person says otherwise
BASIS_PREFIX = 'final_basis_'


@dataclass(frozen=True)
class ItemReview:
    outcome: str
    basis: str = ''


@dataclass(frozen=True)
class SemanticFailure:
    revision: str
    semantic_epoch: str
    stage: str
    event_id: str
    resolved: bool = False


@dataclass(frozen=True)
class ReviewSession:
    revision: str
    epoch: str
    reviews: dict = field(default_factory=dict)
    failed_items: frozenset = frozenset()
    observed_failure: SemanticFailure | None = None
    card_epochs: dict = field(default_factory=dict)
    scope_epoch: str = ''

    @property
    def pending_items(self):
        if self.observed_failure and not self.observed_failure.resolved:
            return self.failed_items | EVIDENCE_ITEMS
        return self.failed_items


def decide(reviews, *, failed_items=(), has_draft=True, has_source=True):
    """Return a status and stable reason codes for the current review inputs."""
    rejected = tuple(item for item in ITEMS if
                     (review := reviews.get(item)) and review.outcome == 'issue' and review.basis.strip())
    if rejected:
        return 'rejected', tuple(('confirmed_issue', item) for item in rejected)

    reasons = []
    if not has_draft:
        reasons.append(('missing_draft', None))
    if not has_source:
        reasons.append(('missing_source', 'source'))
    for item in ITEMS:
        review = reviews.get(item)
        if item in failed_items and not (review and review.outcome == 'manual' and review.basis.strip()):
            reasons.append(('ai_failure', item))
        elif not (review and (review.outcome == 'confirmed'
                              or (review.outcome == 'manual' and review.basis.strip()))):
            reasons.append(('unchecked', item))
    return ('hold', tuple(reasons)) if reasons else ('approved', ())


def review_revision(state):
    candidates = state.get('evidence_candidates') or {}
    documents = state.get('document_states')
    payload = [
        1, state.get('active_work_id'),
        [state.get(key, '') for key in ('topic', 'references', 'draft_title', 'draft')],
        source_revision(state.get('manual_sources', [])),
        evidence_revision(documents) if documents else None,
        candidates.get('context_revision'), candidates.get('method'),
        candidates.get('selections', {}), state.get('candidate_widget_epoch'),
    ]
    return sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def reset(state):
    state.pop(STATE, None)
    state.pop(SCOPE_STATE, None)
    state.pop(ACK, None)
    state.pop(DOUBTS, None)
    state.pop(FIXED, None)
    for key in tuple(state):
        if key.startswith(BASIS_PREFIX):
            state.pop(key, None)


def retained_reviews(session, affected):
    return {item: review for item, review in session.reviews.items()
            if item not in affected or review.outcome == 'issue'}


def synchronize(state):
    if restore_incomplete(state):
        reset(state)
        return None
    scope = synchronize_scope(state)
    revision = review_revision(state)
    session = state.get(STATE)
    previous_epoch = session.epoch if session else None
    if session is None or session.revision != revision:
        session = ReviewSession(revision, str(uuid4()), scope_epoch=scope.epoch)
    elif session.scope_epoch != scope.epoch:
        # Editorial scope must not clear an unresolved AI failure or an error
        # that a human confirmed against the same document.
        session = replace(session, scope_epoch=scope.epoch, epoch=str(uuid4()), card_epochs={},
                          reviews=retained_reviews(session, EVIDENCE_ITEMS))

    failure = state.get('semantic_failure')
    if (not isinstance(failure, SemanticFailure) or failure.revision != revision
            or failure.semantic_epoch != state.get('semantic_epoch')):
        state.pop('semantic_failure', None)
        failure = None
    if failure != session.observed_failure:
        if failure is not None and (session.observed_failure is None
                                    or session.observed_failure.event_id != failure.event_id):
            session = replace(session, reviews=retained_reviews(session, EVIDENCE_ITEMS),
                              epoch=str(uuid4()))
        session = replace(session, observed_failure=failure)
    if previous_epoch != session.epoch:
        state.pop(ACK, None)
        for key in tuple(state):
            if key.startswith(BASIS_PREFIX):
                state.pop(key, None)
    state[STATE] = session
    return session


def apply_action(state, epoch, item, outcome, basis=''):
    session = synchronize(state)
    if session is None or session.epoch != epoch or item not in ITEMS:
        return False
    if outcome == 'failed' and item in EVIDENCE_ITEMS:
        # Gemini evaluation is a separate CLI on this baseline. Users record an observed failure.
        state[STATE] = replace(session, reviews=retained_reviews(session, (item,)),
                               failed_items=session.failed_items | {item})
    elif outcome == 'clear':
        state[STATE] = replace(session, reviews={key: review for key, review in session.reviews.items()
                                                 if key != item})
    elif outcome in ('confirmed', 'manual', 'issue'):
        previous = session.reviews.get(item)
        if previous and previous.outcome == 'issue' and outcome != 'issue':
            return False  # A finding must be explicitly withdrawn before recording a pass.
        basis = basis.strip()
        if outcome in ('manual', 'issue') and not basis:
            return False
        state[STATE] = replace(session, reviews={
            **session.reviews, item: ItemReview(outcome, basis if outcome != 'confirmed' else ''),
        })
    else:
        return False
    return True


OUTCOMES = {
    'manual': '원문으로 독립 검토 완료',
    'issue': '근거를 대조해 오류 또는 부적합을 확인함',
    'failed': '외부 Gemini 검토 실패 기록',
    'clear': '현재 항목의 확인 또는 오류 기록 철회',
}
REASONS = {
    'confirmed_issue': '확인된 오류 또는 부적합',
    'missing_draft': '원고가 비어 있음',
    'missing_source': '직접 확인할 등록 원문이 없음',
    'ai_failure': 'AI 검토 실패 또는 결과 불확실 — 독립 수동 검토 필요',
    'unchecked': '사람 확인 필요',
}


CARD_GUIDANCE = {
    'source': '등록 원문의 발행처·발행일과 원고의 근거 연결을 대조하세요.',
    'numbers': '금액·인원·비율과 단위·한도를 대조하세요.',
    'dates': '신청·지원 기간과 기준일을 대조하세요.',
    'scope': '대상·자격·조건·예외를 대조하세요.',
    'conflicts': '다른 자료나 원고 안에 서로 다른 설명이 있는지 확인하세요.',
    'privacy': '공유하면 안 되는 개인정보가 있는지 제목과 원고 전체를 직접 확인하세요.',
    'draft': '수정 사항을 포함한 현재 제목과 본문 전체를 확인하세요.',
}
KIND_ITEMS = {
    'amount': 'numbers', 'people': 'numbers', 'households': 'numbers', 'percent': 'numbers',
    'date': 'dates', 'year': 'dates', 'duration': 'dates', 'age': 'scope',
}
AI_LABELS = {
    'supports_in_context': '제공 문맥에서 뒷받침 가능',
    'omits_qualifications': '조건 누락 의심',
    'contradicts_in_context': '모순 의심',
    'insufficient_evidence': '근거 부족',
    'undetermined': '판단 불가',
}
OTHER_PASSAGE = 'AI 비교 의견(고른 근거가 아닌 원문 구절 기준) · '


@dataclass(frozen=True)
class ComparisonFinding:
    message: str
    claim: str = ''
    excerpt: str = ''
    source: str = ''


def pair_finding(message, sentence, candidate):
    return ComparisonFinding(message, sentence['text'], candidate['excerpt'], candidate['title'])


def _sentences(state):
    return (state.get('evidence_candidates') or {}).get('sentences', ())


def _result_opinions(meaning):
    if not meaning:
        return {}
    result = meaning['ai_result']
    opinions = {(row['sentence_id'], (row['candidate_id'],)): row['outcome'] for row in result['assessments']}
    for row in result['source_relations']:
        pair = tuple(sorted((row['left_candidate_id'], row['right_candidate_id'])))
        opinions[row['sentence_id'], pair] = row['content_relation']
    return opinions


def ai_opinions(state, meaning=None):
    """{(sentence ID, evidence IDs): outcome} of the AI comparison in hand and of the doubts earlier ones raised.

    One evidence ID is an opinion on the sentence, two are an opinion on how the two sources relate."""
    opinions = _result_opinions(meaning)
    for row in _sentences(state):
        for (text, evidence), outcome in (state.get(DOUBTS) or {}).items():
            if text == row['text']:
                opinions.setdefault((row['sentence_id'], evidence), outcome)
    return opinions


def remember_doubts(state, meaning):
    """Keep the doubts of an AI comparison with the sentence and the evidence they are about.

    The result itself disappears with the next request, a save under a new work ID, a sentence edit or a reload.
    A judgment made before the doubt would then count again as if nothing had been raised. A newer opinion on the
    same evidence replaces the doubt."""
    if not meaning:
        return
    reviewed = (state.get('semantic_review') or {}).get('sentences', ())  # the evidence book may be missing or old
    texts = {row['sentence_id']: row['text'] for row in (*_sentences(state), *reviewed)}
    doubts = dict(state.get(DOUBTS) or {})
    opinions = {key: outcome for key, outcome in _result_opinions(meaning).items() if key[0] in texts}
    for sid, evidence in opinions:
        doubts.pop((texts[sid], evidence), None)
    for (sid, evidence), outcome in opinions.items():  # the same sentence can stand twice in a draft
        if outcome == 'potential_conflict' or len(evidence) == 1 and outcome != 'supports_in_context':
            doubts[texts[sid], evidence] = outcome
    state[DOUBTS] = doubts


def comparison_issues(pairs, local, opinions, auto=frozenset()):
    issues = {item: [] for item in EVIDENCE_ITEMS}
    selected = {(sentence['sentence_id'], candidate['candidate_id']): (sentence, candidate)
                for sentence, candidate in pairs}
    for sentence, candidate in pairs:
        kind, detail = compare_claim(sentence['text'], candidate['excerpt'])
        numeric = {}
        review = candidate.get('numeric_review', {})
        for difference in review.get('differences', []):
            item = KIND_ITEMS[difference['kind']]
            left, right = (' · '.join(difference[key]) for key in ('claim', 'source'))
            detail_message = f'{KINDS[difference["kind"]]} 비교에서 불일치가 의심됩니다. 원고 {left} / 원문 {right}'
            numeric.setdefault(item, []).append(detail_message)
        topics = comparison_topics(sentence['text'])
        if kind == 'different_values':
            message = '비교값 불일치 · ' + ' / '.join(f'{name} (원고 {left}, 원문 {right})'
                                                       for name, left, right in detail)
        elif kind == 'needs_context':
            # An automatic link already required a cited source, strong wording overlap and every number
            # present; the wording difference alone is then not a reason to block the quick check.
            message = ('' if (sentence['sentence_id'], candidate['candidate_id']) in auto
                       else '문장 전체에서 같은 조건인지 확인되지 않았습니다.')
        else:
            message = ''
        if message:
            issues['source'].append(pair_finding(message, sentence, candidate))
        for item in topics | numeric.keys():
            messages = numeric.get(item, ())
            if message and (kind == 'different_values' or not messages):
                messages = (*messages, message)
            if messages:
                issues[item].append(pair_finding(' '.join(messages), sentence, candidate))
    if local and any(row['source_conflicts'] for row in local['sentences']):
        issues['conflicts'].append(ComparisonFinding('로컬 검토에서 자료 간 수치 충돌이 의심됩니다.'))
    for (sid, evidence), outcome in opinions.items():
        if (sid, *evidence) not in selected or outcome == 'supports_in_context':
            continue
        sentence, candidate = selected[sid, *evidence]
        topics = set(comparison_topics(sentence['text']) or EVIDENCE_ITEMS)
        if outcome == 'omits_qualifications':
            topics.add('scope')
        finding = pair_finding('AI 비교 의견 · ' + AI_LABELS[outcome], sentence, candidate)
        for item in topics | {'source', 'conflicts'}:
            issues[item].append(finding)
    return issues


def _listed(book, local):
    """({sentence ID: text}, {(sentence ID, evidence ID): passage}) of the evidence book and the local review."""
    texts, passages = {}, {}
    for row in (*book.get('sentences', ()), *(local['sentences'] if local else ())):
        texts[row['sentence_id']] = row['text']
        for entry in (*row['candidates'], *row.get('review_candidates', ())):
            candidate = entry.get('candidate', entry)
            passages[row['sentence_id'], candidate['candidate_id']] = candidate
    return texts, passages


def other_passage_doubts(book, pairs, local, opinions):
    """{item: findings} of the AI's doubts about a passage that is not the evidence chosen for the sentence.

    The local review can hand the AI a passage the app did not choose, for one when a sentence states dates. A
    contradiction or a dropped condition counts wherever in the sources it is; any other doubt only while no evidence
    is chosen, because choosing better evidence is how a person answers it."""
    texts, passages = _listed(book, local)
    chosen = {sentence['sentence_id']: candidate['candidate_id'] for sentence, candidate in pairs}
    issues = {item: [] for item in EVIDENCE_ITEMS}
    for (sid, evidence), outcome in opinions.items():
        if (sid not in texts or len(evidence) != 1 or outcome == 'supports_in_context' or chosen.get(sid) == evidence[0]
                or sid in chosen and outcome not in ('contradicts_in_context', 'omits_qualifications')):
            continue
        message = OTHER_PASSAGE + AI_LABELS[outcome]
        passage = passages.get((sid, evidence[0]))
        finding = (pair_finding(message, dict(text=texts[sid]), passage) if passage
                   else ComparisonFinding(message, texts[sid]))
        for item in comparison_topics(texts[sid]) | {'source'}:
            issues[item].append(finding)
    return issues


def reported_conflicts(book, local, opinions):
    """Conflicts between two sources that the AI comparison reported, each with its sentence and both passages.

    A new report on another sentence must not look like one already judged. A passage that is no longer listed (its
    source was removed) is left out, the report itself is not."""
    texts, passages = _listed(book, local)
    message, findings = 'AI 비교에서 자료 간 잠재 충돌이 보고됐습니다.', []
    for (sid, evidence), outcome in opinions.items():
        if outcome == 'potential_conflict':
            found = [passages[sid, one] for one in evidence if (sid, one) in passages]
            findings += ([pair_finding(message, dict(text=texts[sid]), candidate) for candidate in found]
                         or [ComparisonFinding(message, texts.get(sid, ''))])
    return findings


def comparison_coverage(state, pairs, count, local, meaning):
    book = state.get('evidence_candidates') or {}
    sources = state.get('manual_sources', [])
    source_urls = {source['source_id']: source.get('url') for source in sources}
    opinions = ai_opinions(state, meaning)
    shown = card_evidence(pairs, local, opinions, sources)
    needed = {item: [] for item in EVIDENCE_ITEMS}
    auto = auto_pairs(state)
    auto_sentences = {sid for sid, _ in auto}
    for row in book.get('sentences', ()) if count is not None else ():
        kind, _ = sentence_scope(state, row['start'], row['text'])
        if kind in ('transition', 'commentary'):
            continue
        topics = comparison_topics(row['text'])
        if row['sentence_id'] in auto_sentences:
            items = topics | {'source', 'conflicts'}  # linked with every number present: topic items only
        else:
            items = EVIDENCE_ITEMS if kind == 'uncertain' or not topics else topics | {'source', 'conflicts'}
        for item in items:
            needed[item].append(row)

    issues = comparison_issues(pairs, local, opinions, auto)
    issues['conflicts'] += reported_conflicts(book, local, opinions)
    for item, findings in other_passage_doubts(book, pairs, local, opinions).items():
        issues[item] += findings
    for item in EVIDENCE_ITEMS - {'conflicts'}:
        required = {row['sentence_id'] for row in needed[item]}
        shown[item] = [pair for pair in shown[item] if pair[0]['sentence_id'] in required]

    cross_checked = set()
    matching_sources = {}
    conflict_keys = {(row['sentence_id'], *sorted((left['candidate_id'], right['candidate_id'])))
                     for row, left, right in shown['conflicts']}
    for row in needed['conflicts']:
        topics = comparison_topics(row['text'])
        candidates = [candidate for candidate in row['candidates']
                      if check_source_link(candidate, sources)['status'] == 'linked']
        known_sources = {candidate['source_id'] for candidate in candidates}
        for candidate in row.get('review_candidates', ()):
            if candidate['source_id'] not in known_sources and topics & comparison_topics(candidate['excerpt']):
                issues['conflicts'].append(pair_finding(candidate['classification']['reason'], row, candidate))
        for index, left in enumerate(candidates):
            for right in candidates[index + 1:]:
                if (left['source_id'] == right['source_id'] or left['source_sha256'] == right['source_sha256']
                        or (source_urls[left['source_id']]
                            and source_urls[left['source_id']] == source_urls[right['source_id']])):
                    continue
                if not topics & comparison_topics(left['excerpt']) & comparison_topics(right['excerpt']):
                    continue
                sid = row['sentence_id']
                cross_checked.add(sid)
                if compare_claim(left['excerpt'], right['excerpt'])[0] not in ('same_text', 'same_form'):
                    key = (sid, *sorted((left['candidate_id'], right['candidate_id'])))
                    if key not in conflict_keys:
                        shown['conflicts'].append((row, left, right))
                        conflict_keys.add(key)
                    issues['conflicts'].append(ComparisonFinding(DIFFERENT_WORDS))
                else:
                    matching_sources.setdefault(sid, (row, left, right))

    linked = {item: {row['sentence_id'] for row, _ in shown[item]} for item in EVIDENCE_ITEMS - {'conflicts'}}
    linked['conflicts'] = cross_checked & linked['source']
    missing = {item: [row for row in needed[item] if row['sentence_id'] not in linked[item]]
               for item in EVIDENCE_ITEMS}
    return shown, needed, missing, issues, matching_sources


def quick_block(state, session, item, coverage):
    review = session.reviews.get(item)
    if review and review.outcome in ('issue', 'manual'):
        return '상세 확인에서 기록을 철회하거나 변경하세요.'
    if not state.get('draft', '').strip():
        return REASONS['missing_draft']
    if item in session.pending_items:
        return REASONS['ai_failure']
    if item in EVIDENCE_ITEMS:
        _, needed, missing, issues, _ = coverage
        if (state.get('evidence_candidates') or {}).get('method') != CURRENT_METHOD:
            return '사실 검토에서 현재 방식으로 근거를 탐색하고 선택하세요.'
        if issues[item]:
            return '의심 사항을 대조한 뒤 상세 확인에 기록하세요.'
        if not needed[item]:
            # Not applicable only when every sentence in scope was linked automatically (cited source, strong
            # overlap, every number present) and none of them touches this item.
            linked = {sid for sid, _ in auto_pairs(state)}
            if not (item != 'conflicts' and needed['source']
                    and all(row['sentence_id'] in linked for row in needed['source'])):
                return '이 항목의 검증 범위를 자동으로 확인할 수 없습니다. 직접 대조에 기록하세요.'
        if missing[item]:
            return ('서로 다른 자료로 비교하지 못한 문장이 있습니다. 자료를 보완하거나 미평가 범위를 직접 검토하세요.'
                    if item == 'conflicts' else
                    '이 항목의 검증 대상 중 선택 근거가 연결되지 않은 문장이 있습니다. 근거를 선택하거나 직접 대조하세요.')
    return ''


def card_epoch(session, item):
    return session.card_epochs.get(item, session.epoch)


def _refresh_card(state, item):
    session = state[STATE]
    state[STATE] = replace(session, card_epochs={**session.card_epochs, item: str(uuid4())})


def apply_quick_check(state, epoch, item, card_token, checked, local=None, meaning=None):
    """Recheck scope before recording an explicit checkbox action."""
    session = synchronize(state)
    if (session is None or session.epoch != epoch or item not in ITEMS
            or card_epoch(session, item) != card_token or type(checked) is not bool
            or state.get('semantic_review') != local or state.get('semantic_result') != meaning):
        return False
    pairs, count = selected_pairs(state)
    if quick_block(state, session, item, comparison_coverage(state, pairs, count, local, meaning)):
        return False
    if not apply_action(state, epoch, item, 'confirmed' if checked else 'clear'):
        return False
    _refresh_card(state, item)
    return True


def refresh_view(state, local=None, meaning=None):
    """Invalidate quick checks and compute the current decision outside rendering."""
    session = synchronize(state)
    if session is None:
        return None
    remember_doubts(state, meaning)
    draft = state.get('draft', '')
    sources = {row['source_id']: row for row in state.get('manual_sources', [])}
    pairs, count = selected_pairs(state)
    coverage = comparison_coverage(state, pairs, count, local, meaning)
    # New unresolved comparisons revoke quick confirmations. Clearing a warning
    # does not reinstate them; independent human records use the existing policy.
    revoked = [item for item, review in session.reviews.items() if review.outcome == 'confirmed'
               and quick_block(state, session, item, coverage)]
    if revoked:
        for item in revoked:
            if apply_action(state, session.epoch, item, 'clear'):
                _refresh_card(state, item)
        session = state[STATE]
    status, reasons = decide(session.reviews, failed_items=session.pending_items,
                             has_draft=bool(draft.strip()), has_source=bool(sources))
    return session, pairs, count, coverage, status, reasons


STAGES = {
    'source': ('1. 출처 및 자료 검수', ('source',)),
    'facts': ('2. 핵심 사실 검수', ('numbers', 'dates', 'scope', 'conflicts')),
    'content': ('3. 최종 콘텐츠 검수', ('privacy', 'draft')),
}


def _limitation(state, session, coverage):
    evidence, needed, missing, issues, _ = coverage
    # One source, or several sources of which none could be compared with another on any sentence.
    return ((len(state.get('manual_sources', [])) == 1 or not coverage[4]) and bool(needed['conflicts'])
            and bool(missing['conflicts']) and not evidence['conflicts'] and not issues['conflicts']
            and 'conflicts' not in session.pending_items and 'conflicts' not in session.reviews)


def _item_confirmed(state, session, item, coverage):
    review = session.reviews.get(item)
    return bool(review and (review.outcome == 'manual' and review.basis.strip()
                            or review.outcome == 'confirmed' and not quick_block(state, session, item, coverage)))


def stage_progress(state, session, coverage, stage):
    _, items = STAGES[stage]
    pending = [item for item in items if not _item_confirmed(state, session, item, coverage)
               and not (item == 'conflicts' and state.get(ACK) == session.epoch
                        and _limitation(state, session, coverage))]
    return pending, [item for item in pending if quick_block(state, session, item, coverage)]


def apply_stage(state, stage, epoch, tokens, local=None, meaning=None):
    session = synchronize(state)
    if (session is None or stage not in STAGES or session.epoch != epoch
            or tuple(card_epoch(session, item) for item in STAGES[stage][1]) != tokens
            or state.get('semantic_review') != local or state.get('semantic_result') != meaning):
        return False
    pairs, count = selected_pairs(state)
    coverage = comparison_coverage(state, pairs, count, local, meaning)
    pending, blocked = stage_progress(state, session, coverage, stage)
    if blocked or not pending:
        return False
    reviews = {**session.reviews, **{item: ItemReview('confirmed') for item in pending}}
    epochs = {**session.card_epochs, **{item: str(uuid4()) for item in pending}}
    state[STATE] = replace(session, reviews=reviews, card_epochs=epochs)
    return True


def acknowledge_limitation(state, epoch, local, meaning):
    session = synchronize(state)
    if (session is None or session.epoch != epoch or state.get('semantic_review') != local
            or state.get('semantic_result') != meaning):
        return
    pairs, count = selected_pairs(state)
    if _limitation(state, session, comparison_coverage(state, pairs, count, local, meaning)):
        state[ACK] = epoch


def render_full_sources(sources, state):
    import streamlit as st

    if sources:
        with st.expander('최종 검수용 등록 원문 전체 보기'):
            options = {sid: f"{number}. {source['title']}"
                       for number, (sid, source) in enumerate(sources.items(), 1)}
            options_revision = sha256(json.dumps(options, ensure_ascii=False).encode()).hexdigest()
            source_id = st.selectbox('등록 원문', list(options), format_func=options.__getitem__,
                                     key=widget_key(state, 'final_full_source_' + options_revision))
            st.text(sources[source_id]['text'])


def render_independent_check(state, session, item, label, draft_basis):
    import streamlit as st

    epoch, token = session.epoch, card_epoch(session, item)
    key = f'{BASIS_PREFIX}{epoch}_{item}_{token}'
    with st.expander(f'{label} 원문 직접 대조'):
        st.caption('초안에는 현재 확인 가능한 비교값을 담았습니다. 실제 원문을 대조한 후 근거를 수정하거나 확인하세요.')
        if not draft_basis:
            st.caption('이 항목의 비교값을 확보하지 못했습니다. 최종 검수용 등록 원문 전체 보기에서 직접 확인하세요.')
        bind(st.text_area, f'{label} 대조 근거', value=draft_basis, max_chars=500, key=key)
        st.checkbox('원고와 원문을 직접 대조했습니다.', key=widget_key(state, key + '_verified'))

        def submit():
            current = synchronize(state)
            if (current is not None and current.epoch == epoch and card_epoch(current, item) == token
                    and state.get(widget_key(state, key + '_verified')) is True
                    and apply_action(state, epoch, item, 'manual', state.get(key, ''))):
                state.pop(key, None)
                _refresh_card(state, item)
            else:
                st.warning('현재 원고와 원문을 직접 대조하고 확인 및 근거를 입력하세요.')

        action_button(st.button, f'{label} 독립 검토 기록', key=key + '_submit', on_click=submit)


def render_source_summary(state, root, sources, pairs, required):
    import streamlit as st

    if any(row.get('mock') is True for row in state.get('sources', [])):
        st.info('Mock 검색 자료는 연습용입니다. 아래 등록 원문과 근거 연결 집계에서 제외합니다.')
    for sid, source in sources.items():
        linked = {sentence['sentence_id'] for sentence, candidate in pairs if candidate['source_id'] == sid}
        st.text('자료명 · ' + source['title'])
        st.text('발행 기관 · ' + (source['publisher'] or '미입력'))
        st.text('발행일 · ' + (source['published_at'] or '미입력'))
        if source['url']:
            st.link_button('등록 출처 링크 열기', source['url'], key='final_registered_source_' + sid)
        status = lookup_provenance(root, source)['status'] if root is not None else 'not_available'
        if status == 'unchanged':
            st.caption('수집 원본 확인 가능 · 등록 본문 변경 없음')
        elif status in ('modified_since_registration', 'error'):
            st.warning('수집 원본 상태 또는 등록 본문 변경을 확인하세요.')
        else:
            st.caption('등록 본문 있음 · 별도 수집 원본 미확인')
        if '가상' in source['title'] or '가상' in source['publisher']:
            st.info('가상 표기가 있는 자료 · 실제 출처로 확인하지 마세요.')
        st.caption(f'검증 대상 주장 연결 {len(linked)}/{required}개 · 출처 신뢰도 사람 확인 필요')
        missing = [label for field, label in (('publisher', '발행 기관'), ('published_at', '발행일'),
                                             ('url', '출처 링크')) if not source[field]]
        if missing:
            st.warning('누락 정보 · ' + ', '.join(missing))
    st.caption('자료명·발행 기관·발행일과 원문 링크를 직접 대조한 후 확인하세요.')


def _details(state, session, items, coverage, local, meaning):
    import streamlit as st

    with st.expander('하위 검수 상태 및 개별 확인'):
        for item in items:
            label = ITEMS[item]
            block = quick_block(state, session, item, coverage)
            checked = _item_confirmed(state, session, item, coverage)
            review = session.reviews.get(item)
            if review and review.outcome == 'issue':
                st.error(label + ' · 확인된 오류 · ' + review.basis)
            elif review and review.outcome == 'manual':
                st.text(label + ' · 독립 검토 기록 · ' + review.basis)
            if block and not checked:
                st.caption(label + ' · ' + block)
            token = card_epoch(session, item)
            key = widget_key(state, f'final_review_check_{session.epoch}_{item}_{token}')
            if key in state and state.get(key) != checked:
                state[key] = checked

            def check(item=item, token=token, key=key):
                if not apply_quick_check(state, session.epoch, item, token, state.get(key), local, meaning):
                    st.warning('현재 근거와 검수 상태를 다시 확인하세요.')

            st.checkbox(label if item == 'draft' else label + ' 확인', value=checked,
                        key=key, disabled=bool(block), on_change=guarded(state, state.get(VISIT), check))


def _candidate_draft(item, shown, needed, sources):
    """Use selected comparisons or explicitly label linked candidate drafts."""
    if shown:
        rows = comparison_rows(item, shown) if item in ('numbers', 'dates', 'scope') else []
        return basis_draft(rows, shown)
    candidates = []
    for sentence in needed:
        candidate = next((c for c in sentence['candidates']
                          if check_source_link(c, list(sources.values()))['status'] == 'linked'), None)
        if candidate:
            candidates.append((sentence, candidate))
    if candidates:
        rows = comparison_rows(item, candidates) if item in ('numbers', 'dates', 'scope') else []
        return ('미선택 후보 · 원문 대조 필요\n' + basis_draft(rows, candidates))[:500]
    if needed:
        return ('원문 비교값 미확인\n' + '\n'.join(row['text'] for row in needed))[:500]
    return ''



def render_findings(item, findings):
    import streamlit as st

    for finding in dict.fromkeys(findings):
        st.warning(ITEMS[item] + ' · ' + finding.message)
        if finding.claim:
            st.text('원고 · ' + finding.claim)
            st.text('등록 원문 · ' + finding.source + '\n' + finding.excerpt)
        st.caption('출처의 전체 문맥을 대조하세요. 원고를 수정하거나 해당 항목의 직접 대조에 근거를 기록하세요.')


def render_unlinked(item, sentences):
    import streamlit as st

    for sentence in sentences:
        st.warning(ITEMS[item] + ' · 현재 연결된 비교 근거를 확인할 수 없습니다.')
        st.text('원고 · ' + sentence['text'])
        review = sentence.get('review_candidates', ())
        if review and not sentence['candidates']:
            candidate = review[0]
            st.text('검토용 발췌 · ' + candidate['title'] + '\n' + candidate['excerpt'])
            st.caption(candidate['classification']['reason'])
        st.caption('사실 검토에서 해당 문장의 근거를 선택하세요. 선택 가능한 후보가 없으면 등록 원문을 보완하거나 직접 대조하세요.')


def _render_evidence(state, session, coverage, sources, local, meaning):
    import streamlit as st

    evidence, needed, missing, issues, matching = coverage
    categories = ('numbers', 'dates', 'scope', 'other')
    rows = {item: comparison_rows(item, evidence[item]) for item in categories[:-1]}
    represented = {sentence['sentence_id'] for item in categories[:-1] for sentence, candidate in evidence[item]
                   if comparison_rows(item, [(sentence, candidate)])}
    rows['other'] = [{'항목': '기타 사실', '원고': sentence['text'], '원문': candidate['excerpt'],
                      '비교 결과': '발췌 연결 · 직접 확인'} for sentence, candidate in evidence['source']
                     if sentence['sentence_id'] not in represented]
    for _, left, right in evidence['conflicts']:
        pair = [({'text': left['excerpt']}, right)]
        topics = comparison_topics(left['excerpt']) | comparison_topics(right['excerpt'])
        targets = [item for item in categories[:-1] if item in topics and any(
            row['비교 결과'] not in ('표현 일치', '수치 일치', '같은 의미 · 표기 차이') for row in comparison_rows(item, pair))]
        if not targets:
            targets = ['other']
        _, differences = compare_claim(left['excerpt'], right['excerpt'])
        result = ' / '.join(f'{name} ({a} / {b})' for name, a, b in differences)
        for item in targets:
            rows[item].append({'항목': '출처 간 상충 의심', '원고': '—',
                               '원문': (left['title'] + ' · ' + left['publisher'] + '\n' + left['excerpt'] + '\n'
                                        + right['title'] + ' · ' + right['publisher'] + '\n' + right['excerpt']),
                               '비교 결과': result or '출처와 적용 조건 직접 대조'})
    selected = {sentence['sentence_id']: candidate for sentence, candidate in evidence['source']}
    for item in categories:
        st.markdown('**' + ITEMS.get(item, '기타 검증 대상 사실') + '**')
        pending = (missing[item] if item != 'other' else
                   [s for s in missing['source'] if not comparison_topics(s['text'])])
        for sentence in pending:
            candidate = selected.get(sentence['sentence_id'])
            rows[item].append({'항목': '근거 부족', '원고': sentence['text'],
                               '원문': candidate['excerpt'] if candidate else '—',
                               '비교 결과': ('선택 발췌에서 해당 항목을 대조할 수 없음'
                                          if candidate else '선택 근거 미확인')})
        if rows[item]:
            ordered = sorted(rows[item], key=lambda row: row['비교 결과'] in
                             ('표현 일치', '수치 일치', '같은 의미 · 표기 차이', '발췌 연결 · 직접 확인'))
            st.html(comparison_table(ordered))
        else:
            st.caption('이 범주에서 표시할 비교값이 없습니다.')
        if item == 'other':
            render_findings('source', (row for row in issues['source'] if not comparison_topics(row.claim)))
        else:
            render_findings(item, issues[item])
    render_findings('conflicts', issues['conflicts'])
    limited = _limitation(state, session, coverage)
    if len(sources) == 1:
        st.info('등록 원문 1건 · 자료 간 상충 여부는 미평가입니다. 원고와 이 원문의 대조는 위 표에서 확인하세요.')
    elif limited:
        st.info(f'등록 원문 {len(sources)}건이지만 같은 주제를 서로 비교할 수 있는 근거가 없어 자료 간 상충 여부는 미평가입니다. '
                '원고와 각 원문의 대조는 위 표에서 확인하세요.')
    if limited:
        if state.get(ACK) == session.epoch:
            st.caption('자료 간 확인 한계를 읽었습니다. 상충 정보는 미평가입니다.')
        else:
            action_button(st.button, '상충 정보 미평가 사유 확인', key=ACK + '_' + session.epoch,
                          on_click=acknowledge_limitation, args=(state, session.epoch, local, meaning))
    elif len(sources) > 1 and missing['conflicts']:
        st.caption('일부 주장에 독립된 비교 자료가 부족해 상충 여부 미평가가 남아 있습니다.')
    if matching:
        with st.expander('출처 간 상충 정보 확인'):
            for _, left, right in matching.values():
                st.caption(left['title'] + ' / ' + right['title'])
                render_pair(left['excerpt'], right['excerpt'], labels=('자료 1 발췌', '자료 2 발췌'))
    st.caption('표의 일치는 표기된 값의 비교 결과입니다. 출처 맥락과 사실 여부를 직접 확인하세요.')
    if evidence['source']:
        opinions = ai_opinions(state, meaning)
        automatic = auto_pairs(state)
        with st.expander('관련 원고 및 원문 발췌'):
            for sentence, candidate in evidence['source']:
                render_pair(sentence['text'], candidate['excerpt'])
                st.caption('등록 자료 · ' + sources[candidate['source_id']]['title'])
                if (sentence['sentence_id'], candidate['candidate_id']) in automatic:
                    st.caption('자동 연결 · 인용한 자료의 구절과 표현이 크게 겹치고 수치가 모두 있습니다. 사실 검증은 아닙니다.')
                outcome = opinions.get((sentence['sentence_id'], (candidate['candidate_id'],)))
                if outcome:
                    st.caption('AI 비교 의견 · ' + AI_LABELS[outcome])
    if sources and state.get('draft', '').strip():
        for item in STAGES['facts'][1]:
            review = session.reviews.get(item)
            if (quick_block(state, session, item, coverage)
                    and not (review and review.outcome in ('manual', 'issue'))
                    and not (item == 'conflicts' and (len(sources) == 1 or not matching) and not issues['conflicts'])):
                if item == 'conflicts':
                    basis = '\n'.join(row['원문'] for category in categories for row in rows[category]
                                      if row['항목'] == '출처 간 상충 의심')[:500]
                else:
                    basis = _candidate_draft(item, evidence[item], needed[item], sources)
                render_independent_check(state, session, item, ITEMS[item], basis)


def _render_content(state):
    import streamlit as st

    title, draft = state.get('draft_title', ''), state.get('draft', '')
    st.markdown('**개인정보 검사 요약**')
    st.caption('검사 · ' + ' / '.join(PRIVACY_PATTERNS))
    st.caption('미검사 · 라벨 없는 성명·주소·계좌번호, 그 밖의 식별정보와 문맥')
    findings = privacy_findings(title, draft)
    if findings:
        st.warning(f'개인정보 의심 구절 {len(findings)}건 · 위치와 본문을 직접 검토하세요.')
        for where, start, label, text in findings[:20]:
            st.text(f'{where} {start + 1}자부터 · {label} · {text}')
        if len(findings) > 20:
            st.caption('처음 20건만 표시합니다. 전체 원고도 확인하세요.')
    else:
        st.caption('검사한 패턴에서는 의심 구절 없음 · 사람 확인 필요')
    st.markdown('**최종 원고 미리보기**')
    st.text('제목 · ' + (title or '제목 없음'))
    st.text(draft)


def render(state, local=None, meaning=None, *, prepared_view=None, root=None):
    import streamlit as st

    current = prepared_view if prepared_view is not None else refresh_view(state, local, meaning)
    if current is None:
        return '확인 불가'
    session, _, _, coverage, status, reasons = current
    sources = {row['source_id']: row for row in state.get('manual_sources', [])}
    progress = {stage: stage_progress(state, session, coverage, stage) for stage in STAGES}
    completed = sum(not pending for pending, _ in progress.values())
    st.subheader('최종 사람 검수')
    status_label = {'approved': '검수 완료', 'hold': '보류', 'rejected': '반려'}[status]
    st.write('최종 검수 상태: ' + status_label)
    st.caption(f'검수 단계 {completed}/3 · 사람 검수 절차 · 공개 게시 및 Blogger 전송 동의는 별도')
    for reason, item in reasons:
        if item is None or reason == 'missing_source':
            st.warning(REASONS[reason])
    captions = {'source': '출처 및 자료 확인 완료', 'facts': '핵심 사실 대조 확인 완료',
                'content': '개인정보와 최종 원고 확인 완료'}
    for stage, (title, items) in STAGES.items():
        with st.container(border=True):
            st.markdown('### ' + title)
            if stage == 'source':
                evidence, needed, missing, issues, _ = coverage
                render_source_summary(state, root, sources, evidence['source'], len(needed['source']))
                if auto_pairs(state):
                    st.caption(f'자동 연결 {len(auto_pairs(state))}문장 · 인용한 자료의 구절과 표현이 크게 겹치고 수치가 모두 있는 '
                               '문장을 앱이 연결했습니다. 아래 발췌에서 직접 확인하세요. 사실 검증은 아닙니다.')
                render_unlinked('source', missing['source'])
                if issues['source']:
                    st.warning('출처·원문 · 핵심 사실 검수에 표시된 원고 문장과 등록 원문의 차이를 먼저 확인하세요.')
                if (sources and state.get('draft', '').strip() and quick_block(state, session, 'source', coverage)
                        and 'source' not in session.reviews):
                    render_independent_check(state, session, 'source', ITEMS['source'],
                                             _candidate_draft('source', evidence['source'], needed['source'], sources))
            elif stage == 'facts':
                _render_evidence(state, session, coverage, sources, local, meaning)
                render_full_sources(sources, state)
            else:
                _render_content(state)
            pending, blocked = progress[stage]
            if not pending:
                st.caption('사람 확인 완료' + ((' · 단일 자료 상충 여부 미평가' if len(sources) == 1
                                               else ' · 자료 간 상충 여부 미평가') if stage == 'facts'
                                              and _limitation(state, session, coverage) else ''))
            elif blocked:
                st.warning('확인 필요 · ' + ', '.join(ITEMS[item] for item in blocked))
            tokens = tuple(card_epoch(session, item) for item in items)
            action_button(st.button, captions[stage], key='final_stage_' + stage + '_' + session.epoch,
                          disabled=not pending or bool(blocked), on_click=apply_stage,
                          args=(state, stage, session.epoch, tokens, local, meaning))
            _details(state, session, items, coverage, local, meaning)

    with st.expander('상세 확인 · 오류·독립 검토'):
        st.caption('원문을 직접 대조한 근거를 기록하세요. 개인정보는 입력하지 마세요.')
        epoch = session.epoch
        prefix = widget_key(state, 'final_review_' + epoch)
        with st.form(prefix):
            st.selectbox('검수 항목', list(ITEMS), format_func=ITEMS.get, key=prefix + '_item')
            st.selectbox('사람 검토 기록', list(OUTCOMES), format_func=OUTCOMES.get, key=prefix + '_outcome')
            st.text_input('확인 근거 (독립 검토·오류 확인 시 필수)', max_chars=500, key=prefix + '_basis')

            def submit():
                item = state.get(prefix + '_item')
                outcome = state.get(prefix + '_outcome')
                if outcome in OUTCOMES and apply_action(state, epoch, item, outcome,
                                                        state.get(prefix + '_basis', '')):
                    _refresh_card(state, item)
                else:
                    st.warning('검수 입력이나 근거를 다시 확인하세요. 이전 작업의 확인은 적용되지 않습니다.')

            action_button(st.form_submit_button, '항목 검토 기록', on_click=submit)
    return status_label
