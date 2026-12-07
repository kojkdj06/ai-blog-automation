# AI Blog Automation 로드맵 (2026-12-07 기준)

목표: 사람인·잡코리아 등 이력서에 첨부할 포트폴리오 블로그(KOJ AI Portfolio, koj-aiportfolio.blogspot.com).
사무·행정·경영지원 직무. 주제는 공공 정책에 한정하지 않음. 방문자 확보가 아니라 채용 담당자가 링크로 확인하는 용도.

## 현재 기준
- main = cf2025d (운영 전환 전, 유지). 태그 v3.0.4(13a68b5), v3.1.0-rc.3(21ae940).
- release/v3.1.0-rc.3 = 완료 9·10번(48e5a6c, f8529c1)까지 --ff-only 반영 + 이 문서 커밋 (12/07). v310은 release 브랜치로 전환.
- 집 PC 클론 E:\CODEXi-blog-automation: 테스트는 `.venv\Scripts\python.exe -m unittest discover -s tests`(시스템 Python엔 의존성 없음). .venv에 requirements-blogger.txt 설치됨(12/07).
- feature/simplify-2c = 5b3a37e (release와 동일).
- 폴더: E:\AI-Blog-Operation-v310 = 개발·운영 후보(이 저장소). E:\AI-Blog-Operation-v304 = 기존 운영본(수정 금지).
  백업: E:\AI-Blog-Backup-v304, D:\AI-Blog-Backup-v304-copy. E:\AI-Blog-Acceptance-v304\github-sync\repo 는 오래된 클론(212852f, 사용 안 함).

## 사용자 결정 (유지)
- 무료 운영. 유료 API 자동 전환·결제 수단 등록 금지. Gemini 무료(gemini-3.5-flash-lite, 앱 한도 일 10/월 100), Tavily 무료(Researcher, 결제 수단 없음, 앱 한도 월 100회).
- 사람 확인은 "요약 확인 + 최종 검수"만. Gemini 전송은 "동의하고 원고 생성" 버튼 1회 = 호출 1회. 공개 게시 버튼은 사람이 직접.
- Blogger는 비공개 초안까지 자동화 예정(2-3), 공개 게시는 사람.
- 발행 플랫폼은 Blogger 유지(네이버·티스토리는 공식 글쓰기 API 없음).
- 키 저장: Gemini·Tavily 모두 DPAPI, %LOCALAPPDATA%\AIBlogAutomation\ 아래(저장소·data 밖).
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

## 다음 작업 (우선순위 순)
1. 두 번째 글 완성: 작업 data/blog_20261206_130332_458513.json, 주제 "공공기관 생성형 AI 활용 시 지켜야 할 보안·개인정보 수칙", 자료 3건(행안부 공공부문 AI 윤리기준 2026-10-01 / 개인정보위 생성형 AI 개인정보 처리 안내서 2025-08-06 / 서울시 AI 활용 윤리 지침 2026-01-06) 수집 완료. 12/06 첫 생성 결과: 약 700자(목표 1,500~2,500자), 3건 중 2건만 인용(46336765… 미인용, 서울시 자료로 추정·미확인). 그대로 쓸지 재생성할지 사용자 결정 대기.
2. Tavily 공식 판정 규칙 다듬기(선택): .or.kr·.re.kr 접미사만으로 공식 처리해 consultant.re.kr, webzine.kacta.or.kr 같은 비정부 사이트도 공식으로 표시됨. 공식이 8건 넘는 주제에서는 언론 기사가 후보에서 빠짐(URL 직접 입력으로 보완).
3. 주제 변경 안내 문구 개선: "홈에서 주제 변경을 먼저 확정하거나 취소하세요"가 이유를 설명하지 못함.
4. 2-3 Blogger 비공개 초안 전송(구글 계정 연결 1회). 현재 실행 파일은 Blogger·OAuth 호스트 차단. 위험도 높음 → 독립 검수.
5. 대표 이미지(직접 생성한 카드 이미지만, 기사·기관 사진 금지).
6. 프로젝트 소개 글, 정보 글 추가, 운영 전환(main FF, 태그 v3.1.0), 취업 플랫폼 포트폴리오 등록 가이드(claude.ai 대화에서).

## 후속 과제(기타)
- 원고 분량 부족·자료 누락: 두 번째 글 첫 생성이 약 700자, 자료 1건 미인용. 자료별 전달 구절 길이와 "모든 자료를 쓰라"는 지시 필요 여부 점검(원인 미확인).
- 자동 연결 기준(COVERAGE 0.45)은 재현 원고 1건으로 맞춤 → 글이 쌓이면 과연결·미연결 점검.
- KDI eiec 수집이 한 번 수신 단계에서 실패(재시도 시 성공). 재발 시 확인.
- Gemini 의미 검토 경로의 안전 검사는 미변경.
- MarketScope도 포트 8501 사용(그 프로젝트에서 8502로).
- GitHub 저장소 공개 여부 결정 대기(공개 시 개인 데이터·키 재점검).
