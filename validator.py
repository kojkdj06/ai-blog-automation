"""지정된 Mock 주장만 비교하는 규칙 기반 검증. 외부 사실 검증이 아님."""
import re


def evaluate_sources(sources):
    guidance = {
        '공식기관': '공식 자료의 적용 연도·원문 여부·조건·동일 사업 여부를 함께 확인. 출처 유형만으로 사실을 확정하지 않음.',
        '언론': '보도 내용과 공식 원문의 일치 여부 확인 필요.',
        '개인 블로그': '참고자료로 활용하되 공식 원문 교차확인 필요.',
    }
    return [dict(source_id=s['id'], priority=1 if s['original'] else 2,
                 reason=f"{s['published_at']} 발행 / {s['applicable_year']} 적용 / {s['policy']} / {s['conditions']} / 원문={s['original']}. " + guidance.get(s['source_type'], '출처와 공식 원문의 조건을 추가 확인.')) for s in sources]


def validate(text, sources):
    official = [s for s in sources if s['original'] and s['applicable_year'] == '2026' and s['policy'] == '가상 청년 구직 지원']
    base = max(official, key=lambda s: s['published_at']) if official else None
    results = []
    def add(claim, kind, status, reason, ids):
        results.append(dict(claim=claim, error_type=kind, status=status, reason=reason, source_ids=ids))
    if not sources:
        add(text or '자료 검색', 'missing_sources', 'insufficient', '검색 결과 없음. 추가 자료가 필요합니다.', [])
        return results
    if not base:
        add('2026년 지원 조건', 'missing_official', 'insufficient', '해당 연도 공식 원문이 없어 검증 완료로 처리할 수 없습니다.', [s['id'] for s in sources])
    if any(s['id'] == 'C' for s in sources):
        add('조건에 따라 최대 월 70만 원 가능', 'conditional_amount', 'review_needed', '개인 블로그의 조건부 주장. 별도 사업·추가 지원 조건을 공식 원문에서 확인해야 합니다.', ['C'] + ([base['id']] if base else []))
    if base:
        add('2026년 기본 월 60만 원, 만 19~34세, 소득 조건 존재', 'source_baseline', 'verified', '가상 동일 사업의 2026년 공식 원문 B 기준. 2025년 A는 적용 연도가 다릅니다.', [base['id']])
    for sentence in filter(None, re.split(r'(?<=[.!?])\s*|\n+', text)):
        found = False
        ids = [base['id']] if base else []
        def check(kind, mismatch, reason):
            nonlocal found
            found = True
            add(sentence, kind, 'review_needed' if mismatch and base else ('verified' if base else 'insufficient'), reason if base else '공식 원문 부족. 조건 확인 필요.', ids)
        for amount in re.findall(r'(\d+)\s*만\s*원', sentence):
            check('amount', int(amount) != 60, '공식 기본 금액은 월 60만 원입니다. 70만 원은 조건부 주장으로 추가 확인 필요.' if int(amount) != 60 else '공식 기본 금액 60만 원과 일치.')
        ages = re.search(r'19\s*세?\s*(?:부터|[~∼-])\s*(\d+)\s*세', sentence)
        if ages:
            check('age', int(ages[1]) != 34, '공식 연령은 만 19~34세입니다.' )
        if re.search(r'소득\s*(?:조건|제한)(?:은|이|도)?\s*(?:없|불필요)', sentence):
            check('income', True, '공식 자료 B에는 소득 조건이 존재합니다. 소득 및 추가 신청 자격 확인이 필요합니다.')
        if any(x in sentence for x in ['관계없이', '누구나', '모든 청년', '조건 없']):
            check('eligibility', True, '소득 조건이 존재하며 구직 상태·신청 자격 확인이 필요합니다.')
        if '서류' in sentence:
            found = True
            add(sentence, 'documents', 'review_needed', 'D는 증빙서류 제출 필요. 블로그 또는 원고와 상충하므로 공식 신청 안내 재확인 필요.', [s['id'] for s in sources if s['id'] in ('C','D')])
        uncertain = any(x in sentence for x in ['추가 근거', '확인이 필요', '확정할 수 없', '단정할 수 없'])
        definite_future = re.search(r'(?:반드시|무조건|확실히)\s*(?:인상|증가|확대)', sentence)
        if definite_future and not uncertain:
            found = True
            add(sentence, 'future_prediction', 'insufficient', '미래 지원금 인상·증가·확대를 확정할 수 있는 근거가 없습니다. 추가 확인이 필요합니다.', [])
        elif not uncertain and any(x in sentence for x in ['앞으로', '전망', '미래', '지속적으로 확대']):
            found = True
            add(sentence, 'future', 'review_needed', '과거 50→60만 원 증가만으로 미래 확대를 뒷받침할 수 없습니다.', [s['id'] for s in sources if s['id'] in ('A','B')])
        if not found:
            add(sentence, 'uncovered', 'insufficient', '사전 정의된 규칙으로 검증하지 못하는 문장입니다. 별도 검토 필요.', [])
    return results


def needs_revalidation(current, checked):
    return current != checked
