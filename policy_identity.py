"""Conservative surface-name and content gates. No alias resolution or fact verification."""
import re
from candidate_analysis import categories, keywords

GENERIC = {'지원', '지원금', '사업', '제도', '수당', '신청', '청년', '취업', '정부', '가상',
           '지역', '안내', '대상', '기간', '신청은', '지원은', '본', '해당', '이', '그',
           '공제', '연금', '보험', '장려금', '보조금', '바우처', '정책', '기본', '최대', '최소',
           '월', '연', '매월', '매년', '개인', '가구', '선정', '지급', '실제', '일반', '관련'}
SUFFIX = r'(?:사업|제도|지원금|지원|장학금|수당|캠프|문화제|축제|공제|연금|보험|장려금|보조금|바우처|정책)'


def names(text):
    found = set()
    # Quotes provide an explicit name boundary. Normalize whitespace only, never aliases.
    scan = text
    for match in re.finditer(r'[「『“\"\']([^」』”\"\'\n]+)[」』”\"\']\s*(사업|제도)?', text):
        name = re.sub(r'\s+', '', match[1])
        if name and name not in GENERIC and (match[2] or re.search(SUFFIX + '$', name)):
            if match[2] and not name.endswith(match[2]):
                name += match[2]
            found.add(name)
            scan = scan.replace(match[0], ' ')
    tokens = re.findall(r'[가-힣A-Za-z0-9·-]+', scan)
    for i, raw in enumerate(tokens):
        token = re.sub(r'(?:에서는|으로|에서|에는|은|는|이|가|의|을|를)$', '', raw)
        if not re.fullmatch(r'[가-힣A-Za-z0-9·-]*' + SUFFIX, token):
            continue
        prefix = re.sub(SUFFIX + r'$', '', token)
        previous = tokens[i - 1] if i else ''
        if prefix in GENERIC and previous and previous not in GENERIC and not re.search(r'\d', previous):
            found.add(previous + token)
            continue
        if token in GENERIC or prefix in GENERIC:
            if token in {'사업', '제도', '공제', '연금', '보험', '장려금', '보조금', '바우처', '정책'} and previous and previous not in GENERIC and not re.search(r'\d', previous):
                found.add(previous + token)
            continue
        if prefix:
            # Multiword names are accepted literally; context variation can cause abstention.
            if previous and previous not in GENERIC and not re.search(r'\d', previous):
                token = previous + token
            found.add(token)
    return sorted(found)


def identity(claim, excerpt, claim_title='', source_title=''):
    left, right = names(claim), names(excerpt)
    title_left, title_right = names(claim_title), names(source_title)
    if len(left) > 1 or len(right) > 1 or len(title_left) > 1 or len(title_right) > 1:
        return dict(status='uncertain', claim_names=left, source_names=right)
    if (left and title_left and left != title_left) or (right and title_right and right != title_right):
        return dict(status='uncertain', claim_names=left, source_names=right)
    left, right = left or title_left, right or title_right
    status = ('same_literal' if left == right else 'different') if left and right else 'uncertain' if left or right else 'unnamed'
    return dict(status=status, claim_names=left, source_names=right)


def content_terms(text, entity_names):
    for name in entity_names:
        # Remove both spaced and unspaced literal names from lexical evidence overlap.
        pattern = r'\s*'.join(re.escape(c) for c in name)
        text = re.sub(pattern, ' ', text)
    # Name-boundary stopwords such as "선정" are still informative content words.
    return {t for t in keywords(text) if t not in GENERIC - {'선정', '지급'} and not re.search(r'\d', t)
            and t not in {'가능', '가능합니다', '필요', '없습니다', '제공', '허용', '있습니다'}}


def candidate_gate(claim, excerpt, claim_title='', source_title=''):
    entity = identity(claim, excerpt, claim_title, source_title)
    if entity['status'] in ('different', 'uncertain'):
        return dict(allowed=False, reason='사업·제도명이 다르거나 동일성을 확인하기 어렵습니다.', identity=entity)
    a, b = categories(claim), categories(excerpt)
    if a and b and not a & b:
        return dict(allowed=False, reason='서로 다른 확인 항목입니다.', identity=entity)
    exact = claim.casefold() in excerpt.casefold()
    overlap = content_terms(claim, entity['claim_names']) & content_terms(excerpt, entity['source_names'])
    if not exact and not (a & b) and len(overlap) < 2:
        return dict(allowed=False, reason='사업명·수치 외에 확인할 내용의 일치가 부족합니다.', identity=entity)
    return dict(allowed=True, reason='표면 사업명·항목·내용 기준을 통과한 후보이며 사실 검증은 아닙니다.', identity=entity)


def classify_candidate(claim, excerpt, claim_title='', source_title=''):
    """v4 triage; keep candidate_gate unchanged for legacy v3 reproduction."""
    old = candidate_gate(claim, excerpt, claim_title, source_title)
    entity = old['identity']
    def result(status, reason):
        return dict(status=status, reason=reason, identity=entity)
    alias_hint = re.search(r'약칭|약자|줄여', claim + ' ' + excerpt)
    if entity['status'] == 'different' and len(entity['claim_names']) == len(entity['source_names']) == 1:
        left, right = entity['claim_names'][0], entity['source_names'][0]
        # A punctuation variant or a shortened root is ambiguous, never automatically identical.
        if re.sub(r'[·-]', '', left) == re.sub(r'[·-]', '', right):
            alias_hint = True
        left_root = re.sub(SUFFIX + '$', '', left)
        right_root = re.sub(SUFFIX + '$', '', right)
        short, long = sorted((left_root, right_root), key=len)
        iterator = iter(long)
        if (2 <= len(short) < len(long) <= len(short) + 2 and
                re.search(SUFFIX + '$', left).group() == re.search(SUFFIX + '$', right).group() and
                all(any(c == x for x in iterator) for c in short)):
            alias_hint = True
    if entity['status'] == 'different' and not alias_hint:
        return result('excluded', '명확히 다른 사업·제도명입니다.')
    # Distinguish applicant counts from selected/inquiring counts, without parsing their numbers.
    def count_item(text):
        match = re.search(r'(신청|선정|선발|문의)\s*인원', text)
        return match[1] if match else None
    left_count, right_count = count_item(claim), count_item(excerpt)
    if left_count and right_count and left_count != right_count:
        return result('excluded', '신청·선정·문의 인원은 서로 다른 항목입니다.')
    a, b = categories(claim), categories(excerpt)
    if a and b and not a & b:
        return result('excluded', '서로 다른 확인 항목입니다.')
    relative = re.search(r'다음\s*달|이번\s*달|다음\s*주|내년|올해|내일', claim + ' ' + excerpt)
    if entity['status'] != 'same_literal' or alias_hint:
        return result('review_only', '명칭 생략·약칭·표기 차이로 동일성을 확정할 수 없습니다.')
    if relative:
        return result('review_only', '상대 날짜의 기준 시점과 같은 일정인지 확인해야 합니다.')
    if left_count and left_count == right_count:
        return result('related', '표면 사업명과 인원 항목이 같습니다. 수치·사실 검증은 별도입니다.')
    if old['allowed']:
        return result('related', old['reason'])
    return result('review_only', old['reason'] + ' 원문 맥락을 직접 확인하세요.')
