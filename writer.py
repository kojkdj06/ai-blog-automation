def generate_draft(topic: str, references: str, sources=None, *, manual_sources=None) -> str:
    """주제와 참고자료를 받아 예시 원고를 반환합니다.

    manual_sources가 전달되면 입력과 등록 구절을 사용하는 가상 생성기로 연결합니다.
    미전달 시 기존 Mock 예시 동작을 유지합니다.
    """
    if manual_sources is not None:
        return generate_mock_draft(build_generation_input(topic, references, manual_sources))
    if sources is not None:
        from validator import validate
        candidates = (
            "2026년 기본 지원 금액은 월 60만 원입니다.\n"
            "지원 대상은 만 19~34세이며 소득 조건이 존재합니다.\n"
            "온라인 신청 및 증빙서류 조건은 공식 신청 안내를 확인해야 합니다.\n"
            "앞으로의 확대 여부는 추가 근거가 필요합니다."
        )
        lines = []
        for line in candidates.splitlines():
            checks = validate(line, sources)
            prefix = "(보완필요) " if any(r['status'] != 'verified' for r in checks) else ""
            lines.append(prefix + line)
        return f"제목: {topic}\nMock 테스트 데이터 기반 예시 원고\n" + "\n".join(lines)
    return (
        f"제목: {topic}\n\n"
        f"안녕하세요. 오늘은 {topic}에 대해 이야기해 보겠습니다.\n\n"
        "이 주제에서 소개하고 싶은 내용을 여기에 작성해 보세요.\n"
        "직접 경험한 사례나 참고자료의 핵심 내용을 덧붙이면 좋습니다.\n\n"
        f"지금까지 {topic}에 대해 살펴보았습니다."
    )


def validate_generation_text(topic, references):
    """Shared text contract, independent of the selected generation path."""
    if type(topic) is not str or not topic.strip():
        raise ValueError('원고 주제를 입력하세요.')
    if type(references) is not str:
        raise ValueError('참고자료는 문자열이어야 합니다.')
    if len(topic) > 500 or len(references) > 10000:
        raise ValueError('주제는 500자, 참고자료는 10,000자 이내로 입력하세요.')


MAX_EXCERPT_CHARS = 8000


def build_generation_input(topic, references, manual_sources, *, max_chars=600):
    """Local-only input: unverified notes plus bounded source-linked text windows.

    A text that fits is passed whole. In a longer one a literal topic match chooses the
    window, moved back only as far as needed to fill it; otherwise use the beginning. This
    is deterministic clipping, not relevance ranking or evidence verification.
    No URLs are fetched. Raw source records never cross the generator boundary.
    """
    from manual_sources import validate_sources
    validate_generation_text(topic, references)
    validate_sources(manual_sources)
    if not manual_sources:
        raise ValueError('원문 텍스트가 있는 사용자 자료를 먼저 등록하세요. URL이나 참고자료 칸의 글만으로 원문을 확인하지 않습니다.')
    if type(max_chars) is not int or not 1 <= max_chars <= MAX_EXCERPT_CHARS:
        raise ValueError('자료당 전달 글자 수가 올바르지 않습니다.')
    if len(manual_sources) > 8:
        raise ValueError('원고 생성은 등록 자료 8개까지 지원합니다.')
    excerpts = []
    for row in manual_sources:
        # The noise-trimmed copy is what the model sees; offsets refer to it. Evidence review keeps using
        # the original `text` and hash. Rows without a trimmed copy behave exactly as before.
        text = row.get('clean_text') or row['text']
        found = text.find(topic.strip())
        start = min(max(found, 0), max(len(text) - max_chars, 0))
        end = min(len(text), start + max_chars)
        excerpts.append(dict(source_id=row['source_id'], source_sha256=row['sha256'],
                             title=row['title'][:200], excerpt=text[start:end], start=start, end=end,
                             context_before=text[max(0, start-100):start],
                             context_after=text[end:end+100], verification_status='unverified'))
    return dict(topic=topic, reference_notes=references, references_verified=False,
                evidence_excerpts=excerpts)


def generate_mock_draft(generation_input):
    """No AI client or network: visibly echo supplied windows for wiring checks."""
    lines = ['제목: ' + generation_input['topic'],
             '가상 생성 결과 — 실제 AI 생성·사실 검증 아님',
             '참고 메모 (미확인): ' + generation_input['reference_notes']]
    for source in generation_input['evidence_excerpts']:
        lines.append('[자료 ID: ' + source['source_id'] + '] ' + source['title'])
        lines.append('검토용 원문 구절 (미검증): ' + source['excerpt'])
    lines.append('게시 전 원문과 주장에 대한 별도 검토가 필요합니다.')
    return '\n\n'.join(lines)
