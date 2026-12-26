"""4단계 문장별 대조 도우미: 원고 문장에서 확인할 말을 뽑아 등록 원문 어디에 있는지 찾는다(표시 전용).

- 확인할 말 = 숫자·날짜, 대상(청년·소상공인 등), 기관·이름, 그 밖의 핵심 낱말.
- 낱말 모양만 비교한다. '있음'은 내용이 맞다는 뜻이 아니고 '못 찾음'도 틀렸다는 뜻이 아니다. 판정은 사람이 한다.
- 근거 후보(evidence_candidates)·판정·검수 기록·통과 조건을 읽거나 바꾸지 않는다. 저장하는 값도 없다.
- 외부 호출 없음.
"""
from collections import namedtuple
from decimal import Decimal
from functools import lru_cache
import re

from case_evidence import MARKER, cited_sources, split_inline_heading
from evidence_candidates import spans
from site_notice import is_page_control

EXTRA_PASSAGES = 2      # 고른 구절 말고 함께 보여 줄 구절 수(고른 구절이 없으면 하나 더)
SHORT_LINE = 30         # 이보다 짧은 소제목·항목 이름은 다음 줄과 이어서 보여 준다
MAX_PASSAGE = 400
MAX_WORDS = 12          # 한 문장에서 보여 줄 핵심 낱말 수
WEIGHT = {'number': 3, 'target': 3, 'name': 2, 'word': 1}

Point = namedtuple('Point', 'kind text places value')  # places: 문장 속 (시작, 끝)들. 같은 말이 두 번 나올 수 있다
Quantity = namedtuple('Quantity', 'unit value start end text')
Passage = namedtuple('Passage', 'source_id title text cited')
# state: here(고른 구절) / listed(함께 보여 준 구절) / other(원문 다른 곳) / outside(본문 밖) / missing
Finding = namedtuple('Finding', 'point state numbers original note')
Comparison = namedtuple('Comparison', 'findings passages')

# ---- 숫자·날짜 -------------------------------------------------------------------------------------------
_NUM = r'\d[\d,]*(?:\.\d+)?'
_RANGE = rf'(?:({_NUM})\s*[~∼〜–-]\s*)?'
_MONEY_PART = re.compile(rf'({_NUM})\s*([십백천])?\s*([조억만])?')
_MONEY = re.compile(rf'(?<![\d.,])(?=\d)(?:{_NUM}\s?[십백천]?\s?[조억만]\s?){{0,4}}(?:{_NUM}\s?[십백천]?\s?)?원(?![칙인본천격])'
                    rf'|(?<![\d.,]){_NUM}\s?[십백천]?\s?[조억](?:\s?{_NUM}\s?[십백천]?\s?[억만](?![가-힣]))?')
_ISO = re.compile(r'(?<![\d.])((?:19|20)\d{2})\s*[-./]\s*(\d{1,2})\s*[-./]\s*(\d{1,2})(?!\d)')
# '7.3.(금)'·'7.3.~7.5.'만 날짜로 읽는다. '3.5~4.2%' 같은 소수는 날짜가 아니다.
_DOTTED = re.compile(r'(?<![\d.])(\d{1,2})\.\s?(\d{1,2})(?:\.(?=\s?(?:[~∼〜–-]|부터|까지))|\.?(?=\s?\([월화수목금토일][)요,]))')
# 날짜 바로 뒤의 '~ 3. 31.'. 공고문의 신청 기간에서 뒤 날짜는 해를 적지 않는다.
_UNTIL = re.compile(r'\.?\s*(?:\([월화수목금토일]\))?\s*[~∼〜–-]\s*(\d{1,2})\.\s?(\d{1,2})(?!\d|\.\d)')
_ORDINAL = re.compile(r'제\s?(\d+)\s?([조항호회차])')  # '제89조'는 금액 89조가 아니다
_YEAR = re.compile(r'(?<!\d)((?:19|20)\d{2})\s*(?:회계연도|학?년도?)|[\'’‘](\d{2})\s*년도?')
_MONTH = re.compile(r'(?<!\d)(?:(\d{1,2})\s*[~∼〜–-]\s*)?(\d{1,2})\s*월(?:\s*(\d{1,2})\s*일)?')
_UNITS = ('개월', '개소', '가구', '세대', '시간', '분기', '단계', '가지', '주년', '년간', '일간', '주간', '%p', '%', '명', '인', '세', '살',
          '개', '곳', '건', '회', '차', '배', '호', '대', '종', '분', '주', '일', '년', '위', '권', '편', '점', '면', '석', '실', '동')
_COUNT = re.compile(rf'(?<![\d.,]){_RANGE}({_NUM})\s*(천|만|백만|십만)?\s*({"|".join(_UNITS)})?')
_BIG_COUNT = re.compile(rf'(?<![\d.,])({_NUM})\s?만\s?({_NUM})\s?(천)?\s?({"|".join(_UNITS)})')  # '21만 8000호'
_UNIT_NAMES = {'인': '명', '살': '세', '개소': '곳', '년간': '년', '일간': '일', '주간': '주'}
_SCALE = {None: 1, '': 1, '십': 10, '백': 100, '천': 1000, '만': 10 ** 4, '십만': 10 ** 5, '백만': 10 ** 6,
          '억': 10 ** 8, '조': 10 ** 12}
_RELATIVE_YEARS = (('내년', 1), ('올해', 0), ('금년', 0), ('지난해', -1), ('작년', -1))


def _number(text):
    return Decimal(text.replace(',', '')).normalize()


def _money(text):
    return sum((_number(n) * _SCALE[small] * _SCALE[big] for n, small, big in
                (match.groups() for match in _MONEY_PART.finditer(text))), Decimal(0)).normalize()


@lru_cache(maxsize=4096)
def quantities(text, base_year=None):
    """글 속 숫자·날짜를 값으로 읽는다. 금액은 원, '천/만' 명은 풀어서 비교한다. base_year가 있으면 '내년'도 연도로 읽는다."""
    text = text.replace('％', '%').replace('퍼센트포인트', '%p' + ' ' * 4).replace('퍼센트 포인트', '%p' + ' ' * 5)
    text = text.replace('%포인트', '%p' + ' ' * 2).replace('% 포인트', '%p' + ' ' * 3)
    text = text.replace('퍼센트', '%' + ' ' * 2)  # 위치가 어긋나지 않게 글자 수를 맞춘다
    found, taken = [], [False] * len(text)

    def add(match, unit, *values):
        if any(taken[match.start():match.end()]):
            return
        taken[match.start():match.end()] = [True] * (match.end() - match.start())
        shown = match[0].strip()
        found.extend(Quantity(unit, value, match.start(), match.start() + len(match[0].rstrip()), shown) for value in values)

    def until(start):
        match = _UNTIL.match(text, start)
        if match and 1 <= int(match[1]) <= 12 and 1 <= int(match[2]) <= 31:
            taken[start:match.end()] = [True] * (match.end() - start)
            found.append(Quantity('date', (int(match[1]), int(match[2])), match.start(1), match.end(2), text[match.start(1):match.end(2)]))

    for match in _ISO.finditer(text):
        add(match, 'date', (int(match[2]), int(match[3])))
        until(match.end())
        found.append(Quantity('year', int(match[1]), match.start(), match.start(1) + 4, match[1]))
    for match in _DOTTED.finditer(text):
        if 1 <= int(match[1]) <= 12 and 1 <= int(match[2]) <= 31 and not taken[match.start()]:
            add(match, 'date', (int(match[1]), int(match[2])))
            until(match.end())
    for match in _YEAR.finditer(text):
        add(match, 'year', int(match[1] or '20' + match[2]))
    for match in _MONTH.finditer(text):
        if int(match[2]) <= 12:
            add(match, 'date', *([(int(match[1]), None)] if match[1] else []),
                (int(match[2]), int(match[3]) if match[3] else None))
    for match in _ORDINAL.finditer(text):
        add(match, match[2] if match[2] in '회차' else '제' + match[2], _number(match[1]))
    for match in _MONEY.finditer(text):
        add(match, 'money', _money(match[0]))
    for match in _BIG_COUNT.finditer(text):
        add(match, _UNIT_NAMES.get(match[4], match[4]), _number(match[1]) * 10 ** 4 + _number(match[2]) * _SCALE[match[3]])
    for match in _COUNT.finditer(text):
        unit = _UNIT_NAMES.get(match[4], match[4]) or ''
        scale = _SCALE[match[3]]
        add(match, unit, *([_number(match[1]) * scale] if match[1] else []), _number(match[2]) * scale)
    if base_year:
        for word, offset in _RELATIVE_YEARS:
            for match in re.finditer(word + '도?', text):
                found.append(Quantity('year', base_year + offset, match.start(), match.end(), match[0]))
    return tuple(sorted(found, key=lambda q: q.start))


def _same_quantity(claim, source):
    if claim.unit == source.unit == 'date':
        return claim.value[0] == source.value[0] and claim.value[1] in (None, source.value[1])
    if 'date' in (claim.unit, source.unit) or claim.value != source.value:
        return False
    return claim.unit == source.unit or '' in (claim.unit, source.unit)


# ---- 대상·이름 -------------------------------------------------------------------------------------------
# 같은 줄의 말은 '비슷한 말'로 찾아 원문 표현을 함께 보여 준다. 같은 뜻인지는 사람이 본다.
_TARGETS = tuple(re.compile(pattern) for pattern in (
    r'청년층?', r'어르신|노인|고령(?!군)(?:자|층)?|노년층?', r'영유아|아동|어린이|유아|영아', r'소상공인|자영업자?',
    r'저소득층?|취약\s?계층|기초생활\s?수급자?|차상위\s?계층?', r'장애인', r'임산부|임신부|산모', r'신혼\s?부부', r'대학생|대학원생|학생',
    r'청소년', r'근로자|노동자|직장인|재직자', r'구직자|미취업자?|실업자|취업\s?준비생', r'농어민|농업인|어업인|농어업인|농민|어민|농가',
    r'중소기업', r'중견기업', r'대기업', r'한부모', r'다자녀', r'다문화', r'외국인', r'여성(?!가족)', r'학부모|양육자|부모', r'무주택자?',
    r'1인\s?가구', r'공무원|공직자', r'장병|군인', r'지방자치단체|지자체',
    r'국민(?!연금|권익|건강보험|은행|의\s?힘|신문|카드|투표|주권)|시민|주민(?!등록|센터|번호|세)|구민|도민',
))
_QUOTED = re.compile(r'[「『<《]([^「」『』<>《》\n]{2,30})[」』>》]|[“"]([^“”"\n]{2,30})[”"]|[‘\']([^‘’\'\n]{2,30})[’\']')
_LATIN = re.compile(r'(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9+-]{1,}')
_OFFICE = re.compile(r'[가-힣]{2,12}(?:위원회|공단|공사|재단|진흥원|연구원|개발원|정보원|협회|대학교|은행|특별시|광역시|특별자치[시도])'
                     r'|[가-힣]{2,8}(?:부|처|청)(?=[은는이가의와과에도,·(\s]|$)')
_NOT_OFFICE = {'정부', '일부', '전부', '내부', '외부', '본부', '대부', '세부', '상부', '하부', '중부', '남부', '북부', '동부', '서부', '간부',
               '학부', '여부', '근처', '대처', '상처', '조처', '출처', '거래처', '문의처', '신청', '요청', '시청', '접수처', '연락처', '판매처',
               '사용처', '구청', '도청', '군청', '교육부문', '공공부', '첨부', '납부', '기부', '당부', '정부부처', '각부처', '부처', '재신청'}
_ALIASES = {'ai': ('인공지능',), '인공지능': ('AI',)}

# ---- 낱말 -------------------------------------------------------------------------------------------------
_JOSA = re.compile(r'(?:으로부터|에서부터|에게서|으로서|으로써|에서는|에서도|에게는|에게도|으로는|으로도|까지는|까지도|부터는|이라는|이라고|에서|에게|으로|부터|까지|처럼|'
                   r'보다|마다|조차|이나|이며|이고|이자|에는|에도|에만|과의|와의|과는|와는|라는|라고|은|는|이|가|을|를|의|에|로|와|과|도|만|들|나)$')
_MEETING = re.compile(r'(?:국무|본|대책|장관|차관|정상|간부|점검|조정)회의$')
# '확정되면서'·'확대한다'처럼 하다·되다가 붙은 말은 앞의 명사만 남긴다.
_VERB_NOUN = re.compile(r'^([가-힣]{2,}?)(?:시키|시켰|하|했|되|됐|해|돼|한|된|할|될|함|됨|합|됩)(?:[가-힣]{0,5})$')
_PREDICATE = re.compile(r'(?:다|며|면서|면|아|어|워|여|던|는데|려고|도록|거나|지만|고자|므로|게|히|적|적인|스러운|로운|있는|없는|같은|싶은|높은|낮은|많은|적은|'
                        r'새로|따라|통해|위해|대한|위한|관한|의한|인한|따른|[아어해]야|[아어]질|[가-힣]{2}(?<![보광신사공창재권최])고|[맞갖]춘)$')
_VERB_STEM = re.compile(r'^[가-힣]?[가-힣](?:하|꾸|쓰|르|받|높|낮|늘|줄|넓|나가|들이|보이|높이|만드)$')
_COMMON = frozenset((
    '이번 이를 이에 이는 이러 그러 이런 그런 통해 위해 대해 대한 위한 따라 따른 관련 관해 다양 경우 정도 때문 가장 모두 함께 또한 특히 이후 이전 현재 최근 '
    '앞으로 기존 주요 전체 각종 그동안 그리고 하지만 더욱 매우 눈길 관심 모습 의미 부분 내용 사항 방안 방식 방법 예정 전망 설명 강조 가능 필요 중요 자세 구체 '
    '구체적 적극 적극적 이상 이하 미만 초과 평균 기준 이용 활용 진행 추진 실시 마련 제공 제시 포함 해당 여러 모든 하나 먼저 다음 우선 직접 바로 계속 다시 '
    '우리 자신 스스로 사람 사실 상황 결과 과정 단순 단계 수준 넘어 비롯 바탕 중심 역할 분야 대상 기간 금액 신청 있습 없습 것으로 것입 것이 이들 해서 '
    '주로 와의 등을 등의 등이 등에 등은 등과 등으로 등도 앞으로 누구나 하나 거의 서로 그대로 대로 점검 확인 발표 공개 소개 정리 살펴 알아 이처럼 아울러 한편 반면 때마 누구 무엇 어떤 얼마 매년 매월 올해 내년 지난해 작년 금년').split())


def _strip_josa(word):
    """조사를 뗀다. 뗀 뒤 두 글자가 안 되면 더 짧은 조사로 본다('앞으로도' → '앞으로')."""
    if _MEETING.search(word):
        return word
    for start in range(2, len(word)):
        if _JOSA.fullmatch(word[start:]):
            return word[:start]
    return word


def _word_stem(word):
    """원고 낱말에서 원문과 견줄 명사만 남긴다. 풀이말·흔한 말은 ''."""
    stem = _strip_josa(word)
    match = _VERB_NOUN.match(word)
    if match:
        stem = match[1]
    elif _VERB_STEM.match(stem) and stem != word or _PREDICATE.search(word):
        return ''
    if stem.endswith('들') and len(stem) > 2:
        stem = stem[:-1]
    if len(stem) < 2 or stem in _COMMON or word in _COMMON or _strip_josa(word) in _COMMON or stem[:2] in ('이러', '그러', '다양', '있습', '없습'):
        return ''
    return stem


def _squash(text):
    return re.sub(r'[\s·ㆍ‧,]', '', text).casefold()


@lru_cache(maxsize=512)
def points(claim):
    """문장에서 확인할 말. 위치는 원고 문장 글자 그대로의 위치다. 인용 표기 [자료 ID: …]는 뺀다."""
    text = MARKER.sub(lambda m: '\n' * len(m[0]), claim)
    # 문장 앞에 붙은 소제목의 낱말은 문장의 주장이 아니다. 소제목 경계는 추정이라 숫자·대상·이름은 앞쪽에서도 찾는다.
    heading = split_inline_heading(text)[0]
    after_heading = len('## ' + heading) if heading else 0
    taken = [False] * len(text)
    found = {}

    def add(kind, start, end, value):
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        if start >= end or any(taken[start:end]):
            return
        taken[start:end] = [True] * (end - start)
        key = (kind, tuple(q[:2] for q in value) if kind == 'number' else value)
        first = found.get(key)
        found[key] = (first._replace(places=first.places + ((start, end),)) if first
                      else Point(kind, claim[start:end], ((start, end),), value))

    # '1인 가구'·따옴표 이름 속 숫자를 숫자로 따로 떼지 않도록 이름과 대상을 먼저 잡는다.
    for match in _QUOTED.finditer(text):
        group = next(i for i in (1, 2, 3) if match[i])
        if not quantities(match[group]):
            add('name', match.start(group), match.end(group), match[group])
    for pattern in _TARGETS:
        for match in pattern.finditer(text):
            add('target', match.start(), match.end(), pattern.pattern)
    grouped = {}
    for quantity in quantities(text):
        grouped.setdefault((quantity.start, quantity.end), []).append(quantity)
    for (start, end), values in grouped.items():
        add('number', start, end, tuple(values))
    for match in _OFFICE.finditer(text):
        name = match[0]
        if name not in _NOT_OFFICE and not (match.start() and re.match(r'[가-힣]', text[match.start() - 1])):
            add('name', match.start(), match.end(), name)
    for match in _LATIN.finditer(text):
        add('name', match.start(), match.end(), match[0])
    words = 0
    for match in re.compile(r'[가-힣]{2,}').finditer(text, after_heading):
        stem = _word_stem(match[0])
        if stem and words < MAX_WORDS and not any(taken[match.start():match.end()]):
            before = len(found)
            add('word', match.start(), match.start() + len(stem), stem)
            words += len(found) - before
    return tuple(sorted(found.values(), key=lambda p: p.places[0]))


@lru_cache(maxsize=1024)
def _loose(needle):
    # 짧은 낱말은 붙어 있을 때만 찾는다. 띄어쓰기를 무시하면 '민생'이 '국민 생활'에서 잡힌다.
    letters = [re.escape(ch) for ch in needle if not re.match(r'[\s·ㆍ‧,]', ch)]
    loose = '|(?<![가-힣A-Za-z0-9])' + r'[\s·ㆍ‧,]*'.join(letters) if len(letters) >= 4 else ''
    if re.match(r'[A-Za-z]', needle):
        exact = rf'(?<![A-Za-z]){re.escape(needle)}(?![A-Za-z])'
    else:
        # 낱말 중간에서는 '추경예산'·'본예산'처럼 앞말이 따로 설 때만 찾는다('과정의'의 '정의'는 아니다).
        exact = rf'(?:(?<![가-힣])|(?<=[가-힣]{{2}})|(?<=[본총신재각전현])){re.escape(needle)}'
    return re.compile(exact + loose, re.IGNORECASE)


def _locate(needle, text):
    """띄어쓰기·가운뎃점 차이를 무시하고 찾은 원문 그대로의 (시작, 끝). 없으면 None."""
    match = _loose(needle).search(text)
    return match.span() if match else None


def locate(point, text, base_year=None):
    """확인할 말이 이 글에 있으면 (시작, 끝, 비고). 비고는 표현이 다를 때 원문 표현. 없으면 None."""
    if point.kind == 'number':
        available = quantities(text, base_year)
        together = {}
        for quantity in available:
            together.setdefault((quantity.start, quantity.end), []).append(quantity)
        whole = next((group for group in together.values()
                      if all(any(_same_quantity(value, q) for q in group) for value in point.value)), None)
        available = whole or available
        hits = [next((q for q in available if _same_quantity(value, q)), None) for value in point.value]
        if None in hits:
            return None
        start, end = min(h.start for h in hits), max(h.end for h in hits)
        original = ' '.join(text[start:end].split())
        if end - start > 40:  # 두 끝값이 멀리 떨어져 있으면 첫 값만 칠하고 둘 다 적는다
            start, end, original = hits[0].start, hits[0].end, ', '.join(dict.fromkeys(h.text for h in hits))
        return start, end, '' if _squash(original) == _squash(point.text) else original
    if point.kind == 'target':
        hits = list(re.finditer(point.value, text))
        if not hits:
            return None
        same = next((h for h in hits if _squash(h[0]) == _squash(point.text)), hits[0])
        original = same[0]
        close = _squash(original) in _squash(point.text) or _squash(point.text) in _squash(original)
        return same.start(), same.end(), '' if close else original
    exact = _locate(point.value, text)
    if exact:
        return (*exact, '')
    for alias in _ALIASES.get(point.value.casefold(), ()):
        other = _locate(alias, text)
        if other:
            return (*other, alias)
    # '지원책' → '지원'처럼 앞부분만 같은 낱말은 비슷한 말로만 표시한다. 이름은 줄여 찾지 않는다.
    if point.kind == 'word' and len(point.value) >= 3:
        part = _locate(point.value[:-1], text)
        if part:
            return (*part, text[part[0]:part[1]])
    return None


# ---- 원문 구절 --------------------------------------------------------------------------------------------
def _body(source):
    """사이트 메뉴·안내를 뺀 정리본이 있으면 그것을 쓴다(메뉴의 '청년정책'이 근거처럼 잡히지 않게)."""
    return source.get('clean_text') or source['text']


def _base_year(source):
    match = re.match(r'(\d{4})', source.get('published_at') or '')
    return int(match[1]) if match else None


# '◆ 청년'처럼 기호로 시작하거나, '지원 금액'처럼 숫자·마침표가 없는 아주 짧은 줄.
_HEADING = re.compile(r'[◆◇■□●○▲△▶▷※☞<\[【〈-]|[^\d.!?。]{1,15}$')


@lru_cache(maxsize=64)
def _passages(body):
    """원문을 문장 단위 구절로 나눈다. 짧은 소제목은 다음 줄과 잇고, '인쇄하기 목록' 같은 버튼 글자는 뺀다."""
    parts, rows, seen = [part for part in spans(body) if not is_page_control(part[2])], [], set()
    for index, (start, end, line) in enumerate(parts):
        if end - start < SHORT_LINE and _HEADING.match(line) and index + 1 < len(parts):
            end = parts[index + 1][1]
        text = ' '.join(body[start:min(end, start + MAX_PASSAGE)].split())
        if text not in seen:
            seen.add(text)
            rows.append(text)
    return tuple(rows)


def _overlaps(text, shown):
    a, b = _squash(text), _squash(shown)
    return bool(b) and (a in b or b in a)


def compare(claim, excerpt, sources):
    """원고 문장, 화면에 고른 구절(없으면 ''), 등록 자료 → 확인할 말마다 있는 곳과 함께 볼 원문 구절."""
    rows = tuple((s['source_id'], s['title'], _body(s), s['text'], s.get('publisher') or '', s.get('published_at') or '',
                  _base_year(s)) for s in sources)
    return _compare(claim, excerpt, rows)


@lru_cache(maxsize=256)
def _compare(claim, excerpt, sources):
    wanted = points(claim)
    cited = cited_sources(claim)
    owner = next((row for row in sources if excerpt and _squash(excerpt) in _squash(row[3])), None)
    here = {p: locate(p, excerpt, owner[6] if owner else None) for p in wanted} if excerpt else {}
    covered = {p for p, hit in here.items() if hit}
    pool = []
    for sid, title, body, _, _, _, year in sources:
        for order, text in enumerate(_passages(body)):
            hits = {p for p in wanted if locate(p, text, year)}
            if hits and not _overlaps(text, excerpt):
                pool.append((Passage(sid, title, text, not cited or sid.casefold() in cited), hits, order))

    def score(entry, missing):
        passage, hits, order = entry
        return (sum(WEIGHT[p.kind] for p in hits & missing), passage.cited, sum(WEIGHT[p.kind] for p in hits),
                passage.text.endswith('.'), -order)

    chosen, limit, left = [], EXTRA_PASSAGES + (not excerpt), set(wanted) - covered
    while pool and len(chosen) < limit:
        best = max(pool, key=lambda entry: score(entry, left))
        if sum(WEIGHT[p.kind] for p in best[1] & left) < 2 or len(best[1]) < 2 and not excerpt:
            # 새로 확인할 말이 거의 없으면 문장과 많이 겹치는 구절만 더 보여 준다.
            best = max(pool, key=lambda entry: score(entry, set()))
            if sum(WEIGHT[p.kind] for p in best[1]) < 4 or len(best[1]) < 2:
                break
        chosen.append(best)
        left -= best[1]
        pool = [entry for entry in pool if not _overlaps(entry[0].text, best[0].text)]

    findings = []

    def year_note(original, year):
        relative = any(original.startswith(word) for word, _ in _RELATIVE_YEARS)
        return f'발행일 {year}년 기준' if relative else ''

    for point in wanted:
        if point in covered:
            original = here[point][2]
            findings.append(Finding(point, 'here', (), original, year_note(original, owner and owner[6])))
            continue
        numbers = tuple(n for n, entry in enumerate(chosen, 1) if point in entry[1])
        if numbers:
            passage = chosen[numbers[0] - 1][0]
            year = next(row[6] for row in sources if row[0] == passage.source_id)
            original = locate(point, passage.text, year)[2]
            findings.append(Finding(point, 'listed', numbers, original, year_note(original, year)))
            continue
        findings.append(_elsewhere(point, excerpt, chosen, sources, cited))
    return Comparison(tuple(findings), tuple(entry[0] for entry in chosen))


def _elsewhere(point, excerpt, chosen, sources, cited):
    for sid, title, body, _, _, _, year in sorted(sources, key=lambda row: row[0].casefold() not in cited):
        for text in _passages(body):
            hit = locate(point, text, year)
            if hit:
                around = '…' + text[max(0, hit[0] - 15):hit[1] + 25].strip() + '…'
                uncited = cited and sid.casefold() not in cited
                return Finding(point, 'other', (), hit[2], ('인용하지 않은 자료 · ' if uncited else '') + around)
    for _, title, _, _, publisher, published, _ in sources:
        if locate(point, f'{title}\n{publisher}\n{published}'):
            return Finding(point, 'outside', (), '', '자료 제목·기관·발행일에만 있음')
    for _, _, _, full, _, _, year in sources:
        if locate(point, full, year):
            return Finding(point, 'outside', (), '', '본문 밖(메뉴·안내 글)에만 있음')
    note = ''
    if point.kind == 'number':
        # 못 찾은 숫자는 화면에 보이는 구절의 같은 종류 숫자를 옆에 적어 바로 견주게 한다.
        unit = point.value[0].unit
        nearby = [q.text for text in (excerpt, *(entry[0].text for entry in chosen)) for q in quantities(text)
                  if q.unit == unit and unit]
        note = '원문 구절에는 ' + ', '.join(list(dict.fromkeys(nearby))[:3]) if nearby else ''
    return Finding(point, 'missing', (), '', note)


def marks(comparison, text, source):
    """원문 구절에서 색을 칠할 자리: (시작, 끝, 상태). 고른 구절에 있던 말은 here, 새로 찾은 말은 listed."""
    rows, base_year = [], _base_year(source or {})
    for finding in comparison.findings:
        hit = locate(finding.point, text, base_year)
        if hit and finding.state in ('here', 'listed'):
            rows.append((hit[0], hit[1], finding.state))
    return rows


def claim_marks(comparison):
    return [(start, end, f.state) for f in comparison.findings for start, end in f.point.places]


def coverage(claim, excerpt, source):
    """구절 하나가 담은 확인할 말의 무게. 앱이 고른 근거가 없을 때 먼저 보여 줄 구절을 고르는 데만 쓴다."""
    year = _base_year(source or {})
    # 무게가 같으면 제목 줄보다 마침표로 끝나는 온전한 문장을 먼저 보여 준다.
    return sum(WEIGHT[p.kind] for p in points(claim) if locate(p, excerpt, year)), excerpt.rstrip().endswith('.')
