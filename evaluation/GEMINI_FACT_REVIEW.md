# Gemini 가상 평가 5건

이 어댑터는 승인 스냅샷 v1의 지정된 가상 사례만 준비한다. 준비 JSON의 선택 사례를
기존 평가 코드로 다시 구성해 전송 전에 대조한다. 실제 Gemini 요청 SHA-256에는
`generateContent` 모델 URL과 정규화된 요청 본문이 모두 들어간다.

Google의 [Python SDK 공식 문서](https://github.com/googleapis/python-genai#json-response)
에서 `generate_content`의 JSON MIME 형식 및 `response_json_schema` 설정을 확인했다.
REST 어댑터는 Gemini Developer API의
`v1beta/models/gemini-3.5-flash-lite:generateContent`와 `x-goog-api-key` 헤더를 사용한다.

[가격표](https://ai.google.dev/gemini-api/docs/pricing),
[모델 목록](https://ai.google.dev/gemini-api/docs/models),
[요청 제한](https://ai.google.dev/gemini-api/docs/rate-limits),
[구조화 출력 문서](https://ai.google.dev/gemini-api/docs/structured-output)는 현재 개발 환경에서
403으로 확인하지 못했다. `gemini-3.5-flash-lite`의 **정확한 모델 ID의 존재, 구조화 JSON 지원,
현재 무료 자격, 계정 접근 권한 및 쿼터는 미확인**이다. Windows에서 해당 모델의 공식 무료 자격과
Google AI Studio 프로젝트의 무료 상태 및 **유료 결제 미연결**을 확인한다.
공식 모델 자료에서 정확한 ID와 구조화 JSON 지원까지 확인한다. 확인할 수 없거나 결제를 요구하면 미리보기만 사용한다. 이 도구는 계정의 상태를 조회하지 않는다.
다른 모델, 도구 호출, 검색, 파일 업로드 및 유료 경로로의 전환 기능은 제공하지 않는다.
무료 데이터는 제품 개선에 사용될 수 있으므로 실제 개인정보와 비공개 자료를 사용하지 않는다.
[Gemini API 약관](https://ai.google.dev/gemini-api/terms)

## Windows

기준 커밋 `7700ec8028ab22d51f59cddf45bddb0af5618d26`의 체크아웃에서 PowerShell을 연다.
패치는 Gemini 전용 파일 세 개를 추가한다.

```powershell
Set-Location -LiteralPath 'E:\ai-blog-fact-approved'
$patch = Read-Host 'gemini-fact-review.patch 전체 경로'
git apply --check $patch
if ($LASTEXITCODE -ne 0) { throw '패치 적용 조건이 맞지 않습니다.' }
git apply $patch
if ($LASTEXITCODE -ne 0) { throw '패치 적용 실패' }
$prepared = 'evaluation/results/prepared_40_local.json'
python -m evaluation.gemini_fact_review preview $prepared --case synthetic-01
```

미리보기는 오프라인이다. 무료 자격과 결제 미연결 상태를 확인했고 실제 전송을 별도로
승인한 경우에만, 키가 환경변수 `GEMINI_API_KEY`에 설정된 셸에서 실행한다.

```powershell
python -m evaluation.gemini_fact_review send $prepared --case synthetic-01 --free-tier-confirmed
```

표시된 요청을 확인하고 `APPROVE FREE synthetic-01 <표시된 SHA-256>`를 직접 입력한다.
키를 명령행에 입력하거나 파일에 저장하지 않는다. 완료 여부와 무관하게 시도 기록은
소비된다. 429·인증 오류·타임아웃 후 자동 재시도하지 않으며, 상태 파일을 지워 우회하지
않는다. 중복 차단은 같은 사용자 홈과 상태 디렉터리가 유지되는 범위에 적용된다.

사용자 홈의 `.ai-blog-gemini-fact-review-pilot-v1`에 사례별 시도 메타데이터,
수신 원문 `*.response.bin`, 기존 채점기에 넣을 수 있는 `*.result.json`을 저장한다.
실제 모델은 `*.attempt.json`의 `model`에 기록한다. 결과 JSON 내부의 `model`은
기존 채점기가 요청 ID를 검증하기 위한 준비 파일의 호환 모델 값이다.
Gemini 실험을 보고할 때는 시도 기록의 실제 모델을 사용하고 OpenAI 실험과 결과 파일을
섞지 않는다. 채점기는 기존 평가 데이터의 인용·ID·내용을 재검증한다.

모델 URL 변경에 따라 기존 요청 승인 문구는 만료된다. 이전 시도 기록은 같은
상태 디렉터리에 남아 있으므로 이미 시도한 사례가 모델 변경으로 다시 열리지 않는다.
