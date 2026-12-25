"""Topic ownership and conservative reuse of material from an earlier topic."""
import hashlib
import json
import re

from candidate_analysis import keywords
from manual_sources import validate_sources


REVIEW = 'topic_review'
MATERIALS = ('manual_sources', 'sources', 'common_search_results')
TOPIC_CHOICES = ('기존 작업 저장 후 새 작업 시작', '동일 작업의 주제 수정', '변경 취소')
# Says why the screen is paused and which step 1 buttons end it (the labels are the buttons' own text).
# The menu name is written out: workspace_ui imports this module, so PAGES cannot be used here.
TOPIC_BLOCKED = ('주제를 바꾸는 중이라 이 작업을 잠시 멈췄습니다. 지금까지 모은 자료와 원고가 어느 주제의 것인지 섞이지 않게 하려는 것입니다. '
                 '왼쪽 메뉴 "1. 주제 정하기"에서 주제 변경을 먼저 정해 주세요. ' + ', '.join(f"'{label}'" for label in TOPIC_CHOICES)
                 + ' 중 하나를 누르면 다시 진행할 수 있습니다.')
DRAFT_BLOCKED = '이전 원고입니다. 왼쪽 메뉴 "1. 주제 정하기"에서 현재 주제에 맞는지 직접 확인하거나 새 원고를 작성하세요.'


def transition_pending(state):
    return ('topic_pending' in state or
            state.get('topic_committed', state.get('topic', '')) != state.get('topic', ''))


def draft_pending(state):
    return bool(state.get(REVIEW, {}).get('draft_pending'))


def request_owner(state):
    return (state.get('active_work_id'), state.get('topic_epoch'), state.get('topic', ''))


def owns_response(state, owner):
    return not transition_pending(state) and request_owner(state) == owner


def item_key(group, value):
    raw = json.dumps([group, value], ensure_ascii=False, sort_keys=True).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def carried_material(state):
    previous = state.get(REVIEW, {})
    held = {key: list(previous.get(key, ())) for key in (*MATERIALS, 'references')}
    for key in MATERIALS:
        unique = {item_key(key, row): row for row in (*held[key], *state.get(key, ()))}
        held[key] = list(unique.values())
    if state.get('references', '').strip() and state['references'] not in held['references']:
        held['references'].append(state['references'])
    held['draft_pending'] = bool(state.get('draft', '').strip() or state.get('draft_title', '').strip())
    existing = {item_key(group, row) for group in MATERIALS for row in held[group]}
    held['excluded'] = sorted(existing.intersection(previous.get('excluded', ())))
    return held


def relevance_hint(topic, group, row):
    """Existing claim-category scores don't establish topic relevance."""
    def words(text):
        return ' '.join(re.findall(r'[가-힣a-z0-9]+', text.casefold()))

    phrase = words(topic)
    if group == 'manual_sources' and len(keywords(topic)) >= 2:
        target = ' ' + phrase + ' '
        if all(target in ' ' + words(row[field]) + ' ' for field in ('title', 'text')):
            return '관련성 높음', '현재 주제 전체가 등록 자료의 제목과 본문에 모두 표시됩니다.'
    return '판단 필요', '제목과 원문만으로 현재 주제에 사용할 근거인지 확정하기 어렵습니다.'


def release_material(state, group, rows):
    held = state[REVIEW]
    keys = {item_key(group, row) for row in rows}
    remaining = [row for row in held[group] if item_key(group, row) not in keys]
    if group == 'references':
        if state.get('references', '').strip():
            raise ValueError('현재 참고자료를 먼저 보존한 뒤 입력란을 비워 주세요.')
        active = rows[0]
    else:
        identity = {'manual_sources': 'source_id', 'sources': 'id', 'common_search_results': 'source_id'}[group]
        active = list(state.get(group, []))
        existing = {row[identity] for row in active}
        if any(row[identity] in existing for row in rows) or len({row[identity] for row in rows}) != len(rows):
            raise ValueError('같은 ID의 자료가 현재 목록에 있습니다. 현재 자료를 확인하세요.')
        active += rows
        if group == 'manual_sources':
            validate_sources(active)
    return {group: active, REVIEW: {**held, group: remaining,
                     'excluded': [key for key in held['excluded'] if key not in keys]}}
