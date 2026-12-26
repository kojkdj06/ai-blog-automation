"""AI가 뒷받침한다고 본 원문 구절에 원고의 숫자 표현이 그대로 있는지 보는 규칙 (assisted_review에서만 쓴다).

- claim_points는 '50명'이라는 값이 있는지만 본다. 여기서는 그 값에 붙은 말(이상·최대·부터·△), 한글로 쓴 수(세 배·절반),
  시점(올해·매월), 예정인지 확정인지, 지역 이름을 더 본다.
- 걸린 문장은 틀렸다는 뜻이 아니라 사람이 직접 봐야 한다는 뜻이다. 애매하면 걸리게 한다.
- 항목끼리 숫자를 맞바꾼 문장(남성 63%·여성 37% ↔ 남성 37%·여성 63%)은 이 규칙으로 찾지 못한다. 외부 호출 없음.
"""
import re

from case_evidence import falls
from claim_points import _base_year, _same_quantity, quantities

# ---- 한글로 쓴 수 ------------------------------------------------------------------------------------------
_ONES = {'한': 1, '두': 2, '세': 3, '네': 4, '다섯': 5, '여섯': 6, '일곱': 7, '여덟': 8, '아홉': 9}
_TENS = {'열': 10, '스무': 20, '스물': 20, '서른': 30, '마흔': 40, '쉰': 50, '예순': 60, '일흔': 70, '여든': 80, '아흔': 90}
_COUNTERS = {'배': '배', '곱절': '배', '곳': '곳', '군데': '곳', '명': '명', '사람': '명', '개': '개', '가지': '가지', '건': '건',
             '번째': '회', '번': '회', '차례': '회', '시간': '시간', '달': '개월', '주': '주', '살': '세', '가구': '가구', '종': '종'}
_WORD_COUNT = re.compile(rf'(?<![가-힣])(?!세종)({"|".join(_TENS)})?({"|".join(_ONES)})?\s?({"|".join(_COUNTERS)})'
                         r'(?!에\s)(?![가-힣](?<![은는이가을를의에로으과와도만씩정류늘넘까부]))')
# (이 말이 원고에 있으면, 이 가운데 하나가 구절에도 있어야 한다)
_SAME_WORDS = tuple((re.compile(said), re.compile(also)) for said, also in (
    (r'절반|반토막', r'절반|반토막|(?<![\d.])50\s?(?:%|％|퍼센트)'),
    (r'과반', r'과반|절반\s?이상'),
    (r'갑절', r'갑절|(?:두|2)\s?배'),
    (r'유일', r'유일'),
    (r'최초|(?<![가-힣])첫(?!째)', r'최초|(?<![가-힣])첫|처음'),
    (r'매년|해마다', r'매년|해마다|연\s?\d|연간'), (r'매월|매달', r'매월|매달|(?<![가-힣\d])월\s?(?:최대\s?)?\d|다달이'),
    (r'매주', r'매주|주\s?\d+\s?(?:회|번)'), (r'매일|날마다', r'매일|날마다'),
    (r'상반기', r'상반기'), (r'하반기', r'하반기'),
    (r'지난달|전월', r'지난달|전월'), (r'이달|이번\s?달', r'이달|이번\s?달'), (r'다음\s?달|내달', r'다음\s?달|내달'),
    (r'(?<![가-힣])오늘', r'(?<![가-힣])오늘|금일'), (r'(?<![가-힣])어제', r'(?<![가-힣])어제|전날'),
))
_VAGUE = re.compile(r'(?<![가-힣])(?:수|몇)\s?[십백천만억조]\s?[만억조]?')
_FRACTION = re.compile(r'(\d+|[가-힣]{1,2})\s?분의\s?(\d+|[일이삼사오육칠팔구]|한|두|세)')
_YEARS = ((re.compile('올해|금년'), 0), (re.compile('내년'), 1), (re.compile('지난해|작년|전년'), -1))

_POINT, _PERCENT = re.compile(r'(?:%|％|퍼센트)\s?포인트'), re.compile(r'퍼센트|％')

# ---- 숫자에 붙은 말 ----------------------------------------------------------------------------------------
_TAIL = r'^[.\s]*(?:\([월화수목금토일]\)|\()?\s?'
_AFTER = tuple((re.compile(f'{_TAIL}(?:{pattern})'), bound) for pattern, bound in (
    (r'이상', '이상'), (r'이하|이내|한도|최대\)|내(?![가-힣])', '이하'), (r'미만', '미만'), (r'초과|(?:을|를|이|가)?\s?넘', '초과'),
    (r'부터|이후|[~∼〜–]', '부터'), (r'까지|이전', '까지')))
_BEFORE = re.compile(r'(?:(최소|적어도)|(최대|많게는|(?:한도|상한)액?(?:은|는)?\s?[:：]?))\s*(?:(?:월|연|하루|총|1?인당|가구당)\s*)*$')
_PERIOD = re.compile(r'(?<![가-힣])(?:(?P<월>매?월|매달|월평균)|(?P<연>연간?|매년|연평균)|(?P<일>하루|매일|일)|(?P<총>총))\s*(?:(?:최대|최소|평균|약)\s*)?$')
_PERIOD_WORD = {'월': re.compile(r'(?<![가-힣\d])매?월(?![가-힣])|매달'), '연': re.compile(r'(?<![가-힣])연간?(?![가-힣])|매년'),
                '일': re.compile(r'하루|매일')}
_RANGE_END = re.compile(r'[~∼〜–]\s*$')
_MINUS = re.compile(r'(?:[△▽▼−]\s?|(?<![\d가-힣A-Za-z%.)~\-])-)$')
# 두 값 사이의 글과 뒤 값 다음의 글. '3시간에서 1시간으로'는 범위가 아니라 바뀐 것이다.
_RANGE_WORDS = ((re.compile(r'^[^\d]{0,8}?[~∼〜–-]\s?$'), re.compile('')),
                (re.compile(r'^\s?(?:에서|부터)\s?$'), re.compile(r'\s?(?:까지|사이)')),
                (re.compile(r'^\s?이상\s?$'), re.compile(r'\s?이하')))
_OTHER_UNIT = re.compile(r'\s?여?\s?(?!은|는|이|가|을|를|의|에|로|와|과|도)([가-힣A-Za-z㎡㎢℃])')


def _ending(number):
    """받침이 number번째인 모든 글자. 8 = ㄹ('할'), 20 = ㅆ('했')."""
    return ''.join(chr(code) for code in range(0xAC00 + number, 0xD7A4, 28))


_PLANNED = re.compile(f'예정|[{_ending(8)}]\\s?(?:계획|방침)|기로\\s?[했하]|검토\\s?중')
_STILL_PLANNED = re.compile(r'기로|전망|목표|겠')
_DONE = re.compile(f'([가-힣]*(?![있겠])[{_ending(20)}])(?:습니)?다$')  # '지원했습니다' → '지원했'

# ---- 지역 --------------------------------------------------------------------------------------------------
_REGIONS = {name: re.compile(r'(?<![가-힣])(?:' + pattern + ')') for name, pattern in dict(
    서울='서울', 부산='부산', 대구='대구', 인천='인천', 광주='광주', 대전='대전', 울산='울산', 세종='세종(?!대왕)',
    경기=r'경기(?:도|\s?(?:남부|북부|지역))', 강원='강원', 충북='충북|충청북도', 충남='충남|충청남도', 전북='전북|전라북도',
    전남='전남|전라남도', 경북='경북|경상북도', 경남='경남|경상남도', 제주='제주').items()}


def difference(claim, excerpt, source=None):
    """원고 문장(소제목·인용 표기 제외)의 표현이 구절과 다르면 이유, 문제없으면 ''."""
    claim, excerpt = (_POINT.sub('%p', text) for text in (claim, excerpt))
    claim, excerpt = (_PERCENT.sub('%', text) for text in (claim, excerpt))  # 숫자 바로 뒤의 '이상'을 읽을 수 있게 맞춘다
    source = source or {}
    year = _base_year(source)
    return (_words(claim, excerpt, year) or _numbers(claim, excerpt, year) or _ranges(claim, excerpt)
            or _plan(claim, excerpt) or _region(claim, excerpt, source))


def _missing(text):
    return f'원문 구절에서 같은 표현을 찾지 못함: {text}'


def _words(claim, excerpt, year):
    for said, also in _SAME_WORDS:
        found = said.search(claim)
        if found and not also.search(excerpt):
            return _missing(found[0])
    packed = re.sub(r'\s', '', excerpt)
    for pattern in (_VAGUE, _FRACTION):
        for found in pattern.finditer(claim):
            if re.sub(r'\s', '', found[0]) not in packed:
                return _missing(found[0])
    for found, value, unit in _word_counts(claim):
        if not (any((value, unit) == other[1:] for other in _word_counts(excerpt))
                or any(q.value == value and q.unit in (unit, '') for q in quantities(excerpt))):
            return _missing(found)
    for word, offset in _YEARS:
        found = word.search(claim)
        if found and not word.search(excerpt) and not (year and any(
                q.unit == 'year' and q.value == year + offset for q in quantities(excerpt))):
            return _missing(found[0])
    return ''


def _word_counts(text):
    """'열두 곳' → ('열두 곳', 12, '곳')."""
    return [(m[0], _TENS.get(m[1], 0) + _ONES.get(m[2], 0), _COUNTERS[m[3]]) for m in _WORD_COUNT.finditer(text)
            if m[1] or m[2]]


def _bound(text, quantity):
    """숫자에 붙은 '이상·이하·미만·초과·부터·까지'. '최소'는 이상, '최대'·'까지'는 이하로 본다. 없으면 ''."""
    before, after = text[:quantity.start], text[quantity.end:]
    word = next((bound for pattern, bound in _AFTER if pattern.match(after)), '')
    if quantity.unit in ('date', 'year'):
        return word or ('까지' if _RANGE_END.search(before) else '')
    head = _BEFORE.search(before)
    if head:
        return '이상' if head[1] else '이하'
    return {'부터': '이상' if after.lstrip().startswith('부터') else '', '까지': '이하'}.get(word, word)


def _unit(text, quantity):
    """앱이 모르는 단위(톤·달러 등)는 바로 뒤 글자로 견준다."""
    if quantity.unit:
        return quantity.unit
    found = _OTHER_UNIT.match(text[quantity.end:])
    return found[1] if found else ''


def _numbers(claim, excerpt, year):
    available = quantities(excerpt, year)
    in_range = {(unit, value) for unit, low, high in _range_pairs(claim).keys() & _range_pairs(excerpt).keys()
                for value in (low, high)}
    for quantity in quantities(claim):
        same = [q for q in available if _same_quantity(quantity, q)]
        if not same:
            continue  # 구절에 없는 숫자는 claim_points가 찾는다
        if quantity.unit in ('date', 'year'):
            opposite = {'부터': '까지', '까지': '부터'}.get(_bound(claim, quantity))
            if opposite and all(_bound(excerpt, q) == opposite for q in same):
                return f'시작일인지 마감일인지가 원문 구절과 다름: {quantity.text}'
            continue
        same = [q for q in same if _unit(excerpt, q) == _unit(claim, quantity)]
        if not same:
            return f'숫자의 단위가 원문 구절과 다름: {quantity.text}'
        if quantity.unit == 'money' and not _same_period(claim, quantity, excerpt, same):
            return f'월·연·하루 같은 기준이 원문 구절과 다름: {quantity.text}'
        if quantity.unit == '일':
            lasting = lambda text, q: q.text.endswith('간') or text[q.end:].lstrip().startswith('동안')
            same = [q for q in same if lasting(excerpt, q) == lasting(claim, quantity)]
            if not same:
                return f'날짜인지 기간인지가 원문 구절과 다름: {quantity.text}'
        # 범위로 쓴 두 값은 앞뒤 순서와 값이 같은지 _ranges가 본다('19~34세' = '19세 이상 34세 이하').
        if (quantity.unit, quantity.value) not in in_range and all(_bound(excerpt, q) != _bound(claim, quantity) for q in same):
            return f'이상·이하·최대·최소 같은 말이 원문 구절과 다름: {quantity.text}'
        minus = lambda text, q: bool(_MINUS.search(text[:q.start]))
        if (all(minus(excerpt, q) for q in same) and not (minus(claim, quantity) or falls(claim))
                or minus(claim, quantity) and not any(minus(excerpt, q) for q in same) and not falls(excerpt)):
            return f'원문 구절의 빼기 표시(△·-)가 원고와 다름: {quantity.text}'
    return ''


def _same_period(claim, quantity, excerpt, same):
    """'월 20만 원'과 '연 20만 원'. 원문에 있는 기준이 원고에서 빠진 것도 다른 것으로 본다."""
    def period(text, q):
        found = _PERIOD.search(text[:q.start])
        return found.lastgroup if found else ''
    mine, theirs = period(claim, quantity), {period(excerpt, q) for q in same}
    if mine in theirs:
        return True
    if mine in ('', '총'):
        return bool(theirs & {'', '총'}) or not mine and bool(_PERIOD_WORD[min(theirs)].search(claim))
    return '' in theirs and bool(_PERIOD_WORD[mine].search(excerpt))


def _range_pairs(text):
    """'10~20분', '10분에서 20분까지', '10분 이상 20분 이하'처럼 범위로 이어진 두 값."""
    found = quantities(text)
    return {(a.unit, a.value, b.value): text[a.start:b.end] for a, b in zip(found, found[1:]) if a.unit == b.unit
            and (a.start == b.start or any(between.match(text[a.end:b.start]) and after.match(text[b.end:])
                                           for between, after in _RANGE_WORDS))}


def _ranges(claim, excerpt):
    here, there = _range_pairs(claim), _range_pairs(excerpt)
    values = {(q.unit, q.value) for q in quantities(claim)}
    for key, text in here.items():
        if key not in there and key[0] not in ('date', 'year'):
            return f'범위로 쓴 숫자가 원문 구절과 다름: {text}'
    for (unit, low, high), text in there.items():
        if unit not in ('date', 'year') and (unit, low, high) not in here and {(unit, low), (unit, high)} <= values:
            return f'원문 구절에서는 범위인 숫자: {text}'
    return ''


def _plan(claim, excerpt):
    done = _DONE.search(claim.rstrip(' .'))
    if done and done[1] not in excerpt and _PLANNED.search(excerpt) and not (_PLANNED.search(claim) or _STILL_PLANNED.search(claim)):
        return f'원문 구절은 예정·계획이라고 하는데 원고는 이미 한 일로 적음: {done[0]}'
    return ''


def _region(claim, excerpt, source):
    owner = f'{source.get("title") or ""} {source.get("publisher") or ""}'
    named = {name for name, pattern in _REGIONS.items() if pattern.search(excerpt)}
    for name, pattern in _REGIONS.items():
        found = pattern.search(claim)
        if found and name not in named and (named or not pattern.search(owner)):
            return _missing(found[0])
    return ''
