# AI Blog Automation 로드맵 (2026-12-10 기준)

목표: 사람인·잡코리아 등 이력서에 첨부할 포트폴리오 블로그(KOJ AI Portfolio, koj-aiportfolio.blogspot.com).
사무·행정·경영지원 직무. 주제는 공공 정책에 한정하지 않음. 방문자 확보가 아니라 채용 담당자가 링크로 확인하는 용도.

## 현재 기준
- main = cf2025d (운영 전환 전, 유지). 태그 v3.0.4(13a68b5), v3.1.0-rc.3(21ae940).
- release/v3.1.0-rc.3 = 12/09 기준 [공식] 판정 규칙(28a8f61)과 메뉴 간소화(완료 11번, 3a5e6a6)까지 포함. 이전: 완료 9·10번(48e5a6c, f8529c1, 12/07) 위에 간편 검수 브랜치(claude/project-thread-q40nj9, b0e81ce까지)를 병합 커밋으로 합친 뒤 --ff-only 반영 (12/08, 사용자 승인). v310은 release 브랜치로 전환.
- 집 PC 클론 E:\CODEX\ai-blog-automation: 테스트는 `.venv\Scripts\python.exe -m unittest discover -s tests`(시스템 Python엔 의존성 없음). .venv에 requirements-blogger.txt 설치됨(12/07).
- feature/simple-final-review = 간편 최종 검수 화면 + 문장 대조·상충 표시·핵심 요약 개선(b0e81ce). 위 병합으로 release에 포함.
- feature/simplify-2c = 5b3a37e (release와 동일).
- 폴더: E:\AI-Blog-Operation-v310 = 개발·운영 후보(이 저장소). E:\AI-Blog-Operation-v304 = 기존 운영본(수정 금지).
  백업: E:\AI-Blog-Backup-v304, D:\AI-Blog-Backup-v304-copy. E:\AI-Blog-Acceptance-v304\github-sync\repo 는 오래된 클론(212852f, 사용 안 함).

## 사용자 결정 (유지)
- 무료 운영. 유료 API 자동 전환·결제 수단 등록 금지. Gemini 무료(gemini-3.5-flash-lite, 앱 한도 일 10/월 100), Tavily 무료(Researcher, 결제 수단 없음, 앱 한도 월 100회).
- 사람 확인은 "요약 확인 + 최종 검수"만. Gemini 전송은 "동의하고 원고 생성" 버튼 1회 = 호출 1회. 공개 게시 버튼은 사람이 직접.
- Blogger는 비공개 초안까지 자동화 예정(2-3), 공개 게시는 사람.
- 발행 플랫폼은 Blogger 유지(네이버·티스토리는 공식 글쓰기 API 없음).
- 키 저장: Gemini·Tavily 모두 DPAPI, %LOCALAPPDATA%\AIBlogAutomation\ 아래(저장소·data 밖).
- 자동 테스트(사용자 승인 12/06): 외부 호출 없는 오프라인 테스트(tests/run_offline.py)는 Claude가 묻지 않고 직접 돌린다. 단, 필수적인 부분은 사용자에게 코멘트한다: 실패와 원인, 기존 테스트를 고친 경우와 이유, 건너뛴 검증, 사용자 데이터 변경 여부. 실제 외부 호출·유료 API·data 수정이 들어가는 테스트는 따로 묻는다.
- 작업 공간: 집 PC Claude Code가 주 작업 공간(설계·구현·검수). 보안·외부 연결·검수 통과 조건이 바뀌는 작업은 Opus로 독립 검토. Blogger 연결(2-3)은 claude.ai 프로젝트 대화에서도 독립 검수.

## 완료
1. 자료 수집 실행기, 복구 잔여본 수정, 더블클릭 실행 파일 (12/04)
2. Gemini 키 DPAPI 저장 84837f7 (12/05)
3. 간소화 1차 3dafbfe: Gemini 기본값, 자료 자동 선택, 요청 자동 준비, 게시용 원고
4. 간소화 2-1 4bd295f, c83a727, 1d6d623: URL 일괄 수집, 출처·발행일 자동, 본문 정리(clean_text), 전달 분량 공유 배분(자료당 최대 4,000자), 1버튼 동의, 생성 후 근거 탐색·4A·품질 자동 + 요약 카드, https·연락처·UUID 오탐 수정, 원고 분량·구성 지시, 출력 상한 4096
5. 간소화 2-1b 6fd0a3c, 2146575: 근거 자동 연결(lexical_v8, case_evidence.py), 사례 글 관련성 판정, 소제목·문단 분리, 글 종류별 안내 문구, 출처 번호 문단 끝 1회, 핵심 요약 박스, 비교표(값 수식어 보존), 재게시 출처 원 기관 병기
6. 간소화 2-2 1abb049, 69cee36: Tavily "자료 찾기"(api.tavily.com만 추가 허용, 매달 무료 확인, 월 100회), 401/403 구분, User-Agent. 실제 검색 성공(12/06)
7. 첫 실제 글 게시 (12/05): https://koj-aiportfolio.blogspot.com/2026/12/ai-ai.html (라벨 "AI 활용 사례")
8. 주제 오탐 수정 5b3a37e (12/06, release 반영): 주제는 단어 목록(_WORDS)으로 막지 않고 연락처·주민번호 형식·키/토큰·로컬 경로만 차단. 참고 메모는 strict 유지. 테스트: 해당 주제로 prepare_generation 성공(네트워크 0건), 전화·이메일·주민번호·키·경로가 섞이면 계속 차단. 전체 회귀 1006개 OK(skipped 5). 실제 실행에서 해당 주제로 원고 생성 성공(12/06). 안전 검사 완화이므로 Opus 독립 검토 권장(미실시).
9. 주제 안전 검사 보강 (12/07, 브랜치 claude/project-thread-v7zljn, 12/07 release 반영): 5b3a37e 독립 검토(Opus)의 권장 1·2.
   Gemini로 보내는 주제는 100자 이내(긴 설명·원문 차단), Tavily 검색어에도 주제와 같은 검사(연락처·주민번호 형식·키·로컬 경로) 적용,
   단어만 있는 주제('개인정보' 등)는 계속 허용. tests/test_topic_safety.py 4개 추가. 클라우드(Linux) Mock 전체 회귀 1010개 OK. Windows 회귀·실제 실행 미확인.
   검토의 향후 과제(하이픈 없는 번호·전각 @ 미탐, Gemini 의미 검토 경로 strict로 개인정보 주제 글 검토가 막힐 가능성-추정)는 미반영.
10. Tavily 공식 출처 우선 (12/07, 같은 브랜치, 12/07 release 반영): 요청에 include_domains(공식 도메인)+include_domains_mode 'prefer'
   (제한이 아니라 우선 노출, 다른 사이트도 계속 나옴), exclude_domains(개인 블로그·카페·SNS 플랫폼, 검색 결과에서만 제외·URL 직접 입력 수집은 그대로),
   max_results 5→10(basic 1크레딧 유지, Tavily 문서 기준), 후보 표시 최대 8건(공식 먼저·기본 체크는 기존대로). 검색어 자동 보강은 비정책 주제를 해칠 수 있어 하지 않음.
   tests/test_tavily_official_preference.py 3개. 클라우드 Mock 전체 회귀 1013개 OK.
   집 PC(Windows) Mock 전체 회귀 1076개 OK(skipped 5), release 병합 후에도 동일, data 해시 전후 동일.
   실제 검색 3회(12/07, 3크레딧, 원장 7/100): 청년도약계좌·기초연금·근로장려금 주제 모두 후보 8건 전부 공식 도메인, 블로그·SNS 0건, 400 거부 없음.
   하위 도메인(job.gg.go.kr, basicpension.mohw.go.kr 등)도 우선 노출됨. 단 검색 1위는 3회 모두 비공식(후보 정리에서 뒤로 감).

9. 두 번째 글 게시 (12/08): https://koj-aiportfolio.blogspot.com/2026/12/ai-ai_0893159338.html
   제목 "공공부문 AI 윤리기준과 생성형 AI 개인정보 처리 기준 정리"(원래 주제의 "수칙"과 본문이 어긋나 제목만 수정, 원고는 12/06 재생성본 그대로, Gemini 추가 호출 0회).
   간편 최종 검수로 검수 → 게시용 원고 → 사람이 Blogger에 붙여 넣고 직접 게시. 라벨 "정책·제도 정리", "AI". 핵심 요약 3번째 줄은 Blogger에서 주어 보완 권고(반영 여부 미확인).
10. 간편 검수·게시용 원고 개선 (12/08, b0e81ce, 브랜치 claude/project-thread-q40nj9. 사용자 승인 후 v310의 feature/simple-final-review에 --ff-only 반영, push 안 함): 두 번째 글 검수 중 사용자 의견 반영.
   - 간편 검수 문장 대조: "등록 원문 발췌(근거) → 원고(확인할 문장)" 순서·화살표(render_pair source_first, 다른 화면은 기존 순서 유지).
   - 자료 간 상충: 앱 의견마다 해당 원고 문장·원문 발췌를 함께 표시(이전엔 문구만 있어 "원문이 없다"로 보임), 쉬운 설명 문구. 비교 대상이 없을 때 설명 보강.
   - 게시용 원고 핵심 요약: '이번·이를·특히…'처럼 앞 문장에 기대는 문장은 같은 절의 홀로 서는 문장보다 뒤로(대안이 없으면 여전히 사용). 실제 두 번째 글로 확인: 3번째 줄이 "개인정보보호위원회는 …"으로 바뀜.
   - tests/test_review_layout_and_summary.py 7개. 관련 테스트(simple_review 17·simplify_2d 27·evidence_candidates 18) OK. 집 PC Mock 전체 회귀 1095개 OK(skipped 5). 앱 화면: 문장 대조의 원문 → 원고 배치를 사용자가 확인(12/08). 상충 칸 새 표시는 화면 미확인.
   - 주의: feature/simple-final-review는 release의 9·10번(48e5a6c, f8529c1)보다 앞에서 갈라짐 → release 반영 시 병합 필요(사용자 승인 후).

11. 사용설명서 첫 탭·메뉴 간소화 (12/09, 브랜치 claude/project-thread-4wliar 8735d48, release cc38f81 기준): 사용자 결정 "B안 + 다음 단계 버튼".
   - release 반영(12/09, 사용자 승인 "1번으로 반영해"): release가 이미 [공식] 판정(28a8f61, 6414872)으로 앞서 있어 --ff-only 불가 → 8735d48을 release 위에 cherry-pick한 새 커밋 3a5e6a6으로 반영(충돌 없음, 기존 커밋 불변). main 미반영.
   - 사이드바 기본 메뉴 5개: 0. 사용설명서 / 1. 주제 정하기(home) / 2. 자료 모으기(sources) / 3. 원고 만들기(draft) / 4. 검수·게시용 원고(final_simple). 시작 화면은 1. 주제 정하기.
   - "고급 메뉴 보기" 스위치를 켜면 사실 검토·품질 평가·최종 검수(고급)·Blogger 비공개 초안 저장·환경 설정이 추가로 보임. 숨은 화면으로 이동(다음 권장 행동 버튼 등)하면 스위치 자동 켜짐, 고급 화면에서 끄면 1단계로 돌아감.
   - 사용설명서(guide_ui.py): 정적 글 + 단계별 "화면으로" 버튼. 외부 호출·파일 읽기/쓰기 없음. 각 단계(설명서·1·2·3) 화면 맨 아래 "다음 단계: … →" 버튼(기존 go_to·방문 보호 사용).
   - 내부 화면 키(home 등)·저장 형식 불변. 테스트 지원(app_test_support)은 기존 경로 테스트에서 고급 메뉴를 켠 상태로 시작(advanced=True 기본), 화면 이름 바뀐 1곳(test_workspace_navigation '2. 자료 모으기 화면 열기') 수정.
   - tests/test_guide_menu.py 6개(기본 메뉴·설명서 무부작용·다음 단계 이동·고급 스위치·숨은 화면 이동·설명서 버튼 이름 실제 존재). 클라우드(Linux) Mock 전체 회귀 1045개 OK. 집 PC Windows: 브랜치 단독 1108개 OK, release 반영본(3a5e6a6) 1108개 OK(skipped 5, 실패 0). 실제 화면은 사용자가 브랜치로 확인(12/09).

12. 단계별 접는 사용법 칸 (12/10, 브랜치 claude/project-thread-titze6 ebd319f, release 20ccdfa 기준): 사용자 의견 "다른 탭에서 사용법을 잊으면 첫 탭으로 가야 해 불편".
   - release 반영(12/10, 사용자 승인 "추천대로 해줘"): 4번 주제 변경 안내(02be8bc)를 --ff-only로 얹은 뒤 ebd319f를 병합 커밋으로 반영. 코드 충돌 없음, ROADMAP만 문서 충돌 → release 쪽 내용을 유지하고 이 항목을 추가해 해결. main 미반영.
   - 1~4단계 화면 맨 위(제목 바로 아래)에 기본으로 접힌 "이 단계 사용법 (N단계 …)" 칸. 내용은 사용설명서와 같은 문구(guide_ui.STEPS)를 그대로 써서 어긋나지 않음. 칸 끝에 '전체 사용설명서는 왼쪽 메뉴 "0. 사용설명서"' 안내.
   - 사용설명서 화면에 이 칸 안내 한 줄 추가. 고급 메뉴 화면은 범위 밖(향후 확장). 화면 이동 보호·검수 처리 불변.
   - tests/test_guide_menu.py 2개 추가. 클라우드 Mock 전체 회귀 1047개 OK. 집 PC Windows 브랜치 단독 1047개 OK(skipped 5).

## 다음 작업 (우선순위 순)
1. 간편 최종 검수 화면: 구현 완료(feature/simple-final-review, 12/06). 남은 일 = ① (재검토 완료, 권장 2건 수정함) ② 앱에서 두 번째 글로 직접 확인 ③ release 반영(사용자 승인 후 --ff-only).
   - Opus 독립 검토(12/06, df34696): release 반영 보류 권고. 회귀 1020 OK(skipped 5).
     - [필수·수정함] AI 검토 실패 기록(pending_items)이 있어도 간편 화면은 알리지 않고 manual로 통과시킴(재현됨). → 수정: 화면 상단 오류 표시 + 남은 확인에 "AI 검토 실패 항목 직접 검토 필요(고급 화면)". 고급 화면에서 사람이 쓴 manual 기록이 있어야 완료되며, 그 기록은 덮어쓰지 않음.
     - [필수·수정함] 앱이 감지한 의심 사항(coverage issues: numeric_review 수치 불일치, AI 비교 '모순 의심' 등)을 source·numbers·dates·scope에서 보여 주지 않음(재현됨). → 수정: 문장 줄마다 의심 사항 표시(앱이 고른 근거 기준). 판정에 그때 본 의심 사항을 함께 저장하고, 의심 사항이 바뀌면 판정 무효. 기록 근거에 "앱 경고 n건 확인 후 판정"·"앱 경고가 있던 문장 n건 포함" 남김. 관련 문장 없는 항목 문구는 "앱 분류상 … 관련 문장 없음"으로 정정.
     - 수정 후 제한: AI 실패가 있으면 반려 기록도 간편 화면에서 막힘(고급 화면에서 가능).
     - 수정 테스트(12/06): 회귀 테스트 3개 추가(AI 실패 차단, 줄별 경고 표시·기록, 새 경고 시 판정 무효). 전체 회귀 1023개 중 1022 OK(skipped 5) + 1 ERROR(간편 화면 AppTest 3초 시간 초과). 수정 전 코드도 같은 테스트가 3회 중 2회 시간 초과 → 기존 불안정. 해당 테스트만 default_timeout=30으로 조정 후 test_simple_review 3회 모두 OK(15개). 조정 후 전체 회귀 재실행은 안 함.
   - Opus 재검토(12/06, 680a611): 필수 지적 2건은 의도대로 고쳐짐. 새 필수 문제 없음. release 반영 가능(앱 직접 확인 후). 전체 회귀 1023개 OK(skipped 5), data 해시 전후 동일.
     - [권장·수정함] commit()이 화면에서 받은 issues를 그대로 믿음: 판정 후 수치 불일치를 넣고 옛 issues로 commit하면 경고 없이 '검수 완료'(재현됨). 화면 흐름(클릭마다 다시 그림)에서는 생기기 어려움. → 수정: set_row·commit이 의심 사항을 직접 다시 계산(current_issues). 화면이 쓴 AI 검토 결과(local, meaning)가 지금과 다르면 거부(고급 화면 apply_quick_check와 같은 규칙). app.py는 semantic[0]·semantic[2]를 간편 화면에 넘김.
     - [권장·수정함] AI 비교 의견 1건이 항목별(출처·금액·날짜·대상)로 중복 표시돼 "앱 경고 4건"으로 셈(재현됨). → 수정: 같은 문구는 1건으로 세고 "(관련 항목: 출처·원문, 금액·수치 …)"로 묶어 표시.
     - 권장 수정 테스트(12/06): set_row·commit 호출 인자 변경에 맞춰 기존 테스트 호출만 고침(검증 내용 불변). 새 테스트 2개(AI 결과 변경 시 판정·완료 거부, 중복 경고 1건 표시). test_simple_review 17개 OK. 전체 회귀 1025개 OK(skipped 5), data 해시 전후 동일.
     - [참고] 의심 사항을 문장 '텍스트'로 맞춤(같은 문장이 두 번 있으면 양쪽에 표시). 해설·전환으로 분류된 문장의 의심 사항은 간편 화면에 안 보임(현재 규칙상 근거가 선택된 문장은 해설로 바꾸기 어려워 실제 가능성 낮음, 미재현).
     - [권장] 반려하려 해도 모든 줄·출처·개인정보·원고 확인을 마쳐야 버튼이 켜짐(비개발자 부담). 통과 기록 중 일부 apply_action 실패 시 부분 기록이 남음(통과는 안 됨). 관련 없는 주제 항목 근거문이 앱 분류("관련 문장 없음")를 사람 확인처럼 적음.
   - 구현: simple_review.py, 사이드바 "최종 검수(간편)" 추가, 기존 화면은 "최종 검수(고급)". 사용자 결정 B안: "동일성 확인 필요" 구절은 근거로 선택하지 않고 비교용으로만 보여 줌(근거 선택 규칙 불변).
   - 동작: 줄별 판정(출처 체크, 문장 [일치]/[수정 필요], 자료 간 상충, 개인정보·원고 확인)은 검수 세션 epoch에 묶인 임시값. "최종 검수 완료"를 눌러야 기존 형식으로 기록: 모두 일치면 근거 문구(문장 번호·자료명·구절, 500자 이내)가 붙은 manual + privacy/draft confirmed → 검수 완료. 하나라도 수정 필요·상충 있음이면 issue → 반려.
   - 해설 후보 문장(숫자·인용·고유명 없음)은 [해설로 확인] 한 번(기존 confirm_commentary, 기록 저장됨). 누르면 판정 초기화.
   - 선택지에 "원문 전체에서 직접 확인"(자료별)도 있음 → 후보 구절이 없는 문장도 사람이 원문 전체로 대조 가능.
   - 제한: 최종 검수 기록은 기존과 같이 앱 세션에만 있음(작업 파일에 저장 안 됨). 판정 중 원고·자료·근거 선택이 바뀌면 판정 초기화.
   - 두 번째 글 읽기 전용 확인: 사실 문장 9줄, 해설 후보 4, 이미 해설·안내 3. 4번·9번은 "동일성 확인 필요 구절"이 기본 표시.
2. (완료) 두 번째 글 검수·게시 → 완료 9번.
3. Tavily 공식 판정 규칙 다듬기: 구현(12/09, 28a8f61, 12/09 release --ff-only 반영). [공식] 표시·기본 체크는 .go.kr 접미사와 명시 목록만
   (.or.kr·.re.kr은 공공기관 목록 PUBLIC_INSTITUTION_HOSTS·PUBLISHERS에 있을 때만). consultant.re.kr·webzine.kacta.or.kr은 비공식. 검색 요청(include_domains 등)·수집 정책 불변, 크레딧 영향 없음.
   클라우드 Mock 회귀 1039개 중 1038 OK + 1 ERROR(test_simplify_2 BatchUITests, 단독 3회 OK·수정 전 코드도 단독 OK → 부하 시 시간 초과로 추정). 집 PC Windows Mock 회귀 1102개 중 1097 OK·skipped 5·실패 0, data 해시 전후 동일(12/09).
   목록 밖 공공기관(.or.kr·.re.kr)은 [공식]이 안 붙음 → 실제 검색에서 빠진 기관이 보이면 목록에 추가. 공식 8건 초과 시 언론 기사 누락은 그대로(URL 직접 입력으로 보완).
4. 주제 변경 안내 문구 개선: 구현(12/09, 브랜치 claude/project-thread-v7zljn, 12/10 release 반영 02be8bc). 경고가 이유(자료·원고가 주제끼리 섞이지 않게)와 홈 버튼 3개 이름을 함께 안내. 버튼 이름은 work_topic.TOPIC_CHOICES 하나로 공유. 클라우드 Mock 회귀 1039개 OK. 집 PC Windows 브랜치 단독 1045개 OK(skipped 5).
5. 2-3 Blogger 비공개 초안 전송(구글 계정 연결 1회). 현재 실행 파일은 Blogger·OAuth 호스트 차단. 위험도 높음 → 독립 검수.
   - 1단계 실행 모드(12/10, 브랜치 claude/project-thread-ykvrra, release 20ccdfa 기준, push만·release 미반영): Start-AIBlog.ps1 -Blogger(오프라인·-GeminiFree·-Tavily와 함께 사용 가능).
     network_guard가 Python이 실제 쓰는 Google 호스트 2개만 추가로 연다: oauth2.googleapis.com(토큰 교환·갱신), www.googleapis.com(Blogger API v3).
     accounts.google.com(로그인 화면은 브라우저가 엶)·blogger.googleapis.com(미사용)은 계속 차단. 오프라인+Blogger면 두 호스트가 해석한 공개 IP의 443만 연결 허용.
     수집 정책(fetch_policy)은 그대로 차단. GOOGLE_*/BLOGGER_* 환경변수는 계속 제거. 더블클릭 파일 AI블로그-Gemini무료-Blogger초안-실행.cmd 추가(기존 두 파일은 Blogger 닫힘 유지).
     Mock 테스트 test_network_guard 10개 추가·1개 수정. 실제 Google 연결·Windows 실행은 미확인.
     독립 검수(12/10) 필수 수정 없음. 권장 개선 반영(231795d): Gemini무료 .cmd에 Blogger 없음 확인, 부트스트랩 모드 파싱 실행 테스트(6가지 모드·잘못된 접미사 거부).
     release 7a7a012 위에 합친 결과: 브랜치 claude/project-thread-8jaudu(1048293, push만·release 미반영).
     집 PC 실행 확인(외부 호출 없음): 임시 폴더에서 실제 Start-AIBlog.ps1을 가짜 streamlit·가짜 DNS로 실행. -Blogger는 오프라인 대비 정확히 두 호스트(443)만 추가, 80번·사설 IP·다른 IP 차단, GOOGLE_*/BLOGGER_* 미전달. -Tavily 단독은 기존대로 거부.
     남은 순서: release 반영(사용자 승인) → Google Cloud 설정(사용자) → 시험용 블로그에서 실제 연결·초안 1건 시험(사용자 승인).
6. 대표 이미지(직접 생성한 카드 이미지만, 기사·기관 사진 금지).
   - [향후 확장·미착수] 블로그 글에 맞춰 차트·PPT 등 시각자료를 만들어 함께 첨부. 예전 ChatGPT 설계 때 구상(사용자 기억, 저장소 기록 없음). 실제 글이 쌓인 뒤로 미룸, 필요한 형태는 실제 글을 써 본 뒤 결정.
7. 프로젝트 소개 글, 정보 글 추가, 운영 전환(main FF, 태그 v3.1.0), 취업 플랫폼 포트폴리오 등록 가이드(claude.ai 대화에서).

## 후속 과제(기타)
- 원고 분량 부족·자료 누락: 원인 확인(12/06, 위 2번 참고). 남은 확인: 정리본이 메뉴뿐인 자료를 수집 단계에서 경고할지, 입력 상한 16,000바이트(자료당 약 1,900자)를 늘릴지(사용량 예약 기준과 연동, 사용자 결정).
- 자료 자동 선택: 기존 선택이 있으면 새로 수집(재수집 포함)한 자료가 선택에 추가되지 않음. 재수집 시 자동 추가 검토.
- 자동 연결 기준(COVERAGE 0.45)은 재현 원고 1건으로 맞춤 → 글이 쌓이면 과연결·미연결 점검.
- KDI eiec 수집이 한 번 수신 단계에서 실패(재시도 시 성공). 재발 시 확인.
- Gemini 의미 검토 경로의 안전 검사는 미변경.
- MarketScope도 포트 8501 사용(그 프로젝트에서 8502로).
- GitHub 저장소 공개 여부 결정 대기(공개 시 개인 데이터·키 재점검).
