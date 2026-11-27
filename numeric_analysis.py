"""Structured, conservative numeric comparison. Never factual verification."""
from decimal import Decimal
import re

from candidate_analysis import numeric_values as legacy_values, categories, basis
from policy_identity import identity

NUMBER = r'(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
UNITS = {'억': 100000000, '천만': 10000000, '백만': 1000000, '십만': 100000,
         '만': 10000, '천': 1000, '백': 100, '십': 10, None: 1}


def normalized(value):
    return format(value.normalize(), 'f')


def amount_value(expression):
    total = Decimal(0)
    previous = Decimal('Infinity')
    position = 0
    for match in re.finditer('(' + NUMBER + r')\s*(천만|백만|십만|억|만|천|백|십)?', expression):
        if expression[position:match.start()].strip():
            return None
        multiplier = UNITS[match[2]]
        if multiplier >= previous:
            return None
        total += Decimal(match[1].replace(',', '')) * multiplier
        previous = multiplier
        position = match.end()
    return normalized(total) if position and not expression[position:].strip() else None


def numeric_values(text):
    values = legacy_values(text)
    values.pop('amount', None)
    money = []
    for match in re.finditer(r'(?<![\dA-Za-z.,])\d[\d,.\s억만천백십]*원', text):
        value = amount_value(match[0][:-1].strip())
        if value is None:
            values['ambiguous_amount'] = ['단위 또는 표기 불명확']
        else:
            money.append(value)
    if money:
        values['amount'] = sorted(set(money))
    for key, pattern in [('percent', '(' + NUMBER + r')\s*(?:%|퍼센트)'),
                         ('people', '(' + NUMBER + r')\s*(천|만)?\s*명'),
                         ('households', '(' + NUMBER + r')\s*(천|만)?\s*가구')]:
        found = []
        for match in re.finditer(r'(?<![\dA-Za-z.,])' + pattern, text):
            multiplier = 1 if key == 'percent' else {None: 1, '천': 1000, '만': 10000}[match[2]]
            value = Decimal(match[1].replace(',', '')) * multiplier
            if key != 'percent' and value != value.to_integral_value():
                values['ambiguous_count'] = ['인원 단위 불명확']
            found.append(normalized(value))
        if found:
            values[key] = sorted(set(found))
    return values


def item(text):
    found = set()
    if re.search(r'소득', text):
        found.add('income')
    if re.search(r'재산', text):
        found.add('assets')
    if re.search(r'(신청|선정|선발|모집|문의)\s*(?:인원|규모)|정원', text):
        found.add('headcount')
    original = categories(text)
    if found & {'income', 'assets'} and not re.search(r'지원\s*금액|지원금|수당|지급\s*액', text):
        original.discard('amount')
    return found | original


def scope(text):
    count = re.search(r'(신청|선정|선발|모집|문의)\s*(?:인원|규모)|정원', text)
    return dict(base=basis(text), count=(count[1] or '정원') if count else '',
                region='regional' if '권역별' in text or '지역별' in text else 'total' if re.search(r'총\s*(?:선발|선정|인원)', text) else '',
                income='median' if '중위소득' in text.replace(' ', '') else 'average' if '평균소득' in text.replace(' ', '') else '',
                assets='financial' if re.search(r'금융\s*재산', text) else 'total' if re.search(r'총\s*재산', text) else '')


def assess_numbers(claim, excerpt):
    left, right = numeric_values(claim), numeric_values(excerpt)
    result = dict(status='needs_review', label='추가 확인 필요', differences=[], claim_values=left, source_values=right,
                  reason='비교할 항목·사업·단위·조건이 충분히 명확하지 않습니다.')
    if identity(claim, excerpt)['status'] in ('different', 'uncertain'):
        return result
    if re.search(r'조건|경우|따라|별도|일부(?!터)|유형|또는|혹은|아니|아닙|아닌|않', claim + ' ' + excerpt):
        return result
    # Do not silently take the last endpoint or partially parse unsupported units.
    if re.search(r'[~∼–-]\s*\d[\d,.\s]*(?:(?:억|만|천)\s*)?(?:원|명|%|퍼센트)', claim + ' ' + excerpt):
        return result
    a, b = item(claim), item(excerpt)
    if len(a) != 1 or a != b or scope(claim) != scope(excerpt):
        return result
    if any(k.startswith('ambiguous_') for k in left.keys() | right.keys()):
        return result
    # The item must have a shared primary value, not merely the same calendar year.
    allowed = {'income': {'percent', 'amount'}, 'assets': {'amount'}, 'headcount': {'people', 'households'},
               'amount': {'amount'}, 'target': {'age', 'year'}, 'application_period': {'date', 'year'},
               'support_period': {'duration'}}
    common = left.keys() & right.keys()
    primary = common & allowed.get(next(iter(a)), set())
    if not primary:
        return result
    if any(k not in ('age', 'date') and (len(left[k]) != 1 or len(right[k]) != 1) for k in primary):
        return result
    if ('age' in left) != ('age' in right):
        return result
    if (('people' in left) != ('people' in right) or ('households' in left) != ('households' in right)):
        return result
    for kind in sorted(common):
        x, y = left[kind], right[kind]
        if len(x) != len(y) or (kind not in ('age', 'date') and len(x) != 1):
            continue
        if kind == 'date' and any(('일' in u) != ('일' in v) for u, v in zip(x, y)):
            continue
        if x != y:
            result['differences'].append(dict(kind=kind, claim=x, source=y))
    if result['differences']:
        result.update(status='suspected_mismatch', label='수치 불일치 의심',
                      reason='같은 표면 항목·사업·기준에서 정규화한 값이 다릅니다. 원문과 조건을 직접 확인하세요.')
    else:
        result['reason'] = '수치가 같거나 확정 비교가 어렵습니다. 사실 검증 완료가 아니며 추가 확인이 필요합니다.'
    return result
