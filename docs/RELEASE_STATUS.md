# 릴리스 상태와 변경 기록

2026년 8월에 배포한 v1.4.12의 상태, 그 뒤의 보강, 업데이트를 받아 보는 방법입니다. 지금 소스의 요약은 [README](../README.md)에 있습니다.

## 최신 운영 릴리스

2026년 8월 26일 기준 `main`을 [운영 서비스](https://ncscope.vercel.app)에 배포했습니다.
이번 릴리스의 세부 근거는
[`reports/ncscope_1_4_12_release_evidence.json`](../reports/ncscope_1_4_12_release_evidence.json)에
기계 판독 가능한 형태로 보관합니다.

| 항목 | 현재 상태 |
|---|---|
| 생성 모델 | `gpt-5.6-terra` |
| NCS 후보 재정렬 | `gpt-5.6-luna` |
| 독립 검수·재생성 | `gpt-5.6-sol` |
| 전체 회귀 테스트 | 5,167 passed, 72 skipped |
| 의존성 보안 감사 | 운영·개발 Python requirements 및 npm 알려진 취약점 0건 |
| 현행 공식 세분류 57문서 | 명칭 F1 99.69%, 코드·`(명칭, 코드)` 쌍 F1 100%, 문서 exact 98.25% |
| GitHub Actions | [릴리스 검증 성공](https://github.com/koul777/NCScope/actions/runs/32882542451) |
| GitHub Release | [`v1.4.12`](https://github.com/koul777/NCScope/releases/tag/v1.4.12) |
| Vercel | Production `dpl_pgLgEQUZPx219AWCScsj6xK157YJ`, runtime bundle `888689cca5ffd29a05da39c7d6f4f86af6e609584ff675fcbb5db6ed26259efa` |

정확도 수치는 서로 답을 보지 않은 두 AI 검토와 별도 AI 중재로 만든
`independent_ai_agent_adjudicated_reference_not_human_gold` 기준입니다. 사람 골드셋
정확도로 해석하지 않습니다. 운영 헬스·runtime policy, PDF 텍스트 폴백과 개인정보가
없는 합성 PDF의 Kordoc 4.9.1 `authenticated_serverless_bridge` smoke를 통과했습니다.
다만 로컬 Kordoc에서 처리되던 특정 복잡 PDF 한 건이 운영에서 `422`를 반환한 사례가
있어 문서별 Kordoc 호환성은 후속 추적 대상입니다. 이 경우 오류를 숨겨 추정 결과를
만들지 않고 사용자에게 파싱 실패를 명시합니다.

### 업데이트 내역 구독하기

GitHub의 **Follow**와 저장소 **Star**만으로는 모든 변경 알림이 보장되지 않습니다.
이 저장소 페이지에서 **Watch → Custom → Releases**를 선택하면 새 GitHub Release 알림을,
**All Activity**를 선택하면 커밋·이슈·Pull Request를 포함한 전체 활동 알림을 받을 수
있습니다. 배포별 상세 내용은 다음 위치에서 확인할 수 있습니다.

- 사용자용 변경 요약: 이 README의 `최신 운영 릴리스`,
  [`v1.4.12` 릴리스 노트](releases/v1.4.12.md),
  [버전별 GitHub Releases](https://github.com/koul777/NCScope/releases)
- 코드 변경 내역: [`main` 커밋 기록](https://github.com/koul777/NCScope/commits/main/)
- 자동 검증 결과: [GitHub Actions](https://github.com/koul777/NCScope/actions)
- 운영 서비스: [ncscope.vercel.app](https://ncscope.vercel.app)

관리자는 공개할 버전의 커밋을 푸시한 뒤 태그와 GitHub Release를 함께 발행합니다.
릴리스 본문에는 변경점, 검증 결과, 알려진 제한, 운영 URL을 적어야 구독자가 한 번에
확인할 수 있습니다.

## v1.4.12 안정성·평가 무결성 보강

- ZIP/HWP/PDF 파싱은 손상된 압축 스트림과 지원하지 않는 ZIP 방식을 예측 가능한 `422` 오류로 종료합니다.
- HTML/Markdown 표, 줄 수, Markdown 총 1,000,000자, 세분류 후보 수에 구조 예산을 적용해 작은 악성 입력이나 압축 해제 후 팽창한 문서가 작업 슬롯을 오래 점유하지 못하게 했습니다. 최종 configured-MCP 재검사는 저장 문서 206/206 파싱, KSA 555/555를 성공했고 직전 정상 실행 대비 비타이밍 필드 변경은 0건입니다.
- 요청 시간 초과 뒤에도 실제 스레드와 중첩 MCP 작업이 끝날 때까지 동시성 슬롯을 유지하며, MCP 상태 확인은 single-flight 캐시를 사용합니다.
- KSA 병렬 조회는 첫 실제 오류를 보존하고 새 backlog를 중단합니다. 남은 작업이 실행 중이면 외부 요청 슬롯과 MCP 세션은 작업 종료 시점까지 유지됩니다.
- 공정채용 평가 분할은 문서 SHA-256뿐 아니라 동일 공고의 모든 첨부를 connected component로 묶습니다. workflow/reference v2는 `posting_ids`, 재계산 가능한 `split_group_sha256`, split 정책을 필수로 검증합니다.
- 평가기는 공식 세분류명과 8자리 코드를 독립 집합이 아닌 `(세분류명, 코드)` 쌍으로도 채점합니다. 또한 원시 parse 응답 digest와 실제 loopback 서버의 Python 소스·Node local/remote bridge·package/lock·배포 설정 hash를 runtime attestation v2로 매 응답에서 검증합니다. 각 문서에는 실제 local/bridge/fallback 실행 mode와 Kordoc·Node 버전도 별도 봉인합니다.
- 비공개 정확도 채점기는 원문을 보내기 전에 loopback 서버의 `local-only` 정책과 동일 runtime bundle을 byte-free preflight로 확인합니다. 운영 bridge는 현재 Vercel 배포 URL과 실행 identity가 일치할 때만 같은 runtime으로 봉인됩니다.
- 현재 source packet은 운영 파서와 같은 Kordoc 계열 추출을 사용하므로 `human_gold_eligible=false`입니다. 독립 원문 렌더/OCR 교차검증이 추가되기 전에는 AI adjudicated reference로만 해석해야 합니다.
- 개발·CI 도구는 `pytest 9.0.3`, `pytest-asyncio 1.4.0`으로 올렸고, 격리 환경의 `pip-audit`에서 운영·개발 requirements 모두 알려진 취약점 0건을 확인했습니다.

### 2026-08-27 세분류 추출·매칭 후속 보강

- 좌표 표의 명시적 `세분류`/`NCS 세분류` 헤더 값은 같은 표의 NCS 분류체계 문맥, 활성 공식 카탈로그의 정규화 exact, 빈값·미적용·능력단위 차단 조건을 모두 통과할 때만 추출 후보로 승격합니다. Kordoc·HTML·Markdown 표와 rowspan/colspan 좌표를 같은 계약으로 처리합니다.
- ALIO 코퍼스 프로필 결과는 문서에서 추출한 `ncs_detail_candidates`와 분리해 검토 제안으로만 표시합니다. 기본 선택하지 않으며, 사용자가 직접 고르기 전에는 추출 능력단위를 그 세분류 범위로 재사용하지 않습니다.
- MCP 능력단위 결과는 공식 세분류명과 8자리 코드 소유권을 함께 확인하고, 10자리 능력단위 코드 형식까지 검증합니다. 직접 일치·공백 정리·구두점 변형·순번 제거·공식 표시명 복원·명시적 안전 별칭을 별도 provenance로 기록합니다.
- 공식 세분류명 normalized key, 안전 별칭 target, 능력단위의 세분류 코드·명칭 정합성을 정적 불변식으로 검사합니다. 관련 통합 회귀는 399개가 통과했습니다.
- 공개 ALIO 운영 문서 2건의 네트워크 probe는 파싱 2/2, 현행 공식 세분류 16/16 exact였습니다. 이 값은 연결·회귀 확인용 공개 튜닝 진단이며 사람 골드나 새 블라인드 정확도가 아닙니다. 세부 기록은 [`reports/ncs_detail_matching_6h_20260827.md`](../reports/ncs_detail_matching_6h_20260827.md)에 있습니다.
- 2026-08-27 추가 보강으로 `세분류 -> 능력단위` 연결은 `full code exact`를 우선 검증하고, exact code가 없을 때만 `base code + canonical unit name + verified detail ownership`이 하나의 안정 identity로 증명될 경우에만 fallback합니다. 정적 detail/unit 카탈로그가 비거나 읽기 실패하면 조용히 빈 결과를 돌려주지 않고 즉시 오류로 종료하며, `unitResolutionKind`, `unitVersionCompatible`, `catalogUnitCodes` provenance는 재정렬 이후에도 유지됩니다.
- 쉼표가 포함된 공식 세분류명은 전체 이름이 카탈로그에서 하나로 확인될 때 원자적으로 보존합니다. 200행 이름 조회로 공식 능력단위가 덜 회수된 경우에만 8자리 세분류 코드 조회를 한 번 추가하고, 동일한 path·코드 소유권·canonical 이름 검증을 통과한 누락 identity만 합칩니다.
- MCP `isError`·검색 schema drift·동일 base의 버전 간 identity 충돌·서로 다른 alias 필드값·복수 공식 세분류로 갈라지는 alias drift는 모두 자동연결 전에 차단합니다. 배포된 detail/unit 카탈로그는 LF 정규화 SHA-256까지 확인하므로 일부만 남은 손상 카탈로그도 정상적인 무결과로 위장할 수 없습니다.
- 수동 `selected_ncs`도 클라이언트 값을 신뢰하지 않고 서버에서 공식 코드·능력단위명·세분류명을 다시 확인합니다. KSA 조회는 응답 코드·canonical 능력단위명·4단계 분류코드로 만든 8자리 세분류 코드·세분류명을 모두 재검증한 뒤에만 공식 근거로 표시합니다.
- 각 공식 능력단위 행에 `detailExpectedUnitBaseCount`·`detailVerifiedUnitBaseCount`를 남겨 해당 세분류의 공식 예상 base와 실제 검증 base를 비교할 수 있게 했습니다. `detailRetrievalComplete`는 공식 예상 집합을 모두 검증했음을, `detailRetrievalCapLimited`는 호출자의 출력 한도로 회수·반환이 줄었음을 뜻합니다. 따라서 전체 집합을 검증한 후 반환만 잘린 경우에는 두 값이 모두 `true`일 수 있습니다.
- 사람이 고르는 비권위 `ncs-mcp-suggest` 경로도 검색 응답 schema를 엄격히 해석하고, 코드·능력단위명·세분류 path의 중복 alias 필드가 충돌하면 제안에서 제외합니다. path가 현행 공식 세분류명을 쓰면 능력단위 코드의 세분류 범위와 다른 경우도 차단하며, 비현행·자유 라벨은 공식 연결로 승격하지 않고 수동 검토 후보로만 남깁니다.
- MCP 검색 path가 대·중·소·세분류 2자리 코드 4개를 제공하면 이들을 합친 8자리 코드도 공식 세분류와 같아야 합니다. 일부 코드만 있거나 형식·범위가 모순되면 자동 연결과 수동 제안 모두에서 제외하고, 검증 여부를 `detailPathCodeVerified`로 남깁니다.
- `/api/ncs/units/options`는 행이 0개여도 공식 세분류별 예상·검증 수를 top-level `exactCoverage`에 보존합니다. 공식 세분류가 확인된 0건은 느슨한 제안으로 바꾸지 않고 불완전 exact 조회로 표시하며, 제안 fallback은 공식 세분류로 해석되지 않은 입력에만 사용합니다. 여러 입력 중 일부가 미해석이면 API와 화면에 제외된 항목을 명시합니다.
- 세분류 입력 분리는 정상적으로 닫힌 괄호 구간 안 구분자를 보존하고, `QM/QC관리` 같은 단일 공식명은 카탈로그 exact 확인 후 보호합니다. 반대로 `PR/SCM`처럼 서로 다른 공식명은 나누며, 뒤쪽 미닫힌 괄호가 앞의 정상 공식명을 깨거나 잘못 교차된 괄호가 다음 항목을 삼키지 않게 했습니다. 긴 번호 행에서도 괄호 포함 공식명 23개와 전체 공식 세분류 1,094개를 원형대로 보존합니다.
- 6자리 소분류 질문 생성은 코드·명칭 검색을 독립 실행하되 요청 코드 접두어만 능력단위 범위의 권위로 사용합니다. 후보를 공식 코드·명칭·세분류로 재확인하고 10자리 base 기준으로 중복 제거한 뒤 KSA를 조회합니다. 공개 질문의 공식 KSA evidence는 `unitCatalogVerified`, `unitResponsePathVerified`, `isOfficialKsa`가 모두 참인 행만 품질 게이트를 통과합니다.
- 재현 가능한 `python scripts/probe_ncs_detail_connections.py --output <path>` 공개 전수 probe는 하나의 공유 MCP transport session으로 23.848초 동안 1,094개 세분류의 예상 13,281개 base 중 13,278개를 연결했고 예상 밖 연결과 identity 위반은 각각 0개, complete 1,091개, partial 3개, zero 0개였습니다. 이 값은 공개 카탈로그 연결 진단이지 사람 골드·신규 블라인드 정확도가 아닙니다. 남은 3개는 MCP path 오결합으로 격리했으며, 상세 근거는 [`reports/ncs_detail_connection_3h_20260827.md`](../reports/ncs_detail_connection_3h_20260827.md)에 있습니다.
