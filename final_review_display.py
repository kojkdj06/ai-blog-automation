"""Read-only card summaries from selected sentences and registered excerpts."""
from datetime import date
import re
from html import escape

from evidence_candidates import spans
from numeric_analysis import amount_value, numeric_values
from policy_identity import same_year_exclusion

NUMBER_FIELDS = {
    'amount': ('금액', r'\d[\d,. \t억만천백십]*원'),
    'people': ('인원', r'\d[\d,.]*\s*(?:천|만)?\s*명'),
    'households': ('가구 수', r'\d[\d,.]*\s*(?:천|만)?\s*가구'),
    'percent': ('비율', r'\d[\d,.]*\s*(?:%|％|퍼센트)'),
}
PAYMENT_BASIS = r'\d+\s*(?:인|가구)\s*당|한 사람당|개인당|인당|가구당|매월|월별|매년|연간|일회성|일시금|최대|최소|한도|이상|이하|미만|초과|조건부|총액|월\s*(?=\d)'
COUNT_BASIS = r'권역별|지역별|(?:신청|선정|선발|모집|문의)\s*(?:인원|규모)|총\s*(?=\d)'
DATE = r'(?:(?<!\d)\d{4}[-./]\d{1,2}[-./]\d{1,2}(?!\d)|(?:\d{4}년\s*)?\d{1,2}월\s*\d{1,2}일)'
SCOPE_FIELDS = {
    '거주 요건': r'[가-힣]+(?:특별시|광역시|시|군|구|도)(?:에)?\s*거주(?:자|\s*요건)?',
    '연령 요건': r'(?:만\s*)?\d+\s*(?:세?\s*(?:[~∼–-]|부터)\s*(?:만\s*)?\d+\s*)?세(?:\s*(?:이상|이하|미만|초과))?',
    '자격 요건': r'미취업\s*청년|재직\s*근로자|미취업|재직|중위소득[^,.;。\n]{0,80}|청년|대학생|구직자|소상공인',
    '제외 조건': r'(?:같은 해\s*)?(?:동일\s*사업|중복)?\s*(?:수혜자|기수혜자)[^,.;。\n]{0,80}?(?:제외|신청\s*불가)[^,.;。\n]*|제외\s*대상[^,.;。\n]{0,80}',
}
PRIVACY_PATTERNS = {
    '이메일': r'[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}',
    '구분 기호가 있는 전화번호': r'(?<!\d)(?:\+82[- ]?)?0(?:10|[2-6]\d?)[- ]\d{3,4}[- ]\d{4}(?!\d)',
    '주민등록번호 형태': r'(?<!\d)\d{6}\s*-\s*[1-8]\d{6}(?!\d)',
    '라벨이 있는 이름·주소·계좌번호': r'(?:성명|이름|주소|계좌번호)\s*[:：]\s*[^,;。\n]{1,40}',
}


# Only complete known forms can be compared as equivalent. Matching isolated
# numbers never permits dropping any qualifier, negation, exception or other text.
_LABEL = r'\s*(?:은|는|[:：])\s*'
_END = r'(?:입니다)?[.。]?'
_AMOUNT = re.compile(r'지원\s*(?:금액|금)' + _LABEL +
                     r'(?P<basis>1\s*인\s*당|한 사람당|개인당|총액)\s*(?P<limit>최대|최소)?\s*'
                     r'(?P<value>\d[\d,. 억만천백십]*)\s*원' + _END)
_HEADCOUNT = re.compile(r'(?P<basis>모집|선정|선발|신청|문의)\s*인원' + _LABEL +
                        r'(?P<value>\d+|\d{1,3}(?:,\d{3})+)\s*명' + _END)
_DATE_RANGE = re.compile(r'(?P<basis>신청|접수)\s*기간' + _LABEL +
                         r'(?P<year>\d{4})년\s*(?P<month>\d{1,2})월\s*(?P<day>\d{1,2})일'
                         r'(?:\s*[~∼–-]\s*|부터\s*)(?:(?P<end_year>\d{4})년\s*)?'
                         r'(?P<end_month>\d{1,2})월\s*(?P<end_day>\d{1,2})일(?:까지)?' + _END)
_TARGET = re.compile(r'(?P<basis>지원|신청)\s*대상' + _LABEL +
                     r'(?P<locality>[가-힣]+(?:특별시|광역시|시|군|구|도))(?:에\s*거주하는|\s+거주)\s+'
                     r'만\s*(?P<low>\d{1,3})(?:세)?\s*(?:[~∼–-]\s*|부터\s*(?:만\s*)?)'
                     r'(?P<high>\d{1,3})세(?:까지의)?\s+'
                     r'(?P<group>미취업\s*청년|재직\s*청년|재직\s*근로자|미취업\s*구직자)' + _END)


def _claim_fields(text):
    if match := _AMOUNT.fullmatch(text):
        if sum(char.isdigit() for char in match['value']) > 18:
            return None
        value = amount_value(match['value'].strip())
        if value is not None:
            return 'amount', {'지원금': value + '원', '지급 기준': '총액' if match['basis'] == '총액' else '1인당',
                              '한도': match['limit'] or '별도 표기 없음'}
    if match := _HEADCOUNT.fullmatch(text):
        return 'count', {'집계 기준': match['basis'] + ' 인원', '인원': match['value'].replace(',', '') + '명'}
    if match := _DATE_RANGE.fullmatch(text):
        # An implicit end year is limited to an ordered range in that same year.
        try:
            start = date(int(match['year']), int(match['month']), int(match['day']))
            end = date(int(match['end_year'] or match['year']), int(match['end_month']), int(match['end_day']))
        except ValueError:
            return None
        if start <= end:
            return 'dates', {'기간 종류': match['basis'] + ' 기간', '시작일': str(start), '종료일': str(end)}
    if match := _TARGET.fullmatch(text):
        low, high = int(match['low']), int(match['high'])
        if low <= high:
            return 'target', {'대상 종류': match['basis'] + ' 대상', '거주 요건': match['locality'],
                              '연령 요건': f'만 {low}~{high}세', '자격 요건': match['group'].replace(' ', '')}
    if same_year_exclusion(text):
        return 'exclusion', {'제외 조건': '같은 해 동일 사업 수혜자'}
    return None


def compare_claim(claim, excerpt):
    """Compare complete text or a positively identified form with all of its qualifiers."""
    left, right = (' '.join(text.split()) for text in (claim, excerpt))
    if left == right:
        return 'same_text', ()
    a, b = _claim_fields(left), _claim_fields(right)
    if not a or not b or a[0] != b[0]:
        return 'needs_context', ()
    differences = tuple((field, value, b[1][field]) for field, value in a[1].items() if value != b[1][field])
    return ('different_values', differences) if differences else ('same_form', ())

def _matches(pattern, text):
    return list(dict.fromkeys(m.group().strip() for m in re.finditer(pattern, text)))


def _date_fields(text):
    dates = list(re.finditer(DATE, text))
    result = {'기준 연도': _matches(r'\d{4}\s*년|(?<!\d)\d{4}(?=[-./]\d{1,2}[-./]\d{1,2})', text),
              '기간 길이': _matches(r'\d+\s*(?:개월|일간|년간)', text)}
    for earlier, later in zip(dates, dates[1:]):
        if re.fullmatch(r'\s*(?:[~∼–-]|부터)\s*', text[earlier.end():later.start()]):
            result.setdefault('시작일', []).append(earlier.group().strip())
            result.setdefault('종료일', []).append(later.group().strip())
            label = '신청 기간' if re.search(r'신청|접수|마감', text) else '기간'
            result.setdefault(label, []).append(text[earlier.start():later.end()].strip())
    if '시작일' in result:
        return result
    for m in dates:
        tail = text[m.end():]
        label = ('종료일' if re.match(r'\s*(?:까지|마감)', tail) else
                 '시작일' if re.match(r'\s*(?:부터|시작)', tail) else '날짜')
        result.setdefault(label, []).append(m.group().strip())
    return result


def _scope_fields(text):
    result = {label: _matches(pattern, text) for label, pattern in SCOPE_FIELDS.items()}
    result['그 밖의 조건'] = _matches(
        r'(?:자격|조건|예외)\s*[:：]\s*[^,.;。\n]{1,80}', text)
    if result['제외 조건']:
        # Preserve exception/negation and continuation clauses in their original sentence.
        result['제외 조건'] = [sentence for _, _, sentence in spans(text)
                              if re.search(SCOPE_FIELDS['제외 조건'], sentence)]
        result['자격 요건'] = [v for v in result['자격 요건']
                             if not any(v in excluded for excluded in result['제외 조건'])]
    return result


def _number_label(kind, claim, excerpt):
    if kind == 'amount' and re.search(r'지원\s*(?:금액|금)|학습비', claim + excerpt):
        return '지원금'
    if kind == 'people':
        qualifiers = _matches(r'(?:모집|선발|선정|신청|문의)\s*(?=인원|규모)', claim + ' ' + excerpt)
        labels = {part.strip() for part in qualifiers}
        if len(labels) == 1:
            return next(iter(labels)) + ' 인원'
    return NUMBER_FIELDS[kind][0]


def _row(label, left, right, *, equal_label='표현 일치', equivalent=None):
    equal = equivalent if equivalent is not None else left == right
    if not left or not right:
        result = '발췌에서 미확인'
    elif equal:
        result = equal_label
    else:
        result = '차이 있음 · 직접 확인'
    return {'항목': label, '원고': ' · '.join(left) or '—', '원문': ' · '.join(right) or '—', '비교 결과': result}


def comparison_rows(item, pairs):
    rows = []
    for sentence, candidate in pairs:
        claim, excerpt = sentence['text'], candidate['excerpt']
        same_form = compare_claim(claim, excerpt)[0] == 'same_form'
        if item == 'numbers':
            left_values, right_values = numeric_values(claim), numeric_values(excerpt)
            for kind, (_, pattern) in NUMBER_FIELDS.items():
                left, right = _matches(pattern, claim), _matches(pattern, excerpt)
                if left or right:
                    equal = bool(left_values.get(kind)) and left_values[kind] == right_values.get(kind)
                    rows.append(_row(_number_label(kind, claim, excerpt), left, right,
                                     equal_label='수치 일치', equivalent=equal))
            for label, pattern in (('지급 기준 및 한도', PAYMENT_BASIS), ('집계 기준', COUNT_BASIS)):
                left_basis, right_basis = _matches(pattern, claim), _matches(pattern, excerpt)
                if left_basis or right_basis:
                    rows.append(_row(label, left_basis, right_basis, equal_label='같은 의미 · 표기 차이', equivalent=True)
                                if same_form and left_basis and right_basis and left_basis != right_basis
                                else _row(label, left_basis, right_basis))
            continue
        describe = {'dates': _date_fields, 'scope': _scope_fields}[item]
        left, right = describe(claim), describe(excerpt)
        for label in dict.fromkeys((*left, *right)):
            a, b = left.get(label, []), right.get(label, [])
            if a or b:
                rows.append(_row(label, a, b, equal_label='같은 의미 · 표기 차이', equivalent=True)
                            if same_form and a and b and a != b else _row(label, a, b))
    return [dict(row) for row in dict.fromkeys(tuple(row.items()) for row in rows)]


def personal_hints(title, draft):
    return list(dict.fromkeys(row[3] for row in privacy_findings(title, draft)))[:20]


def privacy_findings(title, draft):
    return sorted((area, match.start(), label, match.group().strip())
                  for area, text in (('제목', title), ('본문', draft))
                  for label, pattern in PRIVACY_PATTERNS.items()
                  for match in re.finditer(pattern, text))


def comparison_table(rows):
    # All evidence is rendered as text, including strings that contain markup.
    fields = ('항목', '원고', '원문', '비교 결과')
    markup = ['<style>.final-comparison{width:100%;table-layout:fixed;margin:0}'
              '.final-comparison td,.final-comparison th{overflow-wrap:anywhere;'
              'white-space:pre-wrap;vertical-align:top;padding:.35rem}'
              '.final-comparison th:first-child{width:18%}.final-comparison th:last-child{width:22%}'
              '</style><table class="final-comparison"><thead><tr>',
              ''.join(f'<th scope="col">{field}</th>' for field in fields), '</tr></thead><tbody>']
    for row in rows:
        markup.extend(('<tr>', ''.join(f'<td>{escape(row[field])}</td>' for field in fields), '</tr>'))
    return ''.join((*markup, '</tbody></table>'))


def basis_draft(rows, pairs):
    if rows:
        lines = [f'{row["항목"]}: 원고 {row["원고"]} / 원문 {row["원문"]} · {row["비교 결과"]}'
                 for row in rows]
    else:
        lines = [f'원고: {row["text"]} / 원문: {candidate["excerpt"]}' for row, candidate in pairs]
    return '\n'.join(lines)[:500]
