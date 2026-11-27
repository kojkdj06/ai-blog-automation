"""Explicit user sentence edits with self-contained, non-executable draft snapshots."""
from datetime import datetime
import json
import uuid
from zoneinfo import ZoneInfo

from candidate_analysis import assess_numbers
from evidence_candidates import spans
from manual_sources import text_hash


def sentence_review(sentence, selected_id=''):
    candidates = sentence['candidates']
    if not candidates:
        return dict(label='근거 후보 없음', reason='비교할 원문 후보가 없습니다.', differences=[])
    selected = next((c for c in candidates if c['candidate_id'] == selected_id), None)
    reviews = [assess_numbers(sentence['text'], c['excerpt'])
               for c in ([selected] if selected else candidates)]
    review = next((r for r in reviews if r['status'] == 'suspected_mismatch'), reviews[0])
    return dict(label=review['label'], reason=review['reason'], differences=review['differences'])


def _checked_edit(draft, sentence, replacement, selected_id=''):
    if type(replacement) is not str or not replacement.strip():
        raise ValueError('수정할 문장을 입력하세요. 빈 문장으로 교체할 수 없습니다.')
    start, end, before = sentence['start'], sentence['end'], sentence['text']
    identity = text_hash(json.dumps([start, end, before], ensure_ascii=False))
    if identity != sentence['sentence_id'] or (start, end, before) not in list(spans(draft)):
        raise ValueError('원고 문장이 변경되었습니다. 근거 후보를 다시 탐색하세요.')
    if replacement == before:
        raise ValueError('문장이 변경되지 않았습니다. 수정할 내용을 직접 입력하세요.')
    refs = [dict(candidate_id=c['candidate_id'], source_id=c['source_id'], source_sha256=c['source_sha256'])
            for c in sentence['candidates']]
    if selected_id and selected_id not in {r['candidate_id'] for r in refs}:
        raise ValueError('선택한 근거 후보가 현재 문장에 없습니다.')
    after = draft[:start] + replacement + draft[end:]
    return after, refs, identity


def edit_sentence(draft, sentence, replacement, context, selected_id=''):
    after, refs, identity = _checked_edit(draft, sentence, replacement, selected_id)
    start, end, before = sentence['start'], sentence['end'], sentence['text']
    entry = dict(version=1, revision_id=str(uuid.uuid4()),
                 changed_at=datetime.now(ZoneInfo('Asia/Seoul')).isoformat(),
                 before_draft=draft, after_draft=after,
                 before_sha256=text_hash(draft), after_sha256=text_hash(after),
                 before_sentence=before, after_sentence=replacement, start=start, end=end,
                 sentence_id=identity, context_revision=context,
                 candidate_refs=refs, selected_candidate_id=selected_id)
    return after, entry


FIELDS = {'version', 'revision_id', 'changed_at', 'before_draft', 'after_draft',
          'before_sha256', 'after_sha256', 'before_sentence', 'after_sentence',
          'start', 'end', 'sentence_id', 'context_revision', 'candidate_refs', 'selected_candidate_id'}


def validate_history(history):
    if type(history) is not list:
        raise ValueError('원고 수정 이력은 목록이어야 합니다.')
    ids = set()
    for entry in history:
        if type(entry) is not dict or set(entry) != FIELDS:
            raise ValueError('원고 수정 이력 구조가 올바르지 않습니다.')
        if (type(entry['version']) is not int or entry['version'] != 1 or
                type(entry['start']) is not int or type(entry['end']) is not int):
            raise ValueError('원고 수정 이력 버전·위치가 올바르지 않습니다.')
        if any(type(entry[k]) is not str for k in FIELDS - {'version', 'start', 'end', 'candidate_refs'}):
            raise ValueError('원고 수정 이력 문자열이 올바르지 않습니다.')
        if not entry['revision_id'] or entry['revision_id'] in ids or not entry['context_revision']:
            raise ValueError('원고 수정 이력 식별자가 올바르지 않습니다.')
        ids.add(entry['revision_id'])
        try:
            if datetime.fromisoformat(entry['changed_at']).utcoffset() is None:
                raise ValueError()
        except ValueError:
            raise ValueError('수정 시각에는 시간대가 필요합니다.') from None
        if type(entry['candidate_refs']) is not list:
            raise ValueError('수정 이력의 근거 참조가 올바르지 않습니다.')
        ref_ids = set()
        for ref in entry['candidate_refs']:
            if (type(ref) is not dict or set(ref) != {'candidate_id', 'source_id', 'source_sha256'}
                    or any(type(v) is not str or not v for v in ref.values())):
                raise ValueError('수정 이력의 근거 참조가 올바르지 않습니다.')
            if ref['candidate_id'] in ref_ids:
                raise ValueError('수정 이력의 근거 참조가 중복됩니다.')
            ref_ids.add(ref['candidate_id'])
        sentence = dict(start=entry['start'], end=entry['end'], text=entry['before_sentence'],
                        sentence_id=entry['sentence_id'], candidates=[dict(r) for r in entry['candidate_refs']])
        after, _, _ = _checked_edit(entry['before_draft'], sentence, entry['after_sentence'],
                                    entry['selected_candidate_id'])
        if (after != entry['after_draft'] or text_hash(entry['before_draft']) != entry['before_sha256']
                or text_hash(after) != entry['after_sha256']):
            raise ValueError('원고 수정 이력의 원문·수정문 또는 SHA-256이 일치하지 않습니다.')
    return history
