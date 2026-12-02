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


# These are references to a named programme, not new literal programme names.
PROGRAM_REFERENCE = re.compile(r'(?<![가-힣])(?:동일한?|같은|해당|본)\s*사업(?![가-힣]|\s*(?:명|안내))')
BENEFICIARY = re.compile(r'수혜|지원\s*받|지급\s*받')
EXCLUSION = re.compile(r'제외|불가|제한')
EXCEPTION = re.compile(r'다만|예외|제외\s*(?:하지 않|아님)|신청\s*(?:할 수 있|가능)')


# Full, affirmative exclusion statements only. Exceptions, different years and
# other eligibility clauses require their original wording to be reviewed.
SAME_YEAR_EXCLUSION = re.compile(
    r'(?:같은 해|(?:같은|동일)\s*연도)\s+(?:같은|동일한?)\s*사업\s+'
    r'(?:수혜자|지원을 받은 사람)(?:는|은)\s+'
    r'신청\s*대상에서 제외(?:됩니다|합니다)?[.。]?'
)


def same_year_exclusion(text):
    return bool(SAME_YEAR_EXCLUSION.fullmatch(' '.join(text.split())))


def programme_context(title, document, *, allow_exclusion_variants=False):
    """Collect explicit document-level signals once. Ambiguity blocks quick linking."""
    title_names = names(title)
    cleaned = PROGRAM_REFERENCE.sub(' ', document)
    target_lines = [line for line in document.splitlines() if 'target' in categories(line)
                    and not re.search(r'수혜|제외|신청\s*불가', line)]
    target = '\n'.join(target_lines)
    unclear_exclusion = any(
        PROGRAM_REFERENCE.search(line) and BENEFICIARY.search(line)
        and (not EXCLUSION.search(line) or EXCEPTION.search(line))
        for line in document.splitlines()
    )
    residency_gap = r'(?:에)?\s*' if allow_exclusion_variants else r'\s*'
    age_gap = r'\s*(?:만\s*)?' if allow_exclusion_variants else r'\s*'
    relevant_exception = False
    if allow_exclusion_variants:
        relevant_exception = any(
            re.search(r'^(?:단,|단\s|다만|예외)|[.!。]\s*(?:단,|단\s|다만|예외)', line.strip())
            for line in document.splitlines()
        )
    return dict(
        title_names=title_names,
        body_names=set(names(cleaned)),
        unclear_exclusion=unclear_exclusion,
        explicit_exception=relevant_exception,
        years=set(re.findall(r'(?<!\d)(?:19|20|21)\d{2}(?!\d)', title))
              | {year for line in document.splitlines() if 'application_period' in categories(line) or re.search(r'사업\s*(?:연도|년도)|당해\s*연도', line)
                 for year in re.findall(r'(?<!\d)((?:19|20|21)\d{2})\s*년', line)},
        organizers=set(re.findall(r'(?m)^\s*(?:[-•]\s*)?(?:주관\s*기관|주관|주최|운영\s*기관|사업\s*주체)(?:\s*[:：]\s*|은\s+|는\s+)([^\n.;]+)', document)),
        group=set(re.findall(r'청년|중장년|노인|아동|청소년|대학생|소상공인|장애인|농업인|구직자|근로자', target)),
        residency=set(re.findall(r'([가-힣]+(?:특별시|광역시|시|군|구|도))' + residency_gap + '거주', target)),
        ages=set(re.findall(r'(\d+)\s*(?:세\s*)?(?:[~∼–-]|부터)' + age_gap + r'(\d+)\s*세', target)),
        employment=set(re.findall(r'미취업|재직|(?<!미)취업(?=\s*(?:청년|근로자))', target)),
    )


def classify_contextual_candidate(claim, excerpt, claim_title, source_title, left, right, *, allow_exclusion_variants=False):
    """Resolve only a same-programme exclusion reference with corroborating titles."""
    original = classify_candidate(claim, excerpt, claim_title, source_title)
    surface_match = ' '.join(claim.split()) == ' '.join(excerpt.split())
    variant = (allow_exclusion_variants and not surface_match
               and ' '.join(claim_title.split()) == ' '.join(source_title.split())
               and same_year_exclusion(claim) and same_year_exclusion(excerpt))
    can_resolve_reference = (
        original['status'] == 'review_only'
        and len(left['title_names']) == 1 and left['title_names'] == right['title_names']
        and (variant or (surface_match and all(
            PROGRAM_REFERENCE.search(text) and BENEFICIARY.search(text) and EXCLUSION.search(text)
            for text in (claim, excerpt))))
    )
    if original['status'] != 'related' and not can_resolve_reference:
        return original

    def hold(reason):
        return {**original, 'status': 'review_only', 'reason': reason}

    for field, label in [('years', '사업 연도'), ('organizers', '사업 주체'),
                         ('residency', '거주 대상'), ('ages', '대상 연령'), ('group', '지원 대상'),
                         ('employment', '취업 상태')]:
        a, b = left[field], right[field]
        if len(a) > 1 or len(b) > 1 or (a and b and a != b):
            return hold(f'{label}가 다르거나 여러 표기가 있어 원문 확인이 필요합니다.')
    if left['years'] != right['years']:
        return hold('한쪽 문서에서만 사업 연도를 확인했습니다. 같은 연도인지 확인하세요.')
    for page in (left, right):
        known = set(page['title_names']) | page['body_names']
        if len(known) > 1:
            return hold('문서에 여러 사업명 또는 상충하는 명칭이 있어 원문 확인이 필요합니다.')
    if original['status'] == 'related':
        return original
    if variant and any(left[field] != right[field]
                       for field in ('organizers', 'residency', 'ages', 'group', 'employment')):
        return hold('한쪽 문서의 사업 주체나 지원 대상 조건을 대조할 수 없습니다.')
    if (left['unclear_exclusion'] or right['unclear_exclusion']
            or (variant and (left['explicit_exception'] or right['explicit_exception']))):
        return hold('수혜 제외·예외 문맥이 불명확하거나 충돌합니다. 원문을 직접 확인하세요.')
    if not left['years']:
        return hold('제외 조건이 참조하는 사업의 명시적인 공통 연도를 확인하세요.')

    resolved = classify_candidate(PROGRAM_REFERENCE.sub(' ', claim), PROGRAM_REFERENCE.sub(' ', excerpt),
                                  claim_title, source_title)
    if resolved['status'] == 'related':
        return {**resolved, 'reason': '양쪽 제목의 단일 사업명과 제외 문맥이 일치합니다. 조건·사실은 원문을 직접 확인하세요.'}
    return original
