# 사용 안내와 동작 규칙

영상 설명, 질문 생성 규칙, 품질검수, 세분류와 KSA 처리, ALIO 수집, API 오류를 모았습니다. 처음이라면 [README](../README.md)를 먼저 보세요.

## 영상으로 보는 NCScope

두 영상의 목적과 편집 문법을 분리했습니다. 홍보 영상은 NCScope가 해결하는 문제와 핵심 가치를 실제 제품 하이라이트로 짧게 전달하는 브랜드 트레일러입니다. 상세 설명 영상은 공고문과 NCS 직무기술서를 [Kordoc](https://github.com/chrisryugj/kordoc) 4.9.1로 구조화하고, 사람이 `프로젝트관리` 세분류를 확정한 뒤, 면접기법별 작성 지침과 NCS KSA 기반 결과를 확인하는 실제 조작 흐름입니다.

- [30초 3D 광고](media/ncscope-3d-ad.mp4): 빈 면접 질문서, 근거 없는 질문, NCS 세분류 1,094개 등고선 지형과 세분류 확정, KSA 원문, 면접 형태, 질문·꼬리질문·행동척도, AI 품질검수, 근거 추적 순서입니다. 질문·평가기준 문구는 발표용 시연 데이터 예시이고, NCS 원문은 2026-10-23 HRMCP 조회 결과입니다. 음악은 HoliznaCC0 "Uranus"([CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/)), 내레이션은 Fish Audio 음성 합성입니다.
- [32초 브랜드 홍보 영상](media/ncscope-promo.mp4): 문제 제기 → 핵심 차별점 → 실제 제품 하이라이트 → 서비스 실행 안내
- [2분 3초 상세 설명 영상](media/ncscope-explainer.mp4): 네 단계의 실제 조작과 근거 추적 화면 전체
- 결과 장면은 비식별화한 안전한 예시 응답을 재생했으며 화면에도 `예시 결과 재생 · API 키 미사용`을 명시했습니다. 영상 제작 과정에서 API 키를 입력하거나 노출하지 않았습니다.

## 현재 질문 생성 계약

- 사용자가 화면에 본인의 OpenAI API 키를 직접 입력합니다.
- 공개 생성 provider는 `openai_api` 하나뿐입니다. OpenRouter, 서버 공용키, Codex/Claude 구독 로그인으로 우회하지 않습니다.
- OpenAI 키는 해당 요청에만 사용하고 브라우저 저장소, 파일, DB에 저장하지 않습니다. 서버의 `OPENAI_API_KEY`도 대체 키로 읽지 않습니다.
- 공개 요청은 모델을 임의로 덮어쓸 수 없습니다. 승인된 역할별 구성인 Luna(NCS 후보 재정렬) → Terra(질문 작성) → Sol(독립 검수·재생성)을 사용합니다.
- OpenAI 키의 전송 대상은 공식 `https://api.openai.com/v1`로 고정합니다.
- 주질문은 최대 5개, NCS 세분류 1개, 면접형태 1개, 전체 요청 예산은 285초입니다.
- 구성된 NCS MCP가 반환한 KSA 원문과 K/S/A 유형, NCS 능력단위·요소·정의, 선택 면접형태, 실제 담당업무 맥락, 잠긴 `evidence_id`만 질문 생성 근거로 사용합니다. 이 표시는 연결된 MCP 계약에 대한 것이며 upstream DB 자체의 기관·버전 provenance를 별도로 증명하지는 않습니다.
- 역할별 모델은 Luna(NCS 후보 재정렬), Terra(질문 초안), Sol(독립 검수·실패 슬롯 재생성)로 분리합니다. 한 요청의 사용자 OpenAI 키만 사용하며 실제 사용 모델은 응답의 `ai_model_orchestration`에 기록합니다.
- 주질문, 꼬리질문, 평가포인트는 모두 AI가 작성합니다. 서버는 STAR 고정문구, 공통 상황, 조사 결합 문장, `server_ksa_fallback`, `template_fallback`을 만들지 않습니다.
- `evidence_id`는 근거 추적용이며 KSA 의미 측정성 통과 증명이 아닙니다.

### 면접 기본원칙 + 면접 종류별 작성 지침

`2020년 NCS기반 능력중심 채용모델 면접관 기본·심화` PDF는
[Kordoc](https://github.com/chrisryugj/kordoc) 4.9.1로
로컬 구조화한 뒤 사람이 검토해 `공통 면접 기본원칙 + 선택한 면접 종류별 작성 지침` 형태의 짧은 참고자료로 저장했습니다.
원자료의 경험·상황·토론면접 취지와 NCScope가 지원하는 인바스켓·직무지식·창의적
문제해결력면접의 지침, 개방형 질문, 답변 연동 꼬리질문, 관찰 가능한 평가 근거를
질문 작성 프롬프트에만 제공합니다. 원자료가 다루는 발표면접은 참조 기록에만 남기고
공개 선택지에서는 제외했습니다. 경험면접의 STAR도
주질문과 꼬리질문 전체에서 행동증거를 탐색하는 가이드일 뿐 고정 문구나 통과
조건이 아닙니다. 면접관 가이드 원본 PDF는 Vercel 요청마다 다시 파싱하지 않으며,
이 참고자료는 세분류 매칭·KSA 근거 확정·품질 점수·질문 공개 여부에 관여하지 않습니다.

배포본에는 원문 대신 검토된 요약인
`app/resources/ncs_interviewer_guide_2020.json`만 포함합니다. 원자료를 갱신할 때는
`scripts/verify_ncs_interviewer_guide_reference.py`로 해시와 Kordoc 구조 메타데이터를
다시 확인합니다.

## 독립 AI 품질검수

초안 생성 뒤 같은 OpenAI 연결에서 별도 고추론 품질검수를 실행합니다.

1. 한국어 문법과 자연스러움
2. 상황·직무행동·KSA 의미 연결
3. KSA 측정 가능성
4. 공고·직무기술서 근거성
5. 선택 면접기법 적합성
6. 꼬리질문의 주질문 연계성
7. 평가포인트의 관찰 가능성
8. KSA 명칭의 기계적 삽입 부재

검수는 문체 취향이 아니라 심각한 의미 이탈을 찾는 가이드 우선 정책입니다. KSA 연결·측정성, 직무 근거, 면접기법 적합성, 평가 관찰성은 3점 이상, 한국어 자연스러움·꼬리질문 연계·비기계적 표현은 2점 이상이면 통과할 수 있습니다. 전체 평균으로 추가 탈락시키지 않으며, 실질 중복은 별도 차단합니다. 실패 슬롯은 같은 공식 KSA와 직무 맥락에서 완전히 새로 한 번 생성한 뒤 다시 검수합니다.

호출 순서는 최대 `초안 생성 → AI 검수 → 실패 슬롯 재생성 → 최종 AI 검수`입니다. 최종 검수 실패나 검수 JSON 오류는 502, 네트워크 실패는 503, 전체 시간 초과는 504로 끝나며 질문을 반환하지 않습니다.

성공 응답의 공개 문항은 `question_source=openai_api`이고 `ai_quality_review.status=passed`입니다. 화면은 이 조건을 만족한 문항만 목록·복사·다운로드 대상으로 사용하며 `AI 품질검수 통과` 배지를 표시합니다. 최종 사람 검토 안내도 이 초안에만 표시합니다.

## 공공기관 데이터 처리 주의

API 데이터는 OpenAI 모델 학습에 기본적으로 사용되지 않지만, 기본 abuse monitoring 로그에는 최대 30일 보존 조건이 적용될 수 있습니다. 기관 정책과 계약 요건에 따라 OpenAI의 Zero Data Retention, Modified Abuse Monitoring, DPA 적용 가능 여부를 확인하세요.

- 개인정보, 민감정보, 비공개 보안정보는 업로드 전에 제거하거나 가리십시오.
- 담당자 이름, 전화번호, 이메일, 서명, 실제 지원자 사례를 외부 AI에 보내지 마십시오.
- 기관 정책상 외부 AI 전송이 금지된 자료에는 생성 기능을 사용하지 마십시오.
- 운영 HTTPS를 강제하고 proxy, WAF, APM, tracing, crash report에서 생성 요청 body와 Authorization 헤더 수집을 끄십시오.

공식 참고:

- [OpenAI API 데이터 제어](https://developers.openai.com/api/docs/guides/your-data#default-usage-policies-by-endpoint)
- [OpenAI Enterprise Privacy](https://openai.com/enterprise-privacy/)

자세한 운영 설정은 [DEPLOYMENT.md](../DEPLOYMENT.md), 보안 경계는 [SECURITY.md](../SECURITY.md)를 확인하세요.

## 로컬 실행

요구 사항:

- Python 3.11+
- Node.js 20+
- KSA 조회 계약을 제공하는 별도 NCS_MCP

```powershell
pip install -r requirements.txt
npm ci
$env:NCS_MCP_URL="http://127.0.0.1:8778/mcp"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8015
```

브라우저에서 `http://127.0.0.1:8015`를 연 뒤 OpenAI API 키를 입력합니다. 키를 `.env`에 넣어도 공개 생성의 대체 키로 사용되지 않습니다.

## 주요 흐름

1. 공고문과 NCS 직무기술서 업로드
2. 문서 파서가 표 좌표와 함께 추출한 세분류 후보를 검토하고 세분류 1개 확정
3. 추출 요구능력단위는 참고 근거로 확인하고, 필요하면 확정 세분류의 공식 능력단위를 선택
4. 능력단위를 선택했으면 그 정확 일치 범위만, 선택하지 않았으면 확정 세분류 전체 범위에서 KSA 조회 및 `evidence_id` 잠금
5. 면접형태 1개를 반영해 OpenAI 질문 생성
6. 독립 OpenAI 품질검수
7. 필요 시 실패 슬롯 재생성 및 최종 검수
8. 통과 문항만 표시·복사·다운로드

### 세분류 우선 성능 해석

NCScope의 1차 제품 성능은 직무기술서에 명시된 **현행 공식 NCS 세분류명과
세분류 코드**를 정확히 복구하는 능력으로 판단합니다. 파싱 성공률, 세분류
precision/recall, 문서 단위 세분류 완전일치율, `현행 공식/구버전·비표준/자체개발/
미명시/모호` 상태 판정을 핵심 지표로 사용합니다.

능력단위·KSA는 확정 세분류에서 면접 질문 근거를 좁히는 심화 단계입니다. 따라서
`Strict pipeline-ready`는 세분류 추출 성능이 아니라 **세분류부터 능력단위 exact와
KSA 조회까지 한 번에 끝난 비율**입니다. 이 값을 세분류 정확도나 세분류 자동처리율로
해석하지 않습니다. 현재 공개 생성 경로는 안전을 위해 검토한 능력단위가 공식명과
정확히 일치할 때만 해당 능력단위로 KSA 범위를 좁힙니다. 화면은 세분류를 먼저
확정하고, 문서 추출값과 공식명이 정확히 일치하는 능력단위만 선택 후보로 연결합니다.
일치하지 않는 추출값은 세분류 확정을 막지 않고 진단으로 남기며, 사용자는 확정
세분류의 공식 능력단위를 직접 선택하거나 선택 없이 세분류 전체 KSA를 사용할 수 있습니다.

사람 골드 정확도는 기존 튜닝 표본과 분리한 NCS 공정채용 사이트 신규 직무기술서를
두 명 이상이 독립 검수하고 불일치를 조정한 뒤에만 발표합니다. 아래 에이전트 검토
동결셋과 실전 공고 집계는 회귀·운영 진단 근거이며 사람 골드 정확도가 아닙니다.

업로드는 PDF, HWP, HWPX, DOCX, TXT, 이미지와 이 문서들을 담은 ZIP을 지원합니다.
로컬은 Node/Kordoc을 직접 실행하고, Vercel은 같은 NCScope 배포의 인증된 비공개
Node 함수에서 Kordoc 4.24.1을 자체 실행합니다. 문서를 외부 변환 API로 보내지 않으며
`KORDOC_OFFLINE=1`로 외부 OCR·모델 다운로드를 막습니다. 운영 환경에는 저장소에
기록하지 않은 `KORDOC_BRIDGE_ED25519_PRIVATE_KEY`를 설정하며, Node 함수는 저장소에
고정한 공개키로 120초 유효 요청 서명을 검증합니다. 공유 비밀은 로컬·전환용
fallback으로만 지원합니다. Python 함수는 현재 요청의 고유 `VERCEL_URL`이 Vercel
Deployment Protection에 막힐 수 있어 봉인된 production alias를 전송 경로로 사용합니다.
다만 응답의 deployment URL·선택적 deployment ID·Git SHA가
현재 Python 함수의 `VERCEL_URL` 실행 환경과 일치해야만 runtime attestation을 결속합니다.
Kordoc 실행이 불가능해
대체 파서를 사용한 경우 응답과 화면에 실제 파서명을 표시하며, 표 좌표가 사라진
분류표는 대분류·중분류를 제거한 뒤 공식 NCS MCP exact 결과만 세분류 후보로 확정합니다.

### KSA 출처와 요구능력단위 잠금

직무기술서 표의 `필요지식`, `필요기술`, `직무수행태도`는 기관이 작성한 직무 맥락이며
공식 KSA 원문으로 취급하지 않습니다. Kordoc 표 파서는 `page`, `table_index`,
`label_cell`, `value_cell`, `row_span`, `column_span`과 해당 행의 채용분야·세분류 범위를
보존하고, `요구능력단위` 셀을 세분류별로 묶어 사람 검토 화면에 표시합니다.
화면 좌표는 행·열을 사람이 읽는 1부터 시작하는 번호로 변환해 보여주되 응답 원본은
0부터 시작합니다. `page=0`이거나 HTML/Markdown에서 표를 복구한 좌표는 원본 페이지를
확정하지 않고 `원본 페이지 미확정(복구 좌표)`으로 표시합니다. 범위가 잘못된 좌표는
임의 보정하지 않고 오류로 표시하며, 세분류에 연결되지 않은 능력단위는 확정 근거와
분리해 `세분류 미연결`로 둡니다.

검토 화면은 정확 매핑만 있을 때는 경고하지 않습니다. 대신 문서의 NCS 매핑 없음·미개발
선언, 현행 공식 목록 미등재, 공식명·코드·세분류 범위 모호성, PDF 표에서 세분류 열만
확인된 상태, 빈 세분류 셀, OCR 미적용·빈 파서 출력 같은 추출 실패를 서로 다른 상태로
표시합니다. 채용공고문 자체, 번역 직무, 의료 다직종, 일반 직무기술서에 세분류가
명시되지 않은 경우도 파싱 실패와 분리합니다.

검토가 끝나면 Vercel 앱은 DB 파일을 직접 열지 않고 `NCS_MCP_URL`의 `ncs_search`로
확정 세분류의 공식 능력단위를 조회합니다. 화면의 능력단위 선택지는 정확 세분류 조회
결과만 표시하며 비정밀 추천 결과는 섞지 않습니다. 문서 추출값은 공백·목록번호·NCS
코드 같은 표시 장식만 제거한 뒤 공식 능력단위명과 정규화 정확 일치할 때만 미리
선택됩니다. 미일치 추출값은 선택·KSA 대상에서 제외되지만 세분류 확정은 계속됩니다.
API에서 검토 능력단위를 직접 보낸 경우 하나라도 일치하지 않으면
`422 ncs_required_ability_unit_mismatch`로 중단하며 유사 능력단위로 자동 대체하지
않습니다. 선택한 능력단위 코드에 대해서만 구성된 NCS MCP의 `ncs_unit_detail`을
`include=["elements", "criteria", "ksa"]`, `text_version="raw"`로 호출하고, 그 응답의
K/S/A 행만 MCP 계약상 `factorSource=ncs-mcp`, `ksaStatus=official` 근거로 사용합니다. 성공 응답은
`required_ability_units_reviewed`, `required_ability_unit_lock_applied` 및 각 능력단위의
`requiredAbilityUnitName`, `requiredAbilityUnitMatch=exact`를 반환합니다.
배포용 경량 카탈로그와 원격 MCP 검색 결과는 모두 `usage_yn=Y`인 현행 1,094개
세분류의 코드 범위로 제한합니다. 비활성 세분류 15개와 그 연결 능력단위 153개는
`현행 공식`으로 승격하지 않으며, 서로 다른 현행 세분류에 같은 능력단위명이 있는
195개 정규화 이름도 세분류 코드 범위가 하나로 확정되지 않으면 KSA 조회 전에 거부합니다.

ALIO 조회는 `POST /api/alio/attachments`로 공고의 표 구획까지 읽어 공고문과 직무기술서를 구분하고, `POST /api/alio/attachment`로 선택한 공개 파일을 크기·redirect·host 제한 안에서 가져옵니다. 가져온 파일은 기존 업로드 칸과 동일한 Kordoc 파싱·서명된 사람 검토 흐름으로만 넘어가며 세분류를 자동 확정하거나 파일을 곧바로 모델에 전송하지 않습니다.

### ALIO 공고문·직무기술서 대량 코퍼스

최근 공고뿐 아니라 과거 등록일 구간을 31일 창으로 나눠 페이지를 순회하고, 각 공고의 `공고문`과 `직무기술서` 표 행에 연결된 파일을 모두 수집하는 재개 가능한 수집기를 제공합니다. 기본 결과는 Git에서 제외되는 `.local/alio_corpus`에 SQLite 코퍼스와 요약, 세분류 어휘 프로필로 저장됩니다.

```powershell
# 최근 1년, 최대 1,000개 공고(기본값)
python scripts/collect_alio_documents.py

# JOB-ALIO 과거 범위를 제한 없이 순회하고 원본 공개 첨부도 보관
python scripts/collect_alio_documents.py --start-date 2011-01-01 --limit 0 --keep-files
```

프로필 학습에는 문서가 세분류를 명시하고, 그 값이 로컬 공식 NCS 목록에 정확히 매칭되며, 한 문서에 세분류가 하나뿐인 사례만 사용합니다. 세분류가 없는 새 문서에는 일치 어휘와 학습 문서 수를 포함한 `review_required` 후보만 제안합니다. `NCS 미개발/매핑 없음`이 명시된 문서는 제안 대상에서 제외됩니다. 다른 위치의 프로필을 쓰려면 `ALIO_SCLASS_PROFILE_PATH`를 설정합니다.

### ALIO → NCS → 구조화면접 지속 파이프라인

수집·파싱·공식 NCS 완전매칭과 면접 생성·Claude 검수를 한 주기로 실행하는 운영 진입점도 제공합니다. `exact_complete`가 아니거나 공식 능력단위가 일부라도 누락된 문서는 생성기로 넘어가지 않습니다. 자동 재시도는 오류가 `retryable=true`로 명시된 경우에만 지수 백오프 후 수행하며, 402·모델 설정 오류처럼 비재시도 오류는 운영자가 설정을 바꿀 때까지 보존합니다. 단일 인스턴스 잠금과 비밀정보를 제외한 `pipeline_runs.jsonl`/`pipeline_latest.json` 상태 기록을 사용합니다.

```powershell
# 최근 7일을 수집·매칭하고 현재 대기열을 한 번 처리
python scripts/run_alio_pipeline.py once

# 외부 모델을 호출하지 않고 수집·NCS 매칭·대기열 준비까지만 수행
python scripts/run_alio_pipeline.py once --prepare-only

# 15분 간격 지속 실행(중단할 때까지)
python scripts/run_alio_pipeline.py loop --interval-sec 900

# 운영 검증용 3주기 제한 실행
python scripts/run_alio_pipeline.py loop --interval-sec 900 --max-cycles 3
```

라이브 생성에는 `.env`의 `OPENAI_API_KEY` 또는 `OPENROUTER_API_KEY`가 필요합니다. 두 키가 함께 있으면 `INTERVIEW_GENERATION_PROVIDER`가 선택한 제공자의 키만 사용하며, OpenRouter 운영 모델은 `OPENROUTER_DEFAULT_MODEL`로 고정할 수 있습니다. 제공자·모델·질문 수처럼 비밀이 아닌 실행 설정은 입력 지문에 포함되므로 설정을 바꾸면 이전의 실패·완료 run을 덮어쓰지 않고 새 run을 만듭니다. 자동 승인에는 생성 결과 전체 해시와 결합된 Claude 검수 및 로컬 read-only `ncs-training` MCP 확인이 모두 필요하며, 어느 단계든 실패하면 승인 상태로 승격하지 않습니다.

## API 실패 계약

| 상태 | 코드 | 의미 |
|---|---|---|
| 400 | `openai_api_key_required` | 요청 단위 OpenAI 키 없음 |
| 401 | `openai_api_authentication_failed` | 입력 키 인증 실패 |
| 422 | `ncs_required_ability_unit_mismatch` | 검토한 요구능력단위가 확정 세분류의 공식 능력단위와 정확히 일치하지 않음 |
| 429 | `openai_api_usage_limit_reached` | OpenAI 사용량 또는 요청 한도 |
| 502 | `openai_api_quality_rejected` | 재생성 뒤에도 독립 품질검수 실패 |
| 503 | `openai_api_unreachable` | 네트워크 연결 실패 |
| 503 | `ncs_mcp_unavailable` | 공식 세분류·능력단위 조회 장애(느슨한 매핑으로 강등하지 않음) |
| 504 | `openai_api_timeout` | 요청 예산 또는 공급자 시간 초과 |

실패 응답에는 질문 원문, API 키, 공급자 예외 문자열을 포함하지 않습니다. 화면은 업로드·세분류·면접형태 선택 상태를 유지하므로 키나 입력을 확인한 뒤 즉시 재시도할 수 있습니다.
