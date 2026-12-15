"""4단계(간편 검수) 화면의 문장 바로 고치기: 인용 표기를 보존하는 수정 칸 값 만들기와 되돌려 붙이기.

외부 호출·파일 접근 없음. 실제 원고 반영과 수정 이력은 기존 draft_revisions.edit_sentence가 맡는다.

- 문장 끝에 붙은 인용 표기([자료 ID: …])는 수정 칸에서 빼고 보여 주고, 저장할 때 같은 자리(마침표 앞)에 그대로 붙인다.
  사람이 실수로 인용 표기를 지우거나 바꾸지 못하게 한다.
- 인용 표기가 문장 중간에 있으면 문장 전체를 보여 주고, 저장할 때 인용 표기가 처음과 똑같은지 확인한다.
- 줄바꿈은 받지 않는다(문단 구조와 게시용 원고 형식이 바뀌지 않게).
"""
import re

MARKER = re.compile(r'\[자료 ID:[^\]\r\n]*\]')
_MARKS = re.compile(r'(?:\s*\[자료 ID:[^\]\r\n]*\])+')
_END = re.compile(r'[.!?。！？]?')
_FINAL = re.compile(r'[.!?。！？]$')

MARKER_CHANGED = ('인용 표기 [자료 ID: …]는 지우거나 바꿀 수 없습니다. 표기를 바꾸려면 고급 메뉴 '
                  '"사실 검토"의 "문장 수정 반영"을 쓰세요.')
NO_MARKER_TYPING = '인용 표기는 저장할 때 자동으로 다시 붙습니다. 수정 칸에는 본문만 입력하세요.'
NO_NEWLINE = '한 문장 칸에는 줄바꿈을 넣을 수 없습니다. 문단을 바꾸려면 3. 원고 만들기 화면을 쓰세요.'
EMPTY = '수정할 문장을 입력하세요. 빈 문장으로 바꿀 수 없습니다.'


def _tail(text):
    """문장 끝 인용 표기 묶음: (본문, 표기 앞 공백, 표기, 끝 문장부호). 끝에 몰려 있지 않으면 None."""
    found = list(MARKER.finditer(text))
    if not found:
        return None
    first, last = found[0].start(), found[-1].end()
    if not _MARKS.fullmatch(text[first:last]) or not _END.fullmatch(text[last:]):
        return None
    head = text[:first]
    body = head.rstrip()
    return body, head[len(body):], text[first:last], text[last:]


def editable(text):
    """(수정 칸에 보여 줄 값, 따로 보여 줄 인용 표기 목록)."""
    tail = _tail(text)
    if tail is None:
        return text, tuple(MARKER.findall(text))
    body, _, marks, end = tail
    return body + end, tuple(MARKER.findall(marks))


def rebuild(original, typed):
    """사람이 고친 값에 원래 인용 표기를 되돌려 붙인 새 문장. 받을 수 없는 값이면 ValueError."""
    if type(typed) is not str or not typed.strip():
        raise ValueError(EMPTY)
    new = typed.strip()
    if '\n' in new or '\r' in new:
        raise ValueError(NO_NEWLINE)
    tail = _tail(original)
    if tail is None:
        if MARKER.findall(new) != MARKER.findall(original):
            raise ValueError(MARKER_CHANGED)
        return new
    if MARKER.search(new):
        raise ValueError(NO_MARKER_TYPING)
    _, space, marks, _ = tail
    end = _FINAL.search(new)
    if end:
        return new[:end.start()].rstrip() + space + marks + end.group()
    return new + space + marks


def unique_texts(sentences):
    """글자가 원고에 한 번만 나오는 문장만 {글자: 문장}. 같은 글자가 두 번이면 어느 쪽인지 모호해 옮기지 않는다."""
    counts = {}
    for sentence in sentences:
        counts[sentence['text']] = counts.get(sentence['text'], 0) + 1
    return {s['text']: s for s in sentences if counts[s['text']] == 1}


def carry_selections(previous, book, edited_ids):
    """고치지 않은 문장의 근거 선택(사람 선택·자동 연결)을 새 근거 묶음으로 옮긴 사본.

    문장 글자가 같고(원고에 한 번만), 같은 근거 후보가 새 묶음에서도 그 문장의 '관련' 후보일 때만 옮긴다.
    후보 ID는 문장 글자와 원문 구절로 정해져 원고 안 위치와 무관하다. 고친 문장은 옮기지 않는다."""
    result = dict(book, selections=dict(book['selections']), auto_links=dict(book.get('auto_links', {})))
    fresh = unique_texts(book['sentences'])
    old_links = previous.get('auto_links', {})
    for sentence in unique_texts(previous['sentences']).values():
        chosen = previous['selections'].get(sentence['sentence_id'])
        target = fresh.get(sentence['text'])
        if not chosen or sentence['sentence_id'] in edited_ids or target is None:
            continue
        if chosen not in {c['candidate_id'] for c in target['candidates']}:
            continue
        result['selections'][target['sentence_id']] = chosen
        if old_links.get(sentence['sentence_id']) == chosen:
            result['auto_links'][target['sentence_id']] = chosen
    if not result['auto_links']:
        result.pop('auto_links')
    return result


def _starts_section(text):
    return text.lstrip().startswith('#')


def recheck_indices(sentences, edited_ids):
    """다시 판정할 문장 위치: 고친 문장의 바로 앞 1문장 + 고친 문장부터 같은 소제목(# 줄)이 끝날 때까지.

    문장은 몇 문장 앞의 주어(사업·기관)에 기대는 일이 많아 뒤쪽을 소제목 끝까지 넓힌다. 원고가 줄바꿈 없이 한
    덩어리일 수 있어 문단이 아니라 소제목을 기준으로 삼는다. 뒤에 소제목이 없으면 원고 끝까지다."""
    marked = set()
    for index, sentence in enumerate(sentences):
        if sentence['sentence_id'] not in edited_ids:
            continue
        marked.add(index - 1)
        marked.add(index)
        for later in range(index + 1, len(sentences)):
            if _starts_section(sentences[later]['text']):
                break
            marked.add(later)
    return {index for index in marked if index >= 0}
