"""Local relevance hints and conservative numeric warnings; not fact verification."""
from decimal import Decimal
import re

CATEGORIES = {
    'application_period': r'신청\s*(?:기간|기한|일정)|접수\s*(?:기간|기한|일정)|마감',
    'amount': r'지원\s*(?:금액|금)|수당|지급\s*액|금액|만\s*원|[\d,]\s*원',
    'target': r'신청\s*대상|지원\s*대상|신청\s*자격|연령|나이|\d\s*세',
    'support_period': r'지원\s*기간|지급\s*기간|수급\s*기간',
}
LABELS = {'application_period': '신청 기간', 'amount': '지원 금액',
          'target': '신청 대상', 'support_period': '지원 기간'}


def categories(text):
    items = {name for name, pattern in CATEGORIES.items() if re.search(pattern, text)}
    if len(items) > 1 and not re.search(r'금액|지급\s*액|\d[\d,.]*\s*(?:억|만|천)?\s*원', text):
        items.discard('amount')  # "지원금 신청 기간" is a period item, not an amount claim.
    return items


def keywords(text):
    # A small suffix list improves Korean surface matching without claiming morphology.
    result = set()
    for token in re.findall(r'[가-힣a-z0-9]+', text.casefold()):
        token = re.sub(r'(?:입니다|합니다|됩니다|은|는|이|가|을|를|의|에|까지|부터)$', '', token)
        if len(token) >= 2 and token not in {'신청', '지원', '기간', '대상', '금액', '있습니다'}:
            result.add(token)
    return result


def relevance(claim, excerpt):
    left, right = categories(claim), categories(excerpt)
    shared = left & right
    if shared:
        tier = 2 if left == right and len(left) == 1 else 1
    elif left and right:
        tier = -1
    else:
        tier = 0
    overlap = len(keywords(claim) & keywords(excerpt))
    return dict(item_match=tier, keyword_overlap=overlap,
                claim_items=sorted(left), source_items=sorted(right))


def numeric_values(text):
    values = {}
    money = []
    for match in re.finditer(r'(\d[\d,]*(?:\.\d+)?)\s*(억|만|천)?\s*원', text):
        value = Decimal(match[1].replace(',', '')) * {'억': 100000000, '만': 10000, '천': 1000, None: 1}[match[2]]
        money.append(format(value.normalize(), 'f'))
    if money:
        values['amount'] = sorted(set(money))
    years = re.findall(r'(?<!\d)((?:19|20|21)\d{2})\s*년', text)
    if years:
        values['year'] = sorted(set(years))
    ages = re.findall(r'(\d+)\s*세', text)
    # Also capture the lower endpoint in "19~34세" and "19세부터 34세".
    ages += re.findall(r'(\d+)\s*(?:세\s*)?(?:[~∼–-]|부터)\s*\d+\s*세', text)
    if ages:
        values['age'] = sorted(set(str(int(a)) for a in ages), key=int)
    dates = re.findall(r'(\d{1,2})\s*월(?:\s*(\d{1,2})\s*일)?', text)
    if dates:
        values['date'] = sorted(set(f'{int(m)}월' + (f'{int(d)}일' if d else '') for m, d in dates))
    durations = re.findall(r'(\d+)\s*(개월|일간|년간)', text)
    if durations:
        values['duration'] = sorted(set(str(int(n)) + unit for n, unit in durations))
    return values


_SINO_DIGITS = '영일이삼사오육칠팔구'
_SINO_DAYS = {
    ('삼' if n >= 30 else '이' if n >= 20 else '') + ('십' if n >= 10 else '')
    + (_SINO_DIGITS[n % 10] if n % 10 else ''): n for n in range(1, 32)
}
_KOREAN_NUMBER = r'(?:[0-9]{1,2}|[일이삼사오육칠팔구십]{1,3})'
_MONTH = re.compile(rf'(?<![\d가-힣])([0-9]{{4}})\s*년\s*({_KOREAN_NUMBER})\s*월')
_DAY = rf'{_KOREAN_NUMBER}(?:[ \t]*일)?'
_DAY_LIST = re.compile(rf'[ \t]*(?:[가-힣]+[ \t]+){{0,6}}?({_DAY}(?:[ \t]*[·ㆍ‧,、][ \t]*{_DAY})*)')
_FULL_DATE = re.compile(r'(?<![\d-])([0-9]{4})[-./]([0-9]{1,2})[-./]([0-9]{1,2})(?![\d-])'
                        r'|(?m:^[ \t]*([0-9]{4})([0-9]{2})([0-9]{2})[ \t]*$)')


def dated_spans(text):
    """Yield valid dates with original offsets, without filling in ranges or absent years."""
    from datetime import date

    def parsed(year, month, day):
        parts = [int(value) if value.isascii() and value.isdecimal() else _SINO_DAYS.get(value, 0)
                 for value in (year, month, day)]
        try:
            return date(*parts)
        except ValueError:
            return None

    found = []
    for match in _FULL_DATE.finditer(text):
        value = parsed(*(item for item in match.groups() if item is not None))
        if value:
            found.append((value, match.start(), match.end()))
    for head in _MONTH.finditer(text):
        tail = _DAY_LIST.match(text, head.end(), min(head.end() + 120, len(text)))
        if not tail or not tail[1].endswith('일'):
            continue
        # Only list enumerated days. A range prefix followed by a range marker gives no list.
        if re.match(r'[ \t]*(?:[~∼–-]|부터)', text[tail.end():]):
            continue
        parts = re.split(r'\s*[·ㆍ‧,、]\s*', tail[1])
        days = [part.removesuffix('일').strip() if index == len(parts) - 1 or part not in _SINO_DAYS
                else part for index, part in enumerate(parts)]
        for day in days:
            value = parsed(head[1], head[2], day)
            if value:
                found.append((value, head.start(), tail.end()))
    return sorted(found, key=lambda item: (item[1], item[2], item[0]))


def missing_schedule_dates(topic, draft, sources):
    """Find dates for human coverage review only when the topic explicitly asks about a schedule."""
    if not draft.strip() or not re.search(r'일정|휴관|휴무|마감|운영일|개관일|날짜|기간', topic):
        return []
    present = {date for date, _, _ in dated_spans(draft)}
    expected = {date for source in sources for date, _, _ in dated_spans(source['text'])}
    return sorted(expected - present)



def basis(text):
    return dict(cycle='monthly' if re.search(r'매월|월\s*\d|월별', text) else
                'yearly' if re.search(r'연간|연\s*\d', text) else 'unspecified',
                person='household' if '가구' in text else 'person' if '1인' in text or '인당' in text else 'unspecified',
                limit=sorted(set(re.findall(r'최대|최소|이상|이하|미만|초과|기본|추가|조건부', text))),
                age_basis='만' if re.search(r'만\s*\d+\s*(?:세|[~∼–-])', text) else 'unspecified')


def assess_numbers_legacy(claim, excerpt):
    left, right = numeric_values(claim), numeric_values(excerpt)
    item_left, item_right = categories(claim), categories(excerpt)
    result = dict(status='needs_review', label='추가 확인 필요', differences=[],
                  claim_values=left, source_values=right,
                  reason='비교할 수치 또는 항목·조건·기준이 충분히 명확하지 않습니다.')
    if re.search(r'조건|경우|따라|소득|중위|별도|일부(?!터)|사업|유형|또는|혹은|아니|아닙|아닌|않', claim + ' ' + excerpt):
        return result
    if (len(item_left) != 1 or item_left != item_right or basis(claim) != basis(excerpt)):
        return result
    common = left.keys() & right.keys()
    # Partial range endpoints, mixed granularity, and multiple scalar values are ambiguous.
    for kind in sorted(common):
        a, b = left[kind], right[kind]
        if len(a) != len(b):
            continue
        if kind not in ('age', 'date') and len(a) != 1:
            continue
        if kind == 'date' and any(('일' in x) != ('일' in y) for x, y in zip(a, b)):
            continue
        if a != b:
            result['differences'].append(dict(kind=kind, claim=a, source=b))
    if result['differences']:
        result.update(status='suspected_mismatch', label='수치 불일치 의심',
                      reason='같은 항목·표면 기준에서 수치가 다릅니다. 원문 맥락을 직접 확인하세요.')
    elif common:
        result['reason'] = '수치가 같거나 단순 비교만으로 판단하기 어렵습니다. 조건·기준과 사실관계의 추가 확인이 필요합니다.'
    return result


def assess_numbers(claim, excerpt):
    from numeric_analysis import assess_numbers as current
    return current(claim, excerpt)
