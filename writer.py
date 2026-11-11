def generate_draft(topic: str, references: str, sources=None) -> str:
    """주제와 참고자료를 받아 예시 원고를 반환합니다.

    현재 예시 문장은 주제만 사용하며, 참고자료는 향후 생성 구현에서 활용합니다.
    """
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
