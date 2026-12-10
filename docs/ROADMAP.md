# AI Blog Automation 로드맵 (2026-12-09 기준)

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

12. 단계별 접는 사용법 칸 (12/10, 브랜치 claude/project-thread-titze6, release 20ccdfa 기준, push만, release·main 미반영): 사용자 의견 "다른 탭에서 사용법을 잊으면 첫 탭으로 가야 해 불편".
   - 1~4단계 화면 맨 위(제목 바로 아래)에 기본으로 접힌 "이 단계 사용법 (N단계 …)" 칸. 내용은 사용설명서와 같은 문구(guide_ui.STEPS)를 그대로 써서 어긋나지 않음. 칸 끝에 '전체 사용설명서는 왼쪽 메뉴 "0. 사용설명서"' 안내.
   - 사용설명서 화면에 이 칸 안내 한 줄 추가. 고급 메뉴 화면은 범위 밖(향후 확장). 화면 이동 보호·검수 처리 불변.
   - tests/test_guide_menu.py 2개 추가. 클라우드 Mock 전체 회귀 1047개 OK. Windows 회귀·실제 화면 미확인.
