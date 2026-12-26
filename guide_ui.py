"""Static user guide shown as the first menu item. No file access, no network calls."""

STEPS = (
    ('home', '1단계. 주제 정하기', (
        '"블로그 주제"를 100자 이내로 적습니다.',
        '"참고자료" 칸은 비워 둡니다. 한 글자라도 있으면 AI 전송이 막힙니다.',
        '저장은 자동입니다. 화면 맨 위에 "자동 저장됨"과 저장한 시각이 나옵니다.',
        '앱을 껐다 켰으면 "이어서 하기"를 눌러 마지막 작업부터 이어서 합니다.',
    )),
    ('sources', '2단계. 자료 모으기', (
        '순서: "자료 찾기" → 체크 확인 → "선택 자료 수집" → 3단계에서 등록 자료 선택.',
        '"자료 찾기"를 누르면 공식 기관 자료가 먼저 체크된 목록이 나옵니다. (누를 때마다 Tavily 1회·1크레딧, 한 달 100회까지 무료)',
        '체크를 확인하고 "선택 자료 수집"을 누릅니다. 이 버튼까지 눌러야 자료가 등록됩니다. 자료는 2~3건이면 충분합니다.',
        '직접 아는 주소가 있으면 URL 칸에 붙여 넣고 "실제 웹 원문 수집 활성화"를 켠 뒤 "웹 원문 일괄 수집·등록"을 누릅니다.',
        '아래쪽 검색 공급자는 처음부터 Tavily입니다. 화면을 열기만 해서는 검색하지 않고, "Tavily 검색 1회 승인" → '
        '"Tavily 검색 실행"을 눌러야 1회 검색합니다(예상 1크레딧). 결과의 "원문 수집 URL로 선택"은 주소를 URL 칸에 넣기만 하니 '
        '"웹 원문 일괄 수집·등록"까지 누릅니다.',
        'Mock(가짜 연습 자료)은 접힌 "시험용(고급) · Mock 검색으로 바꾸기" 안에 있습니다. 실제 글에는 쓰지 않습니다.',
    )),
    ('draft', '3단계. 원고 만들기', (
        '"AI 원고 생성에 사용할 등록 자료"에서 2단계에서 등록한 자료를 고릅니다. 목록이 비었으면 2단계로 돌아갑니다.',
        '"동의하고 원고 생성"을 한 번만 누릅니다. (앱 상한 하루 10건이지만 출력 한도 때문에 원고는 하루 약 4건)',
        '실패해도 다시 누르지 말고 화면의 안내 문구를 먼저 읽습니다.',
        '생성 후 나오는 "자동 점검 요약"을 훑어봅니다. 이 요약은 사실 검증이 아닙니다.',
    )),
    ('final_simple', '4단계. 검수하고 게시용 원고 받기', (
        '문장마다 원문 발췌(왼쪽)와 원고 문장(오른쪽)을 비교해 "일치" 또는 "수정 필요"를 누릅니다.',
        '모두 끝나면 "최종 검수 완료", 이어서 "게시용 원고 만들기"를 누릅니다.',
        '틀린 문장은 그 줄의 "이 문장 고치기"에서 바로 고치고 "수정 저장"을 누릅니다. 근거 연결은 자동으로 다시 됩니다.',
        '원고를 고치면 검수가 풀리니 다시 확인합니다. 3단계 원고 칸에서 고쳤다면 "근거 다시 연결"을 누릅니다.',
        '검수한 내용도 자동으로 저장됩니다. 중간에 앱을 꺼도 1단계에서 "이어서 하기"를 누르면 그 자리부터 이어서 검수합니다.',
    )),
)

BLOGGER = (
    '게시용 원고를 복사해 Blogger 새 글에 붙여 넣습니다.',
    '"대표 이미지 만들기" → "이미지 내려받기"로 받은 파일을 Blogger 글쓰기의 이미지 삽입 → 업로드로 본문 맨 위에 넣습니다.',
    '라벨을 정하고 미리보기를 확인한 뒤 직접 게시합니다. 공개 게시는 항상 사람이 합니다.',
    '붙여 넣는 대신 "AI블로그-Gemini무료-Blogger초안-실행"으로 켜고, 고급 메뉴 "Blogger 비공개 초안 저장"에서 같은 내용을 '
    '비공개 초안으로 보낼 수도 있습니다. 이때도 이미지·라벨·게시는 Blogger에서 직접 합니다.',
)

TROUBLE = (
    '다른 프로그램이 뜬다: 8501 포트를 쓰는 다른 앱을 먼저 끄고 다시 실행합니다.',
    '자료 수집이 실패한다: 로그인이 필요한 곳, http 주소, 너무 큰 페이지는 다른 출처를 씁니다.',
    '마지막 글자까지 저장하려면: 글을 쓴 뒤 칸 바깥을 한 번 누르고 화면 맨 위의 "자동 저장됨" 시각이 바뀌는지 봅니다. '
    '칸 안에 커서가 있는 동안 친 글은 아직 저장되지 않습니다.',
    'AI가 원고를 만드는 동안에는 앱을 끄지 않습니다. 화면에 나오기 전의 원고는 저장되지 않습니다.',
    '잘못 고친 채로 자동 저장됐다: 1단계의 "자동 저장 전 상태로 되돌리기"를 펼쳐 "이전 상태로 되돌리기"를 누릅니다.',
    '자세한 확인이 필요하면: 왼쪽 아래 "고급 메뉴 보기"를 켜면 사실 검토·최종 검수(고급) 화면이 보입니다.',
)

RULES = (
    '전화번호·이메일·주민번호·키를 주제나 자료에 넣지 않습니다.',
    '무료 한도 안에서만 씁니다: AI 요청 하루 10건(원고만 만들면 약 4건)·한 달 100건, 자료 찾기 한 달 100회. 유료로 바꾸지 않습니다.',
)


HELP_LABEL = '이 단계 사용법'
HELP_FOOTER = '전체 사용설명서는 왼쪽 메뉴 "0. 사용설명서"에 있습니다.'


def step_help(st, page):
    """Folded per-step reminder drawn from the same STEPS text as the full guide."""
    for step, title, lines in STEPS:
        if step == page:
            with st.expander(f'{HELP_LABEL} ({title})', expanded=False):
                st.markdown('\n'.join(f'{number}. {line}' for number, line in enumerate(lines, 1)))
                st.caption(HELP_FOOTER)
            return


def render(st, open_step):
    """open_step(page) draws a button that moves to that step."""
    st.header('사용설명서')
    st.write('주제를 정하면 공개된 자료를 모으고, AI가 그 자료로 블로그 초안을 씁니다. '
             '사람은 원문과 원고가 맞는지 확인하고, 마지막 게시는 직접 합니다.')
    st.caption('왼쪽 메뉴의 번호 순서대로 진행합니다. 각 화면 맨 아래 "다음 단계" 버튼으로도 넘어갈 수 있습니다.')
    st.caption('하는 법을 잊었으면 각 단계 화면 맨 위의 "' + HELP_LABEL + '"을 펼쳐 그 단계 요령만 다시 볼 수 있습니다.')
    for page, title, lines in STEPS:
        with st.container(key='card_guide_' + page):
            st.subheader(title)
            st.markdown('\n'.join(f'{number}. {line}' for number, line in enumerate(lines, 1)))
            open_step(page)
    with st.container(key='card_guide_blogger'):
        st.subheader('5단계. Blogger에 올리기 (사람이 직접)')
        st.markdown('\n'.join(f'{number}. {line}' for number, line in enumerate(BLOGGER, 1)))
    st.subheader('문제가 생겼을 때')
    st.markdown('\n'.join('- ' + line for line in TROUBLE))
    st.subheader('지켜야 할 것')
    st.markdown('\n'.join('- ' + line for line in RULES))
